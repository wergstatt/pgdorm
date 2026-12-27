"""Live PostgreSQL expression/default/check/index/policy canonicalizer via rolled-back `pg_temp`."""

from collections.abc import Sequence
from dataclasses import replace
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.migrate._catalog._canon_rows import (
    CanonRows,
    TempColSpec,
    TempTableSpec,
    apply_canon_to_table,
    build_temp_canon_selects,
    build_temp_index_ddl,
    build_temp_policy_ddl,
    build_temp_table_ddl,
    can_canon_index_opclasses,
    pack_canon_rows,
)
from pgdorm.migrate._catalog._snap_index import PolicySnapshot
from pgdorm.migrate._catalog._snap_schema import SchemaSnapshot, TableSnapshot
from pgdorm.migrate.enums import IndexMethod
from pgdorm.query import CompiledQuery, Executable
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import PostgresError, TxOptions

_CANON_CACHE: dict[str, SchemaSnapshot] = {}
_CANON_RECOVERABLE_ERRORS = (PostgresError, RuntimeError, ValueError, TypeError)


def clear_canon_cache() -> None:
    """Clear the process-local `pg_temp` canonicalization cache."""
    _CANON_CACHE.clear()


class _CanonRollbackError(Exception):
    """Sentinel exception used to cleanly roll back `pg_temp` canonicalization DDL."""


class _CanonPipeHandle[T](Protocol):
    def all(self) -> list[T]: ...


