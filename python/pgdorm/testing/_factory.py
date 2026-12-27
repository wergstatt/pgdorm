"""Graph-aware test data factories (`Factory`, `make_factory`, `build`, `create`)."""

import itertools
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol
from weakref import WeakKeyDictionary

from pgdorm.testing._factory_graph import (
    FkSlot,
    concrete_sti_target,
    extract_fk_slots,
    is_all_fk_unique_combo,
    resolve_parent_table,
)
from pgdorm.testing._factory_validate import (
    _BatchSpec,
    apply_fk_alias_override,
    apply_use_parents,
    extract_parent_fk_vals,
    should_skip_auto_col,
    validate_batch_spec,
    validate_target_table,
    validate_use_arg,
)
from pgdorm.testing._factory_values import synthesize_column_value
from pgdorm.testing._root import pgd
from pgdorm.typing import SqlCoverageRecorder, Table

type _FactoryOverride = object
type _FactoryDefaults = Mapping[str, object] | Callable[[int], Mapping[str, object]]

_GLOBAL_SEQ: WeakKeyDictionary[type[Table], itertools.count[int]] = WeakKeyDictionary()
_ONE_SHOT_FACTORIES: WeakKeyDictionary[type[Table], Factory[Table]] = WeakKeyDictionary()


class _InsertExecutor(Protocol):
    async def insert[R: Table](self, row: R) -> R: ...
    async def insert_many[R: Table](self, rows: Sequence[R]) -> list[R]: ...


def _next_global_seq(table: type[Table]) -> int:
    return next(_GLOBAL_SEQ.setdefault(table, itertools.count(1)))


class _FactoryBase:
    """Non-generic base for `Factory[T]`."""


