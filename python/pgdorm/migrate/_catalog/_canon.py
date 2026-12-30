"""Live PostgreSQL expression/default/check/index/policy canonicalizer via rolled-back `pg_temp`."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.enums import OnCommit
from pgdorm.migrate._catalog._canon_ddl import (
    CanonRows,
    apply_canon_to_table,
    build_temp_canon_selects,
    build_temp_index_ddl,
    build_temp_policy_ddl,
    build_temp_table_ddl,
    pack_canon_rows,
)
from pgdorm.migrate._catalog._canon_helpers import (
    build_pin_pg_catalog_stmt,
    build_prepend_search_path_stmt,
    build_restore_policy_search_path_stmt,
    build_restore_search_path_stmt,
    rewrite_policy_for_schemas,
    rewrite_policy_for_temp_helpers,
)
from pgdorm.migrate._catalog._errors import MigrationError
from pgdorm.migrate._catalog._norm_types import can_canon_index_opclasses
from pgdorm.migrate._catalog._snap_index import IndexSnapshot, PolicySnapshot
from pgdorm.migrate._catalog._snap_schema import SchemaSnapshot, TableSnapshot
from pgdorm.migrate.enums import IndexMethod
from pgdorm.model import ColumnIrSpec, TableIrSpec
from pgdorm.query import CompiledQuery, Executable
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import PostgresError, ReadPool, TxOptions

_ = can_canon_index_opclasses  # re-exported for callers/tests

_TABLE_CANON_CACHE: dict[str, TableSnapshot] = {}
_CANON_CACHE_MAX_SIZE = 4096
_CANON_BATCH_SIZE = 32
_FATAL_CANON_SQLSTATE_PREFIXES: tuple[str, ...] = ("08", "53", "57", "58")
_CANON_RECOVERABLE_ERRORS = (PostgresError, RuntimeError, ValueError, TypeError)


def _raise_if_fatal_canon_error(exc: BaseException, *, fatal_on_42501: bool = True) -> None:
    if not isinstance(exc, PostgresError):
        return
    code = exc.sqlstate or ""
    if fatal_on_42501 and code == "42501":
        raise MigrationError(
            f"Cannot compare the schema: PostgreSQL refused a temporary table "
            f"([{code}] {exc.message or exc}). "
            "The role needs the TEMPORARY privilege on the database."
        ) from exc
    if code.startswith(_FATAL_CANON_SQLSTATE_PREFIXES):
        raise MigrationError(
            f"Cannot compare the schema: PostgreSQL refused a temporary table "
            f"([{code}] {exc.message or exc})."
        ) from exc


def _index_needs_canon(ix: IndexSnapshot) -> bool:
    return ix.where_sql is not None or bool(ix.exprs) or any(o is not None for o in ix.opclasses)


def _index_has_unformatted_expr(ix: IndexSnapshot) -> bool:
    return ix.where_sql is not None or bool(ix.exprs)


def _table_needs_canon(tbl: TableSnapshot) -> bool:
    if tbl.checks or tbl.policies or any(ex.where_sql is not None for ex in tbl.excludes):
        return True
    if any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns):
        return True
    return any(_index_needs_canon(ix) for ix in tbl.indexes)


def _table_canon_key(tbl: TableSnapshot, *, has_trgm: bool, schema_sig: str) -> str:
    base = SchemaSnapshot(schema=tbl.schema or "public", tables={tbl.name: tbl}).canonical_hash()
    needs_trgm = any(
        opc is not None and "trgm" in opc.lower() for ix in tbl.indexes for opc in ix.opclasses
    )
    if needs_trgm:
        base = f"{base}:trgm={int(has_trgm)}"
    if tbl.policies:
        base = f"{base}:sig={schema_sig}"
    return base


class _CanonRollbackError(Exception):
    """Sentinel exception used to cleanly roll back `pg_temp` canonicalization DDL."""


class _CanonPipeHandle[T](Protocol):
    def all(self) -> list[T]: ...


class _CanonPipeline(Protocol):
    def _enqueue(
        self,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        with_handle: bool = True,
    ) -> object: ...
    def add[T](self, stmt: Executable[T]) -> _CanonPipeHandle[T]: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> object: ...


class _SavepointCtx(Protocol):
    async def __aenter__(self) -> object: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> object: ...


class _CanonTx(Protocol):
    def savepoint(self) -> _SavepointCtx: ...
    async def _execute_ddl(self, ddl: CompiledDdl) -> object: ...
    def pipeline(self, *, commit: bool = False) -> _CanonPipeline: ...


class _CanonTxCtx(Protocol):
    async def __aenter__(self) -> _CanonTx: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> object: ...


@runtime_checkable
class _CanonPool(Protocol):
    def transaction(self, *, options: TxOptions | None = None) -> _CanonTxCtx: ...


def _index_using_str(using: IndexMethod | str) -> str:
    return using.value if isinstance(using, IndexMethod) else str(using)


def _rows_from_handle(handle: _CanonPipeHandle[object]) -> list[Sequence[object]]:
    return [r for r in handle.all() if isinstance(r, Sequence)]


async def _exec_temp_ddl(
    tx: _CanonTx, ddl: CompiledDdl, *, fatal_on_42501: bool = True
) -> str | None:
    try:
        async with tx.savepoint():
            await tx._execute_ddl(ddl)
    except _CANON_RECOVERABLE_ERRORS as exc:
        _raise_if_fatal_canon_error(exc, fatal_on_42501=fatal_on_42501)
        return str(exc)
    else:
        return None


@dataclass(frozen=True, kw_only=True, slots=True)
class _TempTablePlan:
    table_key: str
    temp_name: str
    table_ddl: CompiledDdl
    index_ddls: tuple[tuple[str, str, CompiledDdl], ...]
    policy_ddls: tuple[tuple[PolicySnapshot, CompiledDdl], ...]
    all_indexes_canon: bool = True
    has_unformatted_index: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class _FallbackResult:
    temp_names: dict[str, str]
    idx_alias_map: dict[str, str]
    rows: CanonRows
    failed_tables: dict[str, str]
    uncacheable: set[str]
    unformatted: set[str]


def _plan_table_index_ddls(
    idx_num: int, tname: str, tbl: TableSnapshot, *, has_trgm: bool
) -> tuple[tuple[tuple[str, str, CompiledDdl], ...], bool, bool]:
    ddls: list[tuple[str, str, CompiledDdl]] = []
    all_ok = True
    unformatted_idx = False
    for j, ix in enumerate(tbl.indexes):
        if not _index_needs_canon(ix):
            continue
        using = _index_using_str(ix.using)
        if not can_canon_index_opclasses(ix.opclasses, has_pg_trgm=has_trgm, using=using):
            all_ok = False
            if _index_has_unformatted_expr(ix):
                unformatted_idx = True
            continue
        iname = f"_pgd_cix_{idx_num}_{j}"
        ddls.append((ix.name, iname, build_temp_index_ddl(tname, iname, ix)))
    return tuple(ddls), all_ok, unformatted_idx


def _plan_temp_canon(desired: SchemaSnapshot, *, has_trgm: bool) -> list[_TempTablePlan]:
    name_counts: dict[str, int] = {}
    for tbl in desired.tables.values():
        name_counts[tbl.name] = name_counts.get(tbl.name, 0) + 1
    plans: list[_TempTablePlan] = []
    for i, (tkey, tbl) in enumerate(sorted(desired.tables.items())):
        tname = tbl.name if name_counts[tbl.name] == 1 else f"_pgdm_canon_{i}_{tbl.name}"[:60]
        idx_ddls, idx_ok, idx_unfmt = _plan_table_index_ddls(i, tname, tbl, has_trgm=has_trgm)
        pol_ddls = tuple((pol, build_temp_policy_ddl(tname, pol)) for pol in tbl.policies)
        plans.append(
            _TempTablePlan(
                table_key=tkey,
                temp_name=tname,
                table_ddl=build_temp_table_ddl(tname, tbl),
                index_ddls=idx_ddls,
                policy_ddls=pol_ddls,
                all_indexes_canon=idx_ok,
                has_unformatted_index=idx_unfmt,
            )
        )
    return plans


async def _stage_table_plan(
    tx: _CanonTx,
    plan: _TempTablePlan,
    *,
    idx_alias_map: dict[str, str],
    failed_policies: list[tuple[str, str, PolicySnapshot]],
) -> str | None:
    first_err: str | None = None
    for orig_name, iname, ddl in plan.index_ddls:
        err = await _exec_temp_ddl(tx, ddl)
        if err is None:
            idx_alias_map[f"{plan.temp_name}:{orig_name}"] = iname
        else:
            first_err = first_err or err
    for pol, ddl in plan.policy_ddls:
        if await _exec_temp_ddl(tx, ddl) is not None:
            failed_policies.append((plan.table_key, plan.temp_name, pol))
    return first_err


def _policy_referenced_tables(
    full_desired: SchemaSnapshot,
    failed_policies: list[tuple[str, str, PolicySnapshot]],
) -> list[TableSnapshot]:
    pol_text = " ".join(
        f"{pol.using_sql or ''} {pol.with_check_sql or ''}".lower() for _, _, pol in failed_policies
    )
    matched = [tbl for tbl in full_desired.tables.values() if tbl.name.lower() in pol_text]
    return matched or list(full_desired.tables.values())[:_CANON_BATCH_SIZE]


async def _try_ephemeral_schema_stubs(
    tx: _CanonTx,
    full_desired: SchemaSnapshot,
    stub_tables: list[TableSnapshot],
) -> tuple[dict[str, str], dict[str, str], dict[str, frozenset[str]]] | None:
    orig_schemas = sorted({t.schema or full_desired.schema for t in stub_tables})
    schema_map: dict[str, str] = {}
    reverse_map: dict[str, str] = {}
    for i, sch in enumerate(orig_schemas):
        eph = f"_pgdm_cs_{i}"
        err = await _exec_temp_ddl(
            tx, CompiledDdl.create_schema(eph, if_not_exists=False), fatal_on_42501=False
        )
        if err is not None:
            return None
        schema_map[sch] = eph
        reverse_map[eph] = sch
    tables_by_sch: dict[str, set[str]] = {}
    for tbl in stub_tables:
        orig_sch = tbl.schema or full_desired.schema
        eph_sch = schema_map[orig_sch]
        cols = tuple(
            ColumnIrSpec(name=c.name, pg_type=c.pg_type, nullable=True) for c in tbl.columns
        )
        stub = TableIrSpec(name=tbl.name, schema=eph_sch, columns=cols)
        await _exec_temp_ddl(
            tx, CompiledDdl.create_table(stub, if_not_exists=False), fatal_on_42501=False
        )
        tables_by_sch.setdefault(orig_sch, set()).add(tbl.name)
    return schema_map, reverse_map, {k: frozenset(v) for k, v in tables_by_sch.items()}


async def _stage_pg_temp_stubs(
    tx: _CanonTx,
    full_desired: SchemaSnapshot,
    stub_tables: list[TableSnapshot],
) -> tuple[dict[tuple[str, str], str], dict[str, tuple[str, str]]]:
    temp_map: dict[tuple[str, str], str] = {}
    reverse_temp_map: dict[str, tuple[str, str]] = {}
    for i, tbl in enumerate(stub_tables):
        orig_sch = tbl.schema or full_desired.schema
        helper = f"_pgdm_ch_{i}_{tbl.name}"[:60]
        cols = tuple(
            ColumnIrSpec(name=c.name, pg_type=c.pg_type, nullable=True) for c in tbl.columns
        )
        stub = TableIrSpec(name=helper, schema="pg_temp", columns=cols, temp_mode=OnCommit.DROP)
        err = await _exec_temp_ddl(
            tx, CompiledDdl.create_table(stub, if_not_exists=False), fatal_on_42501=False
        )
        if err is None:
            temp_map[(orig_sch, tbl.name)] = helper
            reverse_temp_map[helper] = (orig_sch, tbl.name)
    return temp_map, reverse_temp_map


async def _retry_failed_policies(
    tx: _CanonTx,
    full_desired: SchemaSnapshot,
    failed_policies: list[tuple[str, str, PolicySnapshot]],
    failed_tables: dict[str, str],
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    stub_tables = _policy_referenced_tables(full_desired, failed_policies)
    eph = await _try_ephemeral_schema_stubs(tx, full_desired, stub_tables)
    if eph is not None:
        schema_map, reverse_schema_map, schema_tables = eph
        eph_order = [
            *([schema_map[full_desired.schema]] if full_desired.schema in schema_map else []),
            *(v for k, v in schema_map.items() if k != full_desired.schema),
        ]
        async with tx.pipeline() as pipe:
            pipe.add(build_prepend_search_path_stmt(eph_order))
        try:
            for tkey, tname, pol in failed_policies:
                rewritten = rewrite_policy_for_schemas(pol, schema_map, schema_tables)
                err = await _exec_temp_ddl(tx, build_temp_policy_ddl(tname, rewritten))
                if err is not None:
                    failed_tables.setdefault(tkey, err)
        finally:
            async with tx.pipeline() as pipe:
                pipe.add(build_restore_policy_search_path_stmt())
        return reverse_schema_map, {}

    temp_map, reverse_temp_map = await _stage_pg_temp_stubs(tx, full_desired, stub_tables)
    for tkey, tname, pol in failed_policies:
        rewritten = rewrite_policy_for_temp_helpers(pol, temp_map)
        err = await _exec_temp_ddl(tx, build_temp_policy_ddl(tname, rewritten))
        if err is not None:
            failed_tables.setdefault(tkey, err)
    return {}, reverse_temp_map


async def _stage_missing_extensions(tx: _CanonTx, missing_exts: tuple[str, ...]) -> frozenset[str]:
    created: set[str] = set()
    for ext in missing_exts:
        err = await _exec_temp_ddl(
            tx, CompiledDdl.create_extension(ext, if_not_exists=True), fatal_on_42501=False
        )
        if err is None:
            created.add(ext)
    return frozenset(created)


async def _stage_temp_objects(
    tx: _CanonTx,
    batch_desired: SchemaSnapshot,
    full_desired: SchemaSnapshot,
    has_trgm: bool,
) -> tuple[
    dict[str, str],
    dict[str, str],
    dict[str, str],
    set[str],
    set[str],
    dict[str, str],
    dict[str, tuple[str, str]],
]:
    plans = _plan_temp_canon(batch_desired, has_trgm=has_trgm)
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    failed_tables: dict[str, str] = {}
    uncacheable: set[str] = set()
    unformatted: set[str] = set()
    failed_policies: list[tuple[str, str, PolicySnapshot]] = []
    for plan in plans:
        if not plan.all_indexes_canon:
            uncacheable.add(plan.table_key)
        if plan.has_unformatted_index:
            unformatted.add(plan.table_key)
        tbl_err = await _exec_temp_ddl(tx, plan.table_ddl)
        if tbl_err is not None:
            failed_tables[plan.table_key] = tbl_err
            continue
        temp_names[plan.table_key] = plan.temp_name
        idx_err = await _stage_table_plan(
            tx, plan, idx_alias_map=idx_alias_map, failed_policies=failed_policies
        )
        if idx_err is not None:
            failed_tables.setdefault(plan.table_key, idx_err)
    rev_schema_map: dict[str, str] = {}
    rev_temp_map: dict[str, tuple[str, str]] = {}
    if failed_policies:
        rev_schema_map, rev_temp_map = await _retry_failed_policies(
            tx, full_desired, failed_policies, failed_tables
        )
    return (
        temp_names,
        idx_alias_map,
        failed_tables,
        uncacheable,
        unformatted,
        rev_schema_map,
        rev_temp_map,
    )


async def _fetch_temp_canon_rows(
    tx: _CanonTx,
    temp_names: list[str],
    *,
    include_policies: bool = False,
    reverse_schema_map: Mapping[str, str] | None = None,
    reverse_temp_map: Mapping[str, tuple[str, str]] | None = None,
) -> CanonRows:
    bundle = build_temp_canon_selects(temp_names, include_policies=include_policies)
    async with tx.pipeline() as pipe:
        pipe.add(build_pin_pg_catalog_stmt())
        h_attr = pipe.add(bundle.attr)
        h_ad = pipe.add(bundle.ad)
        h_con = pipe.add(bundle.con)
        h_idx = pipe.add(bundle.idx)
        h_pol = pipe.add(bundle.pol) if bundle.pol is not None else None
        pipe.add(build_restore_search_path_stmt())
    return pack_canon_rows(
        _rows_from_handle(h_attr),
        _rows_from_handle(h_ad),
        _rows_from_handle(h_con),
        _rows_from_handle(h_idx),
        _rows_from_handle(h_pol) if h_pol is not None else (),
        reverse_schema_map=reverse_schema_map,
        reverse_temp_map=reverse_temp_map,
    )


def _collect_fast_canon_ddls(
    desired: SchemaSnapshot, *, has_trgm: bool
) -> tuple[list[CompiledDdl], dict[str, str], dict[str, str], set[str], set[str], bool]:
    plans = _plan_temp_canon(desired, has_trgm=has_trgm)
    ddls: list[CompiledDdl] = []
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    uncacheable: set[str] = set()
    unformatted: set[str] = set()
    has_policies = False
    for plan in plans:
        if not plan.all_indexes_canon:
            uncacheable.add(plan.table_key)
        if plan.has_unformatted_index:
            unformatted.add(plan.table_key)
        ddls.append(plan.table_ddl)
        temp_names[plan.table_key] = plan.temp_name
        for orig_name, iname, ddl in plan.index_ddls:
            ddls.append(ddl)
            idx_alias_map[f"{plan.temp_name}:{orig_name}"] = iname
        for _, ddl in plan.policy_ddls:
            has_policies = True
            ddls.append(ddl)
    return ddls, temp_names, idx_alias_map, uncacheable, unformatted, has_policies


async def _try_fast_1rtt_canon(
    pool: _CanonPool, desired: SchemaSnapshot, has_trgm: bool
) -> tuple[dict[str, str], dict[str, str], CanonRows, set[str], set[str]] | None:
    """Fast 1-RTT `pg_temp` canonicalization using `ON COMMIT DROP` + fused `COMMIT`."""
    ddls, temp_names, idx_alias_map, uncacheable, unformatted, has_policies = (
        _collect_fast_canon_ddls(desired, has_trgm=has_trgm)
    )
    bundle = build_temp_canon_selects(list(temp_names.values()), include_policies=has_policies)
    try:
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            for ddl in ddls:
                cq = CompiledQuery(sql=ddl.sql, params=(), op_tag="ddl", cacheable=False)
                pipe._enqueue(None, cq, with_handle=False)
            pipe.add(build_pin_pg_catalog_stmt())
            h_attr = pipe.add(bundle.attr)
            h_ad = pipe.add(bundle.ad)
            h_con = pipe.add(bundle.con)
            h_idx = pipe.add(bundle.idx)
            h_pol = pipe.add(bundle.pol) if bundle.pol is not None else None
            pipe.add(build_restore_search_path_stmt())
    except _CANON_RECOVERABLE_ERRORS as exc:
        _raise_if_fatal_canon_error(exc)
        return None
    else:
        rows = pack_canon_rows(
            _rows_from_handle(h_attr),
            _rows_from_handle(h_ad),
            _rows_from_handle(h_con),
            _rows_from_handle(h_idx),
            _rows_from_handle(h_pol) if h_pol is not None else (),
        )
        return temp_names, idx_alias_map, rows, uncacheable, unformatted


def _trigger_rollback() -> None:
    raise _CanonRollbackError


async def _run_fallback_canon(
    pool: _CanonPool,
    batch_desired: SchemaSnapshot,
    full_desired: SchemaSnapshot | None = None,
    *,
    has_trgm: bool,
    missing_exts: tuple[str, ...] = (),
) -> _FallbackResult:
    eff_full = full_desired if full_desired is not None else batch_desired
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    failed_tables: dict[str, str] = {}
    uncacheable: set[str] = set()
    unformatted: set[str] = set()
    rows = CanonRows(attrs={}, attrdefs={}, checks={}, indexes={}, policies={})
    try:
        async with pool.transaction(options=TxOptions(max_savepoints=1024)) as tx:
            created_exts = (
                await _stage_missing_extensions(tx, missing_exts) if missing_exts else frozenset()
            )
            eff_trgm = has_trgm or ("pg_trgm" in created_exts)
            (
                temp_names,
                idx_alias_map,
                failed_tables,
                uncacheable,
                unformatted,
                rev_sch_map,
                rev_tmp_map,
            ) = await _stage_temp_objects(tx, batch_desired, eff_full, eff_trgm)
            if temp_names:
                has_pols = any(t.policies for t in batch_desired.tables.values())
                rows = await _fetch_temp_canon_rows(
                    tx,
                    list(temp_names.values()),
                    include_policies=has_pols,
                    reverse_schema_map=rev_sch_map,
                    reverse_temp_map=rev_tmp_map,
                )
            _trigger_rollback()
    except _CanonRollbackError:
        pass
    return _FallbackResult(
        temp_names=temp_names,
        idx_alias_map=idx_alias_map,
        rows=rows,
        failed_tables=failed_tables,
        uncacheable=uncacheable,
        unformatted=unformatted,
    )


def _store_canon_cache(key: str, tbl: TableSnapshot) -> None:
    if key in _TABLE_CANON_CACHE:
        _TABLE_CANON_CACHE.pop(key)
    elif len(_TABLE_CANON_CACHE) >= _CANON_CACHE_MAX_SIZE:
        _TABLE_CANON_CACHE.pop(next(iter(_TABLE_CANON_CACHE)))
    _TABLE_CANON_CACHE[key] = tbl


def _check_existing_canon_failures(
    desired: SchemaSnapshot,
    failed_tables: dict[str, str],
    existing_tables: frozenset[str] | set[str] | None,
) -> None:
    if not existing_tables or not failed_tables:
        return
    bad = sorted(
        tkey
        for tkey in failed_tables
        if tkey in existing_tables or desired.tables[tkey].name in existing_tables
    )
    if bad:
        details = "; ".join(f"{k}: {failed_tables[k]}" for k in bad)
        raise MigrationError(
            f"Cannot compare existing table(s) {', '.join(bad)}: "
            f"PostgreSQL rejected temporary canonicalization DDL ({details})."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _CanonBatchState:
    has_trgm: bool
    missing_exts: tuple[str, ...]
    fallback_exts: tuple[str, ...]
    key_map: dict[str, str]
    resolved: dict[str, TableSnapshot]
    failed_tables: dict[str, str]
    unformatted_tables: set[str]


async def _canonicalize_batch(
    pool: _CanonPool,
    batch: dict[str, TableSnapshot],
    full_desired: SchemaSnapshot,
    state: _CanonBatchState,
) -> None:
    batch_desired = replace(full_desired, tables=batch)
    fast = (
        None
        if state.missing_exts
        else await _try_fast_1rtt_canon(pool, batch_desired, state.has_trgm)
    )
    if fast is not None:
        temp_names, idx_alias_map, rows, uncacheable, batch_unfmt = fast
        batch_failed: dict[str, str] = {}
    else:
        fb = await _run_fallback_canon(
            pool,
            batch_desired,
            full_desired,
            has_trgm=state.has_trgm,
            missing_exts=state.fallback_exts,
        )
        temp_names, idx_alias_map, rows = fb.temp_names, fb.idx_alias_map, fb.rows
        batch_failed, uncacheable, batch_unfmt = fb.failed_tables, fb.uncacheable, fb.unformatted
    state.failed_tables.update(batch_failed)
    state.unformatted_tables.update(batch_failed)
    state.unformatted_tables.update(batch_unfmt)
    for tkey, tbl in batch.items():
        canon_tbl = apply_canon_to_table(tbl, temp_names.get(tkey), rows, idx_alias_map)
        state.resolved[tkey] = canon_tbl
        if tkey not in batch_failed and tkey not in uncacheable:
            _store_canon_cache(state.key_map[tkey], canon_tbl)


def _schema_columns_sig(desired: SchemaSnapshot) -> str:
    parts = [
        f"{k}({','.join(f'{c.name}:{c.pg_type}' for c in t.columns)})"
        for k, t in sorted(desired.tables.items())
    ]
    return ";".join(parts)


async def canonicalize_snapshot_with_pg_report(
    pool: ReadPool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    existing_tables: frozenset[str] | set[str] | None = None,
) -> tuple[SchemaSnapshot, tuple[str, ...]]:
    """Canonicalize `desired` with live PG and also return any table keys left unformatted."""
    if not desired.tables or not isinstance(pool, _CanonPool):
        return desired, ()
    installed = frozenset(installed_extensions) if installed_extensions is not None else frozenset()
    missing_exts = (
        tuple(sorted(set(desired.extensions) - installed))
        if installed_extensions is not None
        else ()
    )
    fallback_exts = (
        missing_exts if installed_extensions is not None else tuple(sorted(desired.extensions))
    )
    has_trgm_installed = (
        "pg_trgm" in installed
        if installed_extensions is not None
        else "pg_trgm" in desired.extensions
    )
    cache_trgm = has_trgm_installed or ("pg_trgm" in desired.extensions)
    schema_sig = _schema_columns_sig(desired)

    resolved: dict[str, TableSnapshot] = {}
    uncached: dict[str, TableSnapshot] = {}
    key_map: dict[str, str] = {}
    for tkey, tbl in desired.tables.items():
        if not _table_needs_canon(tbl):
            resolved[tkey] = tbl
            continue
        ck = _table_canon_key(tbl, has_trgm=cache_trgm, schema_sig=schema_sig)
        hit = _TABLE_CANON_CACHE.pop(ck, None)
        if hit is not None:
            _TABLE_CANON_CACHE[ck] = hit
            resolved[tkey] = hit
            continue
        uncached[tkey] = tbl
        key_map[tkey] = ck

    if not uncached:
        return replace(desired, tables=resolved), ()

    state = _CanonBatchState(
        has_trgm=has_trgm_installed,
        missing_exts=missing_exts,
        fallback_exts=fallback_exts,
        key_map=key_map,
        resolved=resolved,
        failed_tables={},
        unformatted_tables=set(),
    )
    items = list(uncached.items())
    for start in range(0, len(items), _CANON_BATCH_SIZE):
        batch = dict(items[start : start + _CANON_BATCH_SIZE])
        await _canonicalize_batch(pool, batch, desired, state)
    _check_existing_canon_failures(desired, state.failed_tables, existing_tables)
    return replace(desired, tables=state.resolved), tuple(sorted(state.unformatted_tables))


async def canonicalize_snapshot_with_pg(
    pool: ReadPool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    existing_tables: frozenset[str] | set[str] | None = None,
) -> SchemaSnapshot:
    """Canonicalize desired snapshot expressions using live PostgreSQL catalog formatting."""
    snap, _ = await canonicalize_snapshot_with_pg_report(
        pool,
        desired,
        installed_extensions=installed_extensions,
        existing_tables=existing_tables,
    )
    return snap
