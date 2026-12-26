"""Graph-aware test data factories for `pg.Table` models and PostgreSQL FK hierarchies."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import pgdorm.testing._factory_plan as _fp
from pgdorm._compat import frozendict
from pgdorm.testing._factory_plan import (
    _BatchSpec,
    _FactoryOverride,
    _FkEdge,
    _TableKey,
    _TablePlan,
)
from pgdorm.typing import PgValue, SqlCoverageRecorder, Table

type _FactoryDefaults = (
    Mapping[str, _FactoryOverride] | Callable[[int], Mapping[str, _FactoryOverride]]
)


class _InsertExecutor(Protocol):
    async def insert[R: Table](self, row: R) -> R: ...
    async def insert_many[R: Table](self, rows: Sequence[R]) -> list[R]: ...


@runtime_checkable
class _TransactionalExecutor(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[_InsertExecutor]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _GraphState:
    explicit_use: frozendict[_TableKey, Table]
    cache: dict[_TableKey, Table]
    factories: dict[_TableKey, _FactoryBase]
    in_progress: set[_TableKey]


async def _run_in_tx[R](pool: _InsertExecutor, fn: Callable[[_InsertExecutor], Awaitable[R]]) -> R:
    with SqlCoverageRecorder.pause():
        if isinstance(pool, _TransactionalExecutor):
            async with pool.transaction() as tx:
                return await fn(tx)
        return await fn(pool)


class _FactoryBase:
    """Non-generic base enabling typed heterogeneous `factories={Table: Factory}` maps."""

    __slots__ = ()

    def reset(self) -> None:
        raise NotImplementedError  # pragma: no cover

    async def _create_in_tx(
        self, tx: _InsertExecutor, state: _GraphState, overrides: Mapping[str, _FactoryOverride]
    ) -> Table:
        raise NotImplementedError  # pragma: no cover


class Factory[T: Table](_FactoryBase):
    """Graph-aware test data factory for a concrete `pg.Table` subclass."""

    __slots__ = ("_auto_factories", "_defaults", "_factories", "_key", "_plan", "_seq", "_table")

    def __init__(
        self,
        table: type[T],
        plan: _TablePlan,
        *,
        defaults: _FactoryDefaults | None,
        factories: frozendict[_TableKey, _FactoryBase],
    ) -> None:
        self._table, self._plan, self._key = table, plan, _fp._table_key(table)
        self._defaults, self._factories = defaults, factories
        self._auto_factories: dict[_TableKey, _FactoryBase] = {}
        self._seq = 0

    @property
    def table(self) -> type[T]:
        return self._table

    @property
    def fk_aliases(self) -> tuple[str, ...]:
        """Sorted FK relationship keyword aliases accepted by this factory."""
        return tuple(sorted(self._plan.edge_by_alias))

    def reset(self) -> None:
        """Reset this factory's sequence counters (and auto-created ancestor counters)."""
        self._seq = 0
        _fp._reset_table_seq(self._key)
        for sub in self._auto_factories.values():
            sub.reset()

    def _eval_defaults(self, seq: int) -> Mapping[str, _FactoryOverride]:
        if self._defaults is None:
            return {}
        if callable(self._defaults):
            raw = self._defaults(seq)
            if not isinstance(raw, Mapping):
                raise TypeError(
                    f"make_factory({self._table.__name__}) defaults callable must return a "
                    f"Mapping, got {type(raw).__name__}"
                )
            _fp._validate_override_keys(self._table, self._plan, raw)
            return raw
        return self._defaults

    def _prepare_row(
        self, overrides: Mapping[str, _FactoryOverride]
    ) -> tuple[int, dict[str, PgValue], dict[str, _FactoryOverride]]:
        _fp._validate_override_keys(self._table, self._plan, overrides)
        self._seq += 1
        table_seq = _fp._next_table_seq(self._key)
        merged = _fp._merge_overrides(self._plan, self._eval_defaults(self._seq), overrides)
        col_vals: dict[str, PgValue] = {}
        fk_vals: dict[str, _FactoryOverride] = {}
        cols = self._table.__pg_columns__
        for key, val in merged.items():
            if key in cols:
                if isinstance(val, Table):
                    aliases = self._plan.col_to_aliases.get(key, ())
                    hint = f" (pass {aliases[0]}=... or {key}=row.<pk>)" if aliases else ""
                    raise TypeError(
                        f"{self._table.__name__}.{key} expects a scalar value, "
                        f"got Table instance {type(val).__name__}{hint}"
                    )
                # typing-boundary: non-Table column override bound via Table(**kwargs)
                col_vals[key] = val  # ty: ignore[invalid-assignment]
            else:
                fk_vals[key] = val
        return table_seq, col_vals, fk_vals

    def _apply_sync_fk_aliases(
        self,
        fk_vals: Mapping[str, _FactoryOverride],
        col_vals: dict[str, PgValue],
        cache: dict[_TableKey, Table] | None,
    ) -> dict[str, Mapping[str, _FactoryOverride]]:
        nested: dict[str, Mapping[str, _FactoryOverride]] = {}
        for alias, val in fk_vals.items():
            edge = self._plan.edge_by_alias[alias]
            if val is None:
                _fp._apply_null_fk(self._table, edge, col_vals)
            elif isinstance(val, Table):
                _fp._extract_parent_cols(self._table, edge, val, col_vals)
                if cache is not None:
                    cache.setdefault(edge.target_key, val)
            elif isinstance(val, Mapping):
                nested[alias] = val
            else:
                raise TypeError(
                    f"{self._table.__name__} override {alias!r} expects a {edge.target_key[1]!r} "
                    f"Table, nested dict, or None; got {type(val).__name__} "
                    f"(did you mean {edge.columns[0]!r}={val!r}?)"
                )
        return nested

    def _build_sync_one(
        self, explicit_use: Mapping[_TableKey, Table], overrides: Mapping[str, _FactoryOverride]
    ) -> T:
        seq, col_vals, fk_vals = self._prepare_row(overrides)
        nested = self._apply_sync_fk_aliases(fk_vals, col_vals, None)
        if nested:
            bad = ", ".join(repr(k) for k in sorted(nested))
            raise TypeError(
                f"{self._table.__name__}.build() does not support nested dict override(s) ({bad}); "
                "use `await factory(pool, ...)` or pass parent instances/ids."
            )
        _fp._apply_use_edges(self._table, self._plan, explicit_use, col_vals)
        _fp._fill_scalars(self._table, self._plan, col_vals, seq)
        return self._table(**col_vals)

    def build(self, *, use: Table | Sequence[Table] = (), **overrides: _FactoryOverride) -> T:
        """Build an unsaved `T` instance synchronously without touching PostgreSQL."""
        return self._build_sync_one(_fp._normalize_use(use), overrides)

    def build_many(
        self,
        count_or_rows: _BatchSpec,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> list[T]:
        """Build a batch of unsaved `T` instances synchronously (for `insert_many`/`copy_in`)."""
        row_specs = _fp._normalize_batch_spec(count_or_rows, method="build_many")
        if not row_specs:
            return []
        explicit_use = _fp._normalize_use(use)
        _fp._validate_override_keys(self._table, self._plan, overrides)
        out: list[T] = []
        for row_ov in row_specs:
            _fp._validate_override_keys(self._table, self._plan, row_ov)
            out.append(
                self._build_sync_one(
                    explicit_use, _fp._merge_overrides(self._plan, overrides, row_ov)
                )
            )
        return out

    def _get_parent_factory(self, state: _GraphState, edge: _FkEdge) -> _FactoryBase:
        if (existing := state.factories.get(edge.target_key)) is not None:
            return existing
        if (cached := self._auto_factories.get(edge.target_key)) is not None:
            state.factories[edge.target_key] = cached
            return cached
        parent_cls = _fp._resolve_parent_class(self._table, edge)
        parent_factory: _FactoryBase = Factory(
            parent_cls, _fp._analyze_table(parent_cls), defaults=None, factories=frozendict()
        )
        self._auto_factories[edge.target_key] = parent_factory
        state.factories[edge.target_key] = parent_factory
        return parent_factory

    def _cached_or_cycle_check(
        self, state: _GraphState, edge: _FkEdge, *, force_fresh: bool
    ) -> Table | None:
        if edge.is_self or edge.target_key in state.in_progress:
            raise ValueError(
                f"Circular required foreign key detected on {self._table.__name__}."
                f"{edge.columns} -> {edge.target_key[1]}; pass an explicit parent or FK value."
            )
        return None if force_fresh else state.cache.get(edge.target_key)

    async def _resolve_edge_parent(
        self,
        tx: _InsertExecutor,
        state: _GraphState,
        edge: _FkEdge,
        nested: Mapping[str, _FactoryOverride] | None,
        *,
        force_fresh: bool,
    ) -> Table:
        if (
            nested is None
            and (hit := self._cached_or_cycle_check(state, edge, force_fresh=force_fresh))
            is not None
        ):
            return hit
        parent_factory = self._get_parent_factory(state, edge)
        child_in_progress = set(state.in_progress)
        if nested is None or not edge.is_self:
            child_in_progress.add(self._key)
        child_cache = (
            {k: v for k, v in state.cache.items() if k != edge.target_key}
            if force_fresh
            else state.cache
        )
        child_state = _GraphState(
            explicit_use=state.explicit_use,
            cache=child_cache,
            factories=state.factories,
            in_progress=child_in_progress,
        )
        parent = await parent_factory._create_in_tx(tx, child_state, nested or {})
        if force_fresh:
            for k, v in child_cache.items():
                state.cache.setdefault(k, v)
        else:
            state.cache.setdefault(edge.target_key, parent)
        return parent

    async def _finish_row_in_tx(
        self,
        tx: _InsertExecutor,
        state: _GraphState,
        seq: int,
        col_vals: dict[str, PgValue],
        nested: Mapping[str, Mapping[str, _FactoryOverride]],
        *,
        per_row_edges: frozenset[tuple[str, ...]] = frozenset(),
    ) -> T:
        for alias, sub_overrides in nested.items():
            edge = self._plan.edge_by_alias[alias]
            parent = await self._resolve_edge_parent(
                tx, state, edge, sub_overrides, force_fresh=False
            )
            _fp._extract_parent_cols(self._table, edge, parent, col_vals)
        _fp._apply_use_edges(self._table, self._plan, state.explicit_use, col_vals)
        for edge in self._plan.edges:
            if not edge.required or any(c in col_vals for c in edge.columns):
                continue
            parent = await self._resolve_edge_parent(
                tx, state, edge, None, force_fresh=edge.columns in per_row_edges
            )
            _fp._extract_parent_cols(self._table, edge, parent, col_vals)
        _fp._fill_scalars(self._table, self._plan, col_vals, seq)
        return self._table(**col_vals)

    async def _create_in_tx(
        self, tx: _InsertExecutor, state: _GraphState, overrides: Mapping[str, _FactoryOverride]
    ) -> T:
        for k, f in self._factories.items():
            state.factories.setdefault(k, f)
        seq, col_vals, fk_vals = self._prepare_row(overrides)
        nested = self._apply_sync_fk_aliases(fk_vals, col_vals, state.cache)
        return await tx.insert(await self._finish_row_in_tx(tx, state, seq, col_vals, nested))

    async def __call__(
        self,
        pool: _InsertExecutor,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> T:
        """Create any missing required FK parents topologically, insert `T`, and return it."""
        explicit_use = _fp._normalize_use(use)
        cache = dict(explicit_use)
        seq, col_vals, fk_vals = self._prepare_row(overrides)
        nested = self._apply_sync_fk_aliases(fk_vals, col_vals, cache)
        if not nested:
            _fp._apply_use_edges(self._table, self._plan, explicit_use, col_vals)
            if not any(
                e.required and not any(c in col_vals for c in e.columns) for e in self._plan.edges
            ):
                _fp._fill_scalars(self._table, self._plan, col_vals, seq)
                with SqlCoverageRecorder.pause():
                    return await pool.insert(self._table(**col_vals))
        state = _GraphState(
            explicit_use=explicit_use,
            cache=cache,
            factories=dict(self._factories),
            in_progress=set(),
        )

        async def _insert(tx: _InsertExecutor) -> T:
            return await tx.insert(await self._finish_row_in_tx(tx, state, seq, col_vals, nested))

        return await _run_in_tx(pool, _insert)

    async def _create_many_in_tx(
        self,
        tx: _InsertExecutor,
        row_specs: tuple[Mapping[str, _FactoryOverride], ...],
        state: _GraphState,
        overrides: Mapping[str, _FactoryOverride],
    ) -> list[T]:
        _fp._validate_override_keys(self._table, self._plan, overrides)
        resolved = dict(overrides)
        for alias, edge in self._plan.edge_by_alias.items():
            if isinstance(val := resolved.get(alias), Mapping):
                resolved[alias] = await self._resolve_edge_parent(
                    tx, state, edge, val, force_fresh=False
                )
        per_row = frozenset(
            e.columns
            for e in self._plan.edges
            if e.columns in self._plan.unique_fk_cols
            and (not e.alias or e.alias not in resolved)
            and e.target_key not in state.explicit_use
            and not any(c in resolved for c in e.columns)
        )
        rows: list[T] = []
        for row_ov in row_specs:
            _fp._validate_override_keys(self._table, self._plan, row_ov)
            seq, col_vals, fk_vals = self._prepare_row(
                _fp._merge_overrides(self._plan, resolved, row_ov)
            )
            nested = self._apply_sync_fk_aliases(fk_vals, col_vals, state.cache)
            rows.append(
                await self._finish_row_in_tx(
                    tx, state, seq, col_vals, nested, per_row_edges=per_row
                )
            )
        return await tx.insert_many(rows)

    async def create_many(
        self,
        pool: _InsertExecutor,
        count_or_rows: _BatchSpec,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> list[T]:
        """Create distinct rows in one transaction, sharing non-unique FK parents."""
        row_specs = _fp._normalize_batch_spec(count_or_rows, method="create_many")
        if not row_specs:
            return []
        explicit_use = _fp._normalize_use(use)
        state = _GraphState(
            explicit_use=explicit_use,
            cache=dict(explicit_use),
            factories=dict(self._factories),
            in_progress=set(),
        )
        return await _run_in_tx(
            pool, lambda tx: self._create_many_in_tx(tx, row_specs, state, overrides)
        )


def _normalize_factories(
    factories: Mapping[type[Table], _FactoryBase] | None,
) -> frozendict[_TableKey, _FactoryBase]:
    if factories is None:
        return frozendict()
    if not isinstance(factories, Mapping):
        raise TypeError(f"factories= expects a Mapping or None, got {type(factories).__name__}")
    out: dict[_TableKey, _FactoryBase] = {}
    for tbl, fac in factories.items():
        if not _fp._is_concrete_table_cls(tbl) or tbl.__pg_abstract__:
            raise TypeError(f"factories= keys must be concrete pg.Table subclasses, got {tbl!r}")
        if not isinstance(fac, _FactoryBase):
            raise TypeError(
                f"factories= values must be Factory instances, got {type(fac).__name__}"
            )
        out[_fp._table_key(tbl)] = fac
    return frozendict(out)


def make_factory[T: Table](
    table: type[T],
    *,
    defaults: _FactoryDefaults | None = None,
    factories: Mapping[type[Table], _FactoryBase] | None = None,
) -> Factory[T]:
    """Create a typed, graph-aware test factory for `table`."""
    _fp._validate_target_table(table)
    plan = _fp._analyze_table(table)
    if defaults is not None and not callable(defaults):
        if not isinstance(defaults, Mapping):
            raise TypeError(
                f"make_factory({table.__name__}) defaults must be a Mapping, callable, or None; "
                f"got {type(defaults).__name__}"
            )
        _fp._validate_override_keys(table, plan, defaults)
        defaults = frozendict(defaults)
    return Factory(table, plan, defaults=defaults, factories=_normalize_factories(factories))


def build[T: Table](
    table: type[T], *, use: Table | Sequence[Table] = (), **overrides: _FactoryOverride
) -> T:
    """One-shot synchronous builder for an unsaved `table` row with smart defaults."""
    return make_factory(table).build(use=use, **overrides)


async def create[T: Table](
    pool: _InsertExecutor,
    table: type[T],
    *,
    use: Table | Sequence[Table] = (),
    **overrides: _FactoryOverride,
) -> T:
    """One-shot graph-aware creator inserting `table` (and any missing required FK parents)."""
    return await make_factory(table)(pool, use=use, **overrides)