class Factory[T: Table](_FactoryBase):
    """Graph-aware test data factory with deterministic sequences and diamond parent sharing."""

    def __init__(
        self,
        table: type[T],
        *,
        defaults: _FactoryDefaults | None = None,
        factories: Mapping[type[Table], _FactoryBase] | None = None,
    ) -> None:
        self._table: type[T] = table
        self._defaults = defaults
        self._custom_factories: dict[type[Table], Factory[Table]] = {}
        if factories is not None:
            for k, v in factories.items():
                if not (isinstance(k, type) and issubclass(k, pgd.Table) and k is not pgd.Table):
                    raise TypeError(f"factories= keys must be concrete Table classes, got {k!r}")
                if not isinstance(v, Factory):
                    raise TypeError(f"factories= values must be Factory instances, got {v!r}")
                self._custom_factories[k] = v
        self._auto_factories: dict[type[Table], Factory[Table]] = {}
        self._slots: tuple[FkSlot, ...] = extract_fk_slots(table)
        self._slot_by_alias: dict[str, FkSlot] = {s.alias: s for s in self._slots}
        self._col_to_alias: dict[str, str] = {c: s.alias for s in self._slots for c in s.columns}
        self._local_seq: itertools.count[int] = itertools.count(1)

    @property
    def table(self) -> type[T]:
        return self._table

    @property
    def fk_aliases(self) -> tuple[str, ...]:
        return tuple(sorted(self._slot_by_alias))

    def reset(self) -> None:
        self._local_seq = itertools.count(1)
        _GLOBAL_SEQ[self._table] = itertools.count(1)
        for fac in self._auto_factories.values():
            fac.reset()

    def _next_seq(self) -> int:
        return _next_global_seq(self._table)

    def _next_defaults_seq(self) -> int:
        return next(self._local_seq)

    def _resolve_defaults(self, seq: int) -> dict[str, object]:
        if self._defaults is None:
            return {}
        if callable(self._defaults):
            res = self._defaults(seq)
            if not isinstance(res, Mapping):
                msg = f"defaults callable must return a Mapping, got {type(res).__name__}."
                raise TypeError(msg)
            return dict(res)
        return dict(self._defaults)

    def _merge_defaults_and_overrides(
        self, defaults: dict[str, object], overrides: Mapping[str, object]
    ) -> dict[str, object]:
        merged = dict(defaults)
        for key, val in overrides.items():
            if key in self._slot_by_alias:
                for col in self._slot_by_alias[key].columns:
                    merged.pop(col, None)
            elif key in self._col_to_alias:
                merged.pop(self._col_to_alias[key], None)
            merged[key] = val
        return merged

    def _validate_override_keys(self, overrides: Mapping[str, object]) -> None:
        cols: dict[str, object] = getattr(self._table, "__pg_columns__", {})
        for key in overrides:
            if key not in cols and key not in self._slot_by_alias:
                hint = (
                    f" (valid FK aliases: {', '.join(self.fk_aliases)})" if self.fk_aliases else ""
                )
                raise TypeError(
                    f"{self._table.__name__} factory got unexpected override key {key!r}{hint}."
                )
        for alias, slot in self._slot_by_alias.items():
            if alias in overrides:
                clash = [c for c in slot.columns if c in overrides]
                if clash:
                    raise ValueError(
                        f"Conflicting overrides for {self._table.__name__}: "
                        f"cannot pass both {alias}= and {clash[0]}=."
                    )

    def _apply_scalar_and_fk_overrides(
        self,
        combined: Mapping[str, object],
        use_map: dict[type[Table], Table],
        *,
        allow_nested_dicts: bool,
    ) -> tuple[dict[str, object], dict[FkSlot, dict[str, object]]]:
        assigned: dict[str, object] = {}
        nested_dicts: dict[FkSlot, dict[str, object]] = {}
        for key, val in combined.items():
            slot = self._slot_by_alias.get(key)
            if slot is not None:
                apply_fk_alias_override(
                    self._table,
                    slot,
                    val,
                    assigned,
                    nested_dicts,
                    allow_nested_dicts=allow_nested_dicts,
                )
            elif isinstance(val, pgd.Table):
                alias = self._col_to_alias.get(key)
                hint = f"; pass {alias}= instead" if alias else ""
                raise TypeError(
                    f"{self._table.__name__}.{key} expects a scalar value, "
                    f"got {type(val).__name__}{hint}."
                )
            else:
                assigned[key] = val
        apply_use_parents(self._table, self._slots, combined, use_map, assigned, nested_dicts)
        return assigned, nested_dicts

    def _synthesize_row(self, assigned: dict[str, object], seq: int) -> T:
        cols: dict[str, object] = getattr(self._table, "__pg_columns__", {})
        variant_val: object = getattr(self._table, "__pg_variant__", None)
        kwargs: dict[str, object] = {}
        for name, col in cols.items():
            if name in assigned:
                kwargs[name] = assigned[name]
            elif variant_val is not None and (
                getattr(col, "is_discriminator", False) or getattr(col, "discriminator", False)
            ):
                kwargs[name] = variant_val
            elif not should_skip_auto_col(col):
                kwargs[name] = synthesize_column_value(self._table, col, seq)
        return self._table(**kwargs)

    def build(
        self,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> T:
        self._validate_override_keys(overrides)
        use_map = validate_use_arg(use)
        seq = self._next_seq()
        d_seq = self._next_defaults_seq()
        combined = self._merge_defaults_and_overrides(self._resolve_defaults(d_seq), overrides)
        assigned, _ = self._apply_scalar_and_fk_overrides(
            combined, use_map, allow_nested_dicts=False
        )
        return self._synthesize_row(assigned, seq)

    def build_many(
        self,
        count_or_rows: _BatchSpec,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> list[T]:
        row_specs = validate_batch_spec(count_or_rows)
        return [self.build(use=use, **{**overrides, **r}) for r in row_specs]

    def _get_parent_factory(self, parent_cls: type[Table]) -> Factory[Table]:
        if parent_cls in self._custom_factories:
            return self._custom_factories[parent_cls]
        concrete = concrete_sti_target(parent_cls)
        if concrete in self._custom_factories:
            return self._custom_factories[concrete]
        auto = self._auto_factories.get(concrete)
        if auto is None:
            auto = Factory(concrete, factories=self._custom_factories)
            self._auto_factories[concrete] = auto
        return auto

    def _needs_parent_creation(
        self, assigned: dict[str, object], nested_dicts: dict[FkSlot, dict[str, object]]
    ) -> bool:
        return bool(nested_dicts) or any(
            slot.required and not all(c in assigned for c in slot.columns) for slot in self._slots
        )

    async def _resolve_nested_dict_parents(
        self,
        exec_conn: _InsertExecutor,
        nested_dicts: dict[FkSlot, dict[str, object]],
        effective_use: dict[type[Table], Table],
        assigned: dict[str, object],
        created_cache: dict[type[Table], Table],
        visiting: frozenset[type[Table]],
    ) -> None:
        for slot, child_ov in nested_dicts.items():
            parent_cls = resolve_parent_table(self._table, slot.ref_schema, slot.ref_table)
            parent_fac = self._get_parent_factory(parent_cls)
            parent_use = dict(effective_use)
            if "use" in child_ov:
                parent_use.update(validate_use_arg(child_ov.pop("use")))  # ty: ignore[invalid-argument-type]
            next_visiting = visiting if slot.is_self else visiting | {self._table}
            parent_row = await parent_fac._create_one_with_cache(
                exec_conn, parent_use, child_ov, created_cache, next_visiting
            )
            assigned.update(extract_parent_fk_vals(self._table, slot, parent_row))
            if not slot.is_self:
                created_cache[parent_cls] = created_cache[type(parent_row)] = parent_row

    async def _resolve_required_parents(
        self,
        exec_conn: _InsertExecutor,
        effective_use: dict[type[Table], Table],
        assigned: dict[str, object],
        created_cache: dict[type[Table], Table],
        visiting: frozenset[type[Table]],
    ) -> None:
        for slot in self._slots:
            if not slot.required or all(c in assigned for c in slot.columns):
                continue
            if slot.is_self:
                raise ValueError(
                    f"Circular required foreign key on {self._table.__name__}.{slot.columns[0]}."
                )
            parent_cls = resolve_parent_table(self._table, slot.ref_schema, slot.ref_table)
            if parent_cls in visiting:
                raise ValueError(
                    f"Circular required foreign key cycle involving "
                    f"{self._table.__name__} -> {parent_cls.__name__}."
                )
            parent_row = created_cache.get(parent_cls)
            if parent_row is None:
                parent_row = await self._get_parent_factory(parent_cls)._create_one_with_cache(
                    exec_conn, dict(effective_use), {}, created_cache, visiting | {self._table}
                )
                created_cache[parent_cls] = created_cache[type(parent_row)] = parent_row
            for col, fval in extract_parent_fk_vals(self._table, slot, parent_row).items():
                assigned.setdefault(col, fval)

    async def _create_one_with_cache(
        self,
        exec_conn: _InsertExecutor,
        use_map: dict[type[Table], Table],
        overrides: Mapping[str, object],
        created_cache: dict[type[Table], Table],
        visiting: frozenset[type[Table]],
    ) -> T:
        self._validate_override_keys(overrides)
        seq, d_seq = self._next_seq(), self._next_defaults_seq()
        combined = self._merge_defaults_and_overrides(self._resolve_defaults(d_seq), overrides)
        effective_use = {**created_cache, **use_map}
        for key, val in combined.items():
            if key in self._slot_by_alias and isinstance(val, pgd.Table):
                effective_use[type(val)] = val
                sti_root = getattr(type(val), "__pg_sti_root__", None)
                if isinstance(sti_root, type) and issubclass(sti_root, pgd.Table):
                    effective_use[sti_root] = val
        assigned, nested_dicts = self._apply_scalar_and_fk_overrides(
            combined, effective_use, allow_nested_dicts=True
        )
        await self._resolve_nested_dict_parents(
            exec_conn, nested_dicts, effective_use, assigned, created_cache, visiting
        )
        await self._resolve_required_parents(
            exec_conn, effective_use, assigned, created_cache, visiting
        )
        return await exec_conn.insert(self._synthesize_row(assigned, seq))

    async def __call__(
        self,
        pool: _InsertExecutor,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> T:
        self._validate_override_keys(overrides)
        use_map = validate_use_arg(use)
        base_defs = self._resolve_defaults(0) if not callable(self._defaults) else {}
        assigned_peek, nested_peek = self._apply_scalar_and_fk_overrides(
            self._merge_defaults_and_overrides(base_defs, overrides),
            use_map,
            allow_nested_dicts=True,
        )
        tx_fn = getattr(pool, "transaction", None)
        with SqlCoverageRecorder.pause():
            if self._needs_parent_creation(assigned_peek, nested_peek) and callable(tx_fn):
                async with tx_fn() as tx:
                    return await self._create_one_with_cache(
                        tx, use_map, overrides, {}, frozenset({self._table})
                    )
            return await self._create_one_with_cache(
                pool, use_map, overrides, {}, frozenset({self._table})
            )

    def _evict_unique_parents(
        self,
        row_cache: dict[type[Table], Table],
        unique_combo: set[FkSlot],
        shared_overrides: dict[str, object],
    ) -> None:
        for slot in self._slots:
            if slot.is_unique_fk or (slot in unique_combo and slot.alias not in shared_overrides):
                p_cls = resolve_parent_table(self._table, slot.ref_schema, slot.ref_table)
                row_cache.pop(p_cls, None)
                row_cache.pop(concrete_sti_target(p_cls), None)

    async def _materialize_shared_nested(
        self,
        exec_conn: _InsertExecutor,
        use_map: dict[type[Table], Table],
        shared_overrides: dict[str, object],
        shared_cache: dict[type[Table], Table],
    ) -> None:
        for alias, slot in self._slot_by_alias.items():
            val = shared_overrides.get(alias)
            if isinstance(val, Mapping):
                parent_cls = resolve_parent_table(self._table, slot.ref_schema, slot.ref_table)
                parent_row = await self._get_parent_factory(parent_cls)._create_one_with_cache(
                    exec_conn, dict(use_map), dict(val), shared_cache, frozenset({self._table})
                )
                shared_overrides[alias] = parent_row
                shared_cache[parent_cls] = shared_cache[type(parent_row)] = parent_row

    async def create_many(
        self,
        pool: _InsertExecutor,
        count_or_rows: _BatchSpec,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> list[T]:
        row_specs = validate_batch_spec(count_or_rows)
        if not row_specs:
            return []
        self._validate_override_keys(overrides)
        use_map = validate_use_arg(use)
        unique_combo = set(is_all_fk_unique_combo(self._table, self._slots))

        async def _run(exec_conn: _InsertExecutor) -> list[T]:
            shared_cache: dict[type[Table], Table] = {}
            shared_overrides = dict(overrides)
            await self._materialize_shared_nested(
                exec_conn, use_map, shared_overrides, shared_cache
            )
            results: list[T] = []
            for idx, per_row in enumerate(row_specs):
                row_cache = dict(shared_cache)
                if idx > 0:
                    self._evict_unique_parents(row_cache, unique_combo, shared_overrides)
                created = await self._create_one_with_cache(
                    exec_conn,
                    use_map,
                    {**shared_overrides, **per_row},
                    row_cache,
                    frozenset({self._table}),
                )
                for k, v in row_cache.items():
                    shared_cache.setdefault(k, v)
                results.append(created)
            return results

        tx_fn = getattr(pool, "transaction", None)
        with SqlCoverageRecorder.pause():
            if callable(tx_fn):
                async with tx_fn() as tx:
                    return await _run(tx)
            return await _run(pool)


def make_factory[T: Table](
    table: type[T],
    *,
    defaults: _FactoryDefaults | None = None,
    factories: Mapping[type[Table], _FactoryBase] | None = None,
) -> Factory[T]:
    validated = validate_target_table(table)
    if defaults is not None and not isinstance(defaults, Mapping) and not callable(defaults):
        raise TypeError(f"defaults must be a Mapping or callable, got {type(defaults).__name__}.")
    if factories is not None and not isinstance(factories, Mapping):
        raise TypeError(f"factories= expects a Mapping, got {type(factories).__name__}.")
    return Factory(validated, defaults=defaults, factories=factories)  # ty: ignore[invalid-explicit-return]


def _one_shot_factory[T: Table](table: type[T]) -> Factory[T]:
    return _ONE_SHOT_FACTORIES.setdefault(table, make_factory(table))  # ty: ignore[invalid-explicit-return]


def build[T: Table](
    table: type[T], *, use: Table | Sequence[Table] = (), **overrides: _FactoryOverride
) -> T:
    return _one_shot_factory(table).build(use=use, **overrides)


async def create[T: Table](
    pool: _InsertExecutor,
    table: type[T],
    *,
    use: Table | Sequence[Table] = (),
    **overrides: _FactoryOverride,
) -> T:
    return await _one_shot_factory(table)(pool, use=use, **overrides)


__all__ = ["Factory", "_FactoryBase", "build", "create", "make_factory"]