class _CanonPipeline(Protocol):
    def _enqueue(
        self,
        stmt: object,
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


async def _exec_temp_ddl(tx: _CanonTx, ddl: CompiledDdl) -> bool:
    try:
        async with tx.savepoint():
            await tx._execute_ddl(ddl)
    except _CANON_RECOVERABLE_ERRORS:
        return False
    else:
        return True


async def _stage_table_objects(
    tx: _CanonTx,
    idx_num: int,
    tname: str,
    tbl: TableSnapshot,
    *,
    has_trgm: bool,
    idx_alias_map: dict[str, str],
    failed_policies: list[tuple[str, PolicySnapshot]],
) -> bool:
    all_ok = True
    for j, ix in enumerate(tbl.indexes):
        using = _index_using_str(ix.using)
        if not can_canon_index_opclasses(ix.opclasses, has_pg_trgm=has_trgm, using=using):
            all_ok = False
            continue
        iname = f"_pgd_cix_{idx_num}_{j}"
        if await _exec_temp_ddl(tx, build_temp_index_ddl(tname, iname, ix)):
            idx_alias_map[f"{tname}:{ix.name}"] = iname
        else:
            all_ok = False
    for pol in tbl.policies:
        if not await _exec_temp_ddl(tx, build_temp_policy_ddl(tname, pol)):
            failed_policies.append((tname, pol))
    return all_ok


async def _retry_failed_policies(
    tx: _CanonTx,
    desired: SchemaSnapshot,
    failed_policies: list[tuple[str, PolicySnapshot]],
) -> bool:
    for sch in sorted({t.schema or desired.schema for t in desired.tables.values()}):
        await _exec_temp_ddl(tx, CompiledDdl.create_schema(sch, if_not_exists=True))
    for tbl in desired.tables.values():
        sch = tbl.schema or desired.schema
        cols = tuple(TempColSpec(name=c.name, pg_type=c.pg_type) for c in tbl.columns)
        stub = TempTableSpec(name=tbl.name, schema=sch, columns=cols, checks=(), temp=None)
        await _exec_temp_ddl(tx, CompiledDdl.create_table(stub, if_not_exists=True))
    all_ok = True
    for tname, pol in failed_policies:
        if not await _exec_temp_ddl(tx, build_temp_policy_ddl(tname, pol)):
            all_ok = False
    return all_ok


async def _stage_temp_objects(
    tx: _CanonTx, desired: SchemaSnapshot, has_trgm: bool
) -> tuple[dict[str, str], dict[str, str], bool]:
    name_counts: dict[str, int] = {}
    for tbl in desired.tables.values():
        name_counts[tbl.name] = name_counts.get(tbl.name, 0) + 1

    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    all_ok = True
    failed_policies: list[tuple[str, PolicySnapshot]] = []
    for i, (tkey, tbl) in enumerate(sorted(desired.tables.items())):
        tname = tbl.name if name_counts[tbl.name] == 1 else f"_pgd_canon_{i}_{tbl.name}"[:60]
        if not await _exec_temp_ddl(tx, build_temp_table_ddl(tname, tbl)):
            all_ok = False
            continue
        temp_names[tkey] = tname
        ok = await _stage_table_objects(
            tx,
            i,
            tname,
            tbl,
            has_trgm=has_trgm,
            idx_alias_map=idx_alias_map,
            failed_policies=failed_policies,
        )
        all_ok = all_ok and ok
    if failed_policies:
        all_ok = await _retry_failed_policies(tx, desired, failed_policies) and all_ok
    return temp_names, idx_alias_map, all_ok


async def _fetch_temp_canon_rows(tx: _CanonTx, temp_names: list[str]) -> CanonRows:
    bundle = build_temp_canon_selects(temp_names, include_policies=True)
    async with tx.pipeline() as pipe:
        h_attr = pipe.add(bundle.attr)
        h_ad = pipe.add(bundle.ad)
        h_con = pipe.add(bundle.con)
        h_idx = pipe.add(bundle.idx)
        h_pol = pipe.add(bundle.pol) if bundle.pol is not None else None
    return pack_canon_rows(
        _rows_from_handle(h_attr),
        _rows_from_handle(h_ad),
        _rows_from_handle(h_con),
        _rows_from_handle(h_idx),
        _rows_from_handle(h_pol) if h_pol is not None else (),
    )


async def _try_fast_1rtt_canon(
    pool: _CanonPool, desired: SchemaSnapshot, has_trgm: bool
) -> tuple[dict[str, str], dict[str, str], CanonRows] | None:
    """Fast 1-RTT `pg_temp` canonicalization using `ON COMMIT DROP` + fused `COMMIT`."""
    if any(tbl.policies for tbl in desired.tables.values()):
        return None
    ddls: list[CompiledDdl] = []
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    for i, (tkey, tbl) in enumerate(sorted(desired.tables.items())):
        tname = f"_pgdorm_canon_{i}_{tbl.name}"[:60]
        ddls.append(build_temp_table_ddl(tname, tbl))
        temp_names[tkey] = tname
        for j, ix in enumerate(tbl.indexes):
            using = _index_using_str(ix.using)
            if not can_canon_index_opclasses(ix.opclasses, has_pg_trgm=has_trgm, using=using):
                return None
            iname = f"_pgd_cix_{i}_{j}"
            ddls.append(build_temp_index_ddl(tname, iname, ix))
            idx_alias_map[f"{tname}:{ix.name}"] = iname

    bundle = build_temp_canon_selects(list(temp_names.values()), include_policies=False)
    try:
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            for ddl in ddls:
                cq = CompiledQuery(sql=ddl.sql, params=(), op_tag="ddl", cacheable=False)
                pipe._enqueue(None, cq, with_handle=False)
            h_attr = pipe.add(bundle.attr)
            h_ad = pipe.add(bundle.ad)
            h_con = pipe.add(bundle.con)
            h_idx = pipe.add(bundle.idx)
    except _CANON_RECOVERABLE_ERRORS:
        return None
    else:
        rows = pack_canon_rows(
            _rows_from_handle(h_attr),
            _rows_from_handle(h_ad),
            _rows_from_handle(h_con),
            _rows_from_handle(h_idx),
            (),
        )
        return temp_names, idx_alias_map, rows


def _trigger_rollback() -> None:
    raise _CanonRollbackError


async def _run_fallback_canon(
    pool: _CanonPool, desired: SchemaSnapshot, *, has_trgm: bool
) -> tuple[dict[str, str], dict[str, str], CanonRows, bool]:
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    all_ok = True
    rows = CanonRows(attrs={}, attrdefs={}, checks={}, indexes={}, policies={})
    try:
        async with pool.transaction(options=TxOptions(max_savepoints=1024)) as tx:
            temp_names, idx_alias_map, all_ok = await _stage_temp_objects(tx, desired, has_trgm)
            if temp_names:
                rows = await _fetch_temp_canon_rows(tx, list(temp_names.values()))
            _trigger_rollback()
    except _CanonRollbackError:
        pass
    return temp_names, idx_alias_map, rows, all_ok


async def canonicalize_snapshot_with_pg(
    pool: object,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | set[str] | tuple[str, ...] | None = None,
) -> SchemaSnapshot:
    """Canonicalize desired snapshot expressions using live PostgreSQL catalog formatting."""
    ext_set = set(desired.extensions)
    if installed_extensions is not None:
        ext_set.update(installed_extensions)
    has_trgm = "pg_trgm" in ext_set
    needs_trgm = any(
        opc is not None and "trgm" in opc.lower()
        for tbl in desired.tables.values()
        for ix in tbl.indexes
        for opc in ix.opclasses
    )
    cache_key = (
        f"{desired.canonical_hash()}:trgm={int(has_trgm)}"
        if needs_trgm
        else desired.canonical_hash()
    )
    cached = _CANON_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if not desired.tables or not isinstance(pool, _CanonPool):
        _CANON_CACHE[cache_key] = desired
        return desired
    fast = await _try_fast_1rtt_canon(pool, desired, has_trgm)
    if fast is not None:
        temp_names, idx_alias_map, rows = fast
        all_ok = True
    else:
        temp_names, idx_alias_map, rows, all_ok = await _run_fallback_canon(
            pool, desired, has_trgm=has_trgm
        )

    new_tables = {
        tkey: apply_canon_to_table(tbl, temp_names.get(tkey), rows, idx_alias_map)
        for tkey, tbl in desired.tables.items()
    }
    result = replace(desired, tables=new_tables)
    if all_ok:
        _CANON_CACHE[cache_key] = result
    return result
