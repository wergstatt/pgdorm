"""Live PostgreSQL expression/default/check/index/policy canonicalizer via rolled-back `pg_temp`."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.enums import GeneratedMode, OnCommit
from pgdorm.migrate._catalog._errors import MigrationError
from pgdorm.migrate._catalog._from_pg_parse import as_int, parse_indexdef
from pgdorm.migrate._catalog._norm_types import (
    can_canon_index_opclasses,
    extract_check_expr,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgPolicy,
)
from pgdorm.migrate._catalog._snap_index import IndexSnapshot, PolicySnapshot
from pgdorm.migrate._catalog._snap_parts import CheckSnapshot, ColumnSnapshot, ExcludeSnapshot
from pgdorm.migrate._catalog._snap_schema import SchemaSnapshot, TableSnapshot
from pgdorm.migrate.enums import IndexMethod
from pgdorm.model import ColumnIrSpec, ResolvedCheck, TableIrSpec, func
from pgdorm.query import CompiledQuery, Executable, ReadQuery, select
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import PostgresError, ReadPool, TxOptions


@dataclass(frozen=True, kw_only=True, slots=True)
class CanonRows:
    attrs: dict[str, dict[int, tuple[str, str]]]
    attrdefs: dict[str, dict[int, str]]
    checks: dict[str, dict[str, str]]
    indexes: dict[str, dict[str, IndexSnapshot]]
    policies: dict[str, dict[str, tuple[str | None, str | None]]]


@dataclass(frozen=True, kw_only=True, slots=True)
class CanonSelectBundle:
    attr: ReadQuery[object]
    ad: ReadQuery[object]
    con: ReadQuery[object]
    idx: ReadQuery[object]
    pol: ReadQuery[object] | None


def build_temp_table_ddl(tname: str, tbl: TableSnapshot) -> CompiledDdl:
    cols = tuple(
        ColumnIrSpec(
            name=c.name,
            pg_type=c.pg_type,
            nullable=True,
            default_sql=None if c.generated_expr is not None else c.default_sql,
            generated_expr_sql=c.generated_expr,
            generated_mode=(GeneratedMode.STORED if c.generated_stored else GeneratedMode.VIRTUAL),
        )
        for c in tbl.columns
    )
    checks = tuple(
        ResolvedCheck(name=ck.name, expr_sql=ck.expr_sql, enforced=ck.enforced) for ck in tbl.checks
    )
    ex_checks = tuple(
        ResolvedCheck(name=f"_pgd_exw_{j}", expr_sql=ex.where_sql, enforced=True)
        for j, ex in enumerate(tbl.excludes)
        if ex.where_sql is not None
    )
    spec = TableIrSpec(
        name=tname,
        schema="pg_temp",
        columns=cols,
        checks=(*checks, *ex_checks),
        temp_mode=OnCommit.DROP,
    )
    return CompiledDdl.create_table(spec, if_not_exists=False)


def build_temp_index_ddl(tname: str, iname: str, ix: IndexSnapshot) -> CompiledDdl:
    temp_ix = replace(ix, name=iname)
    return CompiledDdl.create_index(temp_ix, if_not_exists=False, schema="pg_temp", table=tname)


def build_temp_policy_ddl(tname: str, pol: PolicySnapshot) -> CompiledDdl:
    return CompiledDdl.create_policy(
        "pg_temp",
        tname,
        pol.name,
        cmd=pol.cmd.value,
        permissive=pol.permissive,
        roles=("PUBLIC",),
        using_sql=pol.using_sql,
        with_check_sql=pol.with_check_sql,
    )


def build_temp_canon_selects(temp_names: list[str], *, include_policies: bool) -> CanonSelectBundle:
    tbl_rel, idx_rel = PgClass.alias("tbl_rel"), PgClass.alias("idx_rel")
    q_attr: ReadQuery[object] = (
        select(PgAttribute)
        .columns(
            PgClass.relname,
            PgAttribute.attnum,
            PgAttribute.attname,
            PgAttribute.attgenerated,
        )
        .join(PgClass, on=PgAttribute.attrelid == PgClass.oid)
        .where(
            PgClass.relpersistence == "t",
            PgClass.relname.in_any(temp_names),
            PgAttribute.attnum > 0,
        )
        .allow_seq_scan(reason="pg_temp canonicalization attribute read")
    )
    q_ad: ReadQuery[object] = (
        select(PgAttrdef)
        .columns(
            PgClass.relname,
            PgAttrdef.adnum,
            func("pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
        )
        .join(PgClass, on=PgAttrdef.adrelid == PgClass.oid)
        .where(PgClass.relpersistence == "t", PgClass.relname.in_any(temp_names))
        .allow_seq_scan(reason="pg_temp canonicalization attrdef read")
    )
    q_con: ReadQuery[object] = (
        select(PgConstraint)
        .columns(
            PgClass.relname,
            PgConstraint.conname,
            func("pg_get_constraintdef", PgConstraint.oid, True),
        )
        .join(PgClass, on=PgConstraint.conrelid == PgClass.oid)
        .where(PgClass.relpersistence == "t", PgClass.relname.in_any(temp_names))
        .allow_seq_scan(reason="pg_temp canonicalization check read")
    )
    q_idx: ReadQuery[object] = (
        select(PgIndex)
        .columns(
            tbl_rel.relname.alias("tbl_relname"),
            idx_rel.relname.alias("idx_relname"),
            PgIndex.indisunique,
            PgIndex.indnullsnotdistinct,
            idx_rel.reloptions,
            func("pg_get_indexdef", PgIndex.indexrelid),
        )
        .join(tbl_rel, on=PgIndex.indrelid == tbl_rel.oid)
        .join(idx_rel, on=PgIndex.indexrelid == idx_rel.oid)
        .where(tbl_rel.relpersistence == "t", tbl_rel.relname.in_any(temp_names))
        .allow_seq_scan(reason="pg_temp canonicalization index read")
    )
    q_pol: ReadQuery[object] | None = None
    if include_policies:
        q_pol = (
            select(PgPolicy)
            .columns(
                PgClass.relname,
                PgPolicy.polname,
                func("pg_get_expr", PgPolicy.polqual, PgPolicy.polrelid),
                func("pg_get_expr", PgPolicy.polwithcheck, PgPolicy.polrelid),
            )
            .join(PgClass, on=PgPolicy.polrelid == PgClass.oid)
            .where(PgClass.relpersistence == "t", PgClass.relname.in_any(temp_names))
            .allow_seq_scan(reason="pg_temp canonicalization policy read")
        )
    return CanonSelectBundle(attr=q_attr, ad=q_ad, con=q_con, idx=q_idx, pol=q_pol)


def _as_opt_str_seq(val: object) -> Sequence[str] | None:
    if val is None or isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        return None
    return [str(x) for x in val]


def pack_canon_rows(
    attr_rows: Sequence[Sequence[object]],
    ad_rows: Sequence[Sequence[object]],
    con_rows: Sequence[Sequence[object]],
    idx_rows: Sequence[Sequence[object]],
    pol_rows: Sequence[Sequence[object]],
) -> CanonRows:
    attrs: dict[str, dict[int, tuple[str, str]]] = {}
    for r in attr_rows:
        attrs.setdefault(str(r[0]), {})[as_int(r[1])] = (str(r[2]), str(r[3]))
    attrdefs: dict[str, dict[int, str]] = {}
    for r in ad_rows:
        if r[2] is not None:
            attrdefs.setdefault(str(r[0]), {})[as_int(r[1])] = str(r[2])
    checks: dict[str, dict[str, str]] = {}
    for r in con_rows:
        if r[2] is not None:
            checks.setdefault(str(r[0]), {})[str(r[1])] = str(r[2])
    indexes: dict[str, dict[str, IndexSnapshot]] = {}
    for r in idx_rows:
        parsed_ix = parse_indexdef(
            str(r[5]),
            name=str(r[1]),
            unique=bool(r[2]),
            valid=True,
            nulls_not_distinct=bool(r[3]),
            reloptions=_as_opt_str_seq(r[4]),
        )
        indexes.setdefault(str(r[0]), {})[str(r[1])] = parsed_ix
    policies: dict[str, dict[str, tuple[str | None, str | None]]] = {}
    for r in pol_rows:
        u_sql = normalize_sql_expr(str(r[2])) if r[2] is not None else None
        w_sql = normalize_sql_expr(str(r[3])) if r[3] is not None else None
        policies.setdefault(str(r[0]), {})[str(r[1])] = (u_sql, w_sql)
    return CanonRows(
        attrs=attrs, attrdefs=attrdefs, checks=checks, indexes=indexes, policies=policies
    )


def _canon_table_columns(
    tbl: TableSnapshot, att_map: dict[int, tuple[str, str]], ad_map: dict[int, str]
) -> tuple[ColumnSnapshot, ...]:
    name_to_expr = {
        aname: (gen_ch, normalize_sql_expr(ad_map[attnum]))
        for attnum, (aname, gen_ch) in att_map.items()
        if attnum in ad_map
    }
    out: list[ColumnSnapshot] = []
    for c in tbl.columns:
        entry = name_to_expr.get(c.name)
        if entry is None:
            out.append(c)
        elif entry[0] in ("s", "v"):
            out.append(replace(c, generated_expr=entry[1]))
        else:
            out.append(replace(c, default_sql=entry[1]))
    return tuple(out)


def _canon_table_checks(
    checks: tuple[CheckSnapshot, ...], chk_map: dict[str, str]
) -> tuple[CheckSnapshot, ...]:
    out: list[CheckSnapshot] = []
    for ck in checks:
        raw = chk_map.get(ck.name)
        inner = extract_check_expr(raw) if raw else None
        if inner is not None:
            out.append(replace(ck, expr_sql=normalize_sql_expr(inner)))
        else:
            out.append(ck)
    return tuple(out)


def _canon_table_excludes(
    excludes: tuple[ExcludeSnapshot, ...], chk_map: dict[str, str]
) -> tuple[ExcludeSnapshot, ...]:
    out: list[ExcludeSnapshot] = []
    for j, ex in enumerate(excludes):
        raw = chk_map.get(f"_pgd_exw_{j}") if ex.where_sql is not None else None
        inner = extract_check_expr(raw) if raw else None
        if inner is not None:
            out.append(replace(ex, where_sql=normalize_sql_expr(inner)))
        else:
            out.append(ex)
    return tuple(out)


def _canon_table_indexes(
    tname: str,
    indexes: tuple[IndexSnapshot, ...],
    ix_map: dict[str, IndexSnapshot],
    idx_alias_map: dict[str, str],
) -> tuple[IndexSnapshot, ...]:
    out: list[IndexSnapshot] = []
    for ix in indexes:
        alias = idx_alias_map.get(f"{tname}:{ix.name}")
        c_ix = ix_map.get(alias) if alias else None
        if c_ix is None:
            out.append(ix)
        else:
            out.append(
                replace(
                    ix,
                    where_sql=c_ix.where_sql,
                    exprs=c_ix.exprs if ix.exprs else (),
                    opclasses=c_ix.opclasses if ix.opclasses else (),
                )
            )
    return tuple(out)


def _canon_table_policies(
    policies: tuple[PolicySnapshot, ...], pol_map: dict[str, tuple[str | None, str | None]]
) -> tuple[PolicySnapshot, ...]:
    out: list[PolicySnapshot] = []
    for pol in policies:
        pair = pol_map.get(pol.name)
        if pair is None:
            out.append(pol)
        else:
            out.append(replace(pol, using_sql=pair[0], with_check_sql=pair[1]))
    return tuple(out)


def apply_canon_to_table(
    tbl: TableSnapshot,
    tname: str | None,
    rows: CanonRows,
    idx_alias_map: dict[str, str],
) -> TableSnapshot:
    if tname is None:
        return tbl
    chk_map = rows.checks.get(tname, {})
    return replace(
        tbl,
        columns=_canon_table_columns(tbl, rows.attrs.get(tname, {}), rows.attrdefs.get(tname, {})),
        checks=_canon_table_checks(tbl.checks, chk_map),
        excludes=_canon_table_excludes(tbl.excludes, chk_map),
        indexes=_canon_table_indexes(
            tname, tbl.indexes, rows.indexes.get(tname, {}), idx_alias_map
        ),
        policies=_canon_table_policies(tbl.policies, rows.policies.get(tname, {})),
    )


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


def _table_needs_canon(tbl: TableSnapshot) -> bool:
    if tbl.checks or tbl.policies or any(ex.where_sql is not None for ex in tbl.excludes):
        return True
    if any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns):
        return True
    return any(_index_needs_canon(ix) for ix in tbl.indexes)


def _table_canon_key(tbl: TableSnapshot, *, has_trgm: bool, schema_tables: tuple[str, ...]) -> str:
    base = SchemaSnapshot(schema=tbl.schema or "public", tables={tbl.name: tbl}).canonical_hash()
    needs_trgm = any(
        opc is not None and "trgm" in opc.lower() for ix in tbl.indexes for opc in ix.opclasses
    )
    if needs_trgm:
        base = f"{base}:trgm={int(has_trgm)}"
    if tbl.policies:
        base = f"{base}:st={','.join(schema_tables)}"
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


def _plan_table_index_ddls(
    idx_num: int, tname: str, tbl: TableSnapshot, *, has_trgm: bool
) -> tuple[tuple[tuple[str, str, CompiledDdl], ...], bool]:
    ddls: list[tuple[str, str, CompiledDdl]] = []
    all_ok = True
    for j, ix in enumerate(tbl.indexes):
        if not _index_needs_canon(ix):
            continue
        using = _index_using_str(ix.using)
        if not can_canon_index_opclasses(ix.opclasses, has_pg_trgm=has_trgm, using=using):
            all_ok = False
            continue
        iname = f"_pgd_cix_{idx_num}_{j}"
        ddls.append((ix.name, iname, build_temp_index_ddl(tname, iname, ix)))
    return tuple(ddls), all_ok


def _plan_temp_canon(desired: SchemaSnapshot, *, has_trgm: bool) -> list[_TempTablePlan]:
    name_counts: dict[str, int] = {}
    for tbl in desired.tables.values():
        name_counts[tbl.name] = name_counts.get(tbl.name, 0) + 1
    plans: list[_TempTablePlan] = []
    for i, (tkey, tbl) in enumerate(sorted(desired.tables.items())):
        tname = tbl.name if name_counts[tbl.name] == 1 else f"_pgdm_canon_{i}_{tbl.name}"[:60]
        idx_ddls, idx_ok = _plan_table_index_ddls(i, tname, tbl, has_trgm=has_trgm)
        pol_ddls = tuple((pol, build_temp_policy_ddl(tname, pol)) for pol in tbl.policies)
        plans.append(
            _TempTablePlan(
                table_key=tkey,
                temp_name=tname,
                table_ddl=build_temp_table_ddl(tname, tbl),
                index_ddls=idx_ddls,
                policy_ddls=pol_ddls,
                all_indexes_canon=idx_ok,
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


async def _retry_failed_policies(
    tx: _CanonTx,
    full_desired: SchemaSnapshot,
    failed_policies: list[tuple[str, str, PolicySnapshot]],
    failed_tables: dict[str, str],
) -> None:
    stub_tables = _policy_referenced_tables(full_desired, failed_policies)
    for sch in sorted({t.schema or full_desired.schema for t in stub_tables}):
        await _exec_temp_ddl(
            tx, CompiledDdl.create_schema(sch, if_not_exists=True), fatal_on_42501=False
        )
    for tbl in stub_tables:
        sch = tbl.schema or full_desired.schema
        cols = tuple(
            ColumnIrSpec(name=c.name, pg_type=c.pg_type, nullable=True) for c in tbl.columns
        )
        stub = TableIrSpec(name=tbl.name, schema=sch, columns=cols)
        await _exec_temp_ddl(
            tx, CompiledDdl.create_table(stub, if_not_exists=True), fatal_on_42501=False
        )
    for tkey, tname, pol in failed_policies:
        err = await _exec_temp_ddl(tx, build_temp_policy_ddl(tname, pol))
        if err is not None:
            failed_tables.setdefault(tkey, err)


async def _stage_temp_objects(
    tx: _CanonTx,
    batch_desired: SchemaSnapshot,
    full_desired: SchemaSnapshot,
    has_trgm: bool,
) -> tuple[dict[str, str], dict[str, str], dict[str, str], set[str]]:
    plans = _plan_temp_canon(batch_desired, has_trgm=has_trgm)
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    failed_tables: dict[str, str] = {}
    uncacheable: set[str] = set()
    failed_policies: list[tuple[str, str, PolicySnapshot]] = []
    for plan in plans:
        if not plan.all_indexes_canon:
            uncacheable.add(plan.table_key)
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
    if failed_policies:
        await _retry_failed_policies(tx, full_desired, failed_policies, failed_tables)
    return temp_names, idx_alias_map, failed_tables, uncacheable


async def _fetch_temp_canon_rows(
    tx: _CanonTx, temp_names: list[str], *, include_policies: bool = False
) -> CanonRows:
    bundle = build_temp_canon_selects(temp_names, include_policies=include_policies)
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


def _collect_fast_canon_ddls(
    desired: SchemaSnapshot, *, has_trgm: bool
) -> tuple[list[CompiledDdl], dict[str, str], dict[str, str], set[str], bool]:
    plans = _plan_temp_canon(desired, has_trgm=has_trgm)
    ddls: list[CompiledDdl] = []
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    uncacheable: set[str] = set()
    has_policies = False
    for plan in plans:
        if not plan.all_indexes_canon:
            uncacheable.add(plan.table_key)
        ddls.append(plan.table_ddl)
        temp_names[plan.table_key] = plan.temp_name
        for orig_name, iname, ddl in plan.index_ddls:
            ddls.append(ddl)
            idx_alias_map[f"{plan.temp_name}:{orig_name}"] = iname
        for _, ddl in plan.policy_ddls:
            has_policies = True
            ddls.append(ddl)
    return ddls, temp_names, idx_alias_map, uncacheable, has_policies


async def _try_fast_1rtt_canon(
    pool: _CanonPool, desired: SchemaSnapshot, has_trgm: bool
) -> tuple[dict[str, str], dict[str, str], CanonRows, set[str]] | None:
    """Fast 1-RTT `pg_temp` canonicalization using `ON COMMIT DROP` + fused `COMMIT`."""
    ddls, temp_names, idx_alias_map, uncacheable, has_policies = _collect_fast_canon_ddls(
        desired, has_trgm=has_trgm
    )
    bundle = build_temp_canon_selects(list(temp_names.values()), include_policies=has_policies)
    try:
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            for ddl in ddls:
                cq = CompiledQuery(sql=ddl.sql, params=(), op_tag="ddl", cacheable=False)
                pipe._enqueue(None, cq, with_handle=False)
            h_attr = pipe.add(bundle.attr)
            h_ad = pipe.add(bundle.ad)
            h_con = pipe.add(bundle.con)
            h_idx = pipe.add(bundle.idx)
            h_pol = pipe.add(bundle.pol) if bundle.pol is not None else None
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
        return temp_names, idx_alias_map, rows, uncacheable


def _trigger_rollback() -> None:
    raise _CanonRollbackError


async def _run_fallback_canon(
    pool: _CanonPool,
    batch_desired: SchemaSnapshot,
    full_desired: SchemaSnapshot | None = None,
    *,
    has_trgm: bool,
) -> tuple[dict[str, str], dict[str, str], CanonRows, dict[str, str], set[str]]:
    eff_full = full_desired if full_desired is not None else batch_desired
    temp_names: dict[str, str] = {}
    idx_alias_map: dict[str, str] = {}
    failed_tables: dict[str, str] = {}
    uncacheable: set[str] = set()
    rows = CanonRows(attrs={}, attrdefs={}, checks={}, indexes={}, policies={})
    try:
        async with pool.transaction(options=TxOptions(max_savepoints=1024)) as tx:
            temp_names, idx_alias_map, failed_tables, uncacheable = await _stage_temp_objects(
                tx, batch_desired, eff_full, has_trgm
            )
            if temp_names:
                has_pols = any(t.policies for t in batch_desired.tables.values())
                rows = await _fetch_temp_canon_rows(
                    tx, list(temp_names.values()), include_policies=has_pols
                )
            _trigger_rollback()
    except _CanonRollbackError:
        pass
    return temp_names, idx_alias_map, rows, failed_tables, uncacheable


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


async def _canonicalize_batch(
    pool: _CanonPool,
    batch: dict[str, TableSnapshot],
    full_desired: SchemaSnapshot,
    *,
    has_trgm: bool,
    key_map: dict[str, str],
    resolved: dict[str, TableSnapshot],
    failed_tables: dict[str, str],
) -> None:
    batch_desired = replace(full_desired, tables=batch)
    fast = await _try_fast_1rtt_canon(pool, batch_desired, has_trgm)
    if fast is not None:
        temp_names, idx_alias_map, rows, uncacheable = fast
        batch_failed: dict[str, str] = {}
    else:
        temp_names, idx_alias_map, rows, batch_failed, uncacheable = await _run_fallback_canon(
            pool, batch_desired, full_desired, has_trgm=has_trgm
        )
    failed_tables.update(batch_failed)
    for tkey, tbl in batch.items():
        canon_tbl = apply_canon_to_table(tbl, temp_names.get(tkey), rows, idx_alias_map)
        resolved[tkey] = canon_tbl
        if tkey not in batch_failed and tkey not in uncacheable:
            _store_canon_cache(key_map[tkey], canon_tbl)


async def canonicalize_snapshot_with_pg(
    pool: ReadPool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    existing_tables: frozenset[str] | set[str] | None = None,
) -> SchemaSnapshot:
    """Canonicalize desired snapshot expressions using live PostgreSQL catalog formatting."""
    if not desired.tables or not isinstance(pool, _CanonPool):
        return desired
    ext_set = set(desired.extensions)
    if installed_extensions is not None:
        ext_set.update(installed_extensions)
    has_trgm = "pg_trgm" in ext_set
    schema_tables = tuple(sorted(desired.tables))

    resolved: dict[str, TableSnapshot] = {}
    uncached: dict[str, TableSnapshot] = {}
    key_map: dict[str, str] = {}
    for tkey, tbl in desired.tables.items():
        if not _table_needs_canon(tbl):
            resolved[tkey] = tbl
            continue
        ck = _table_canon_key(tbl, has_trgm=has_trgm, schema_tables=schema_tables)
        hit = _TABLE_CANON_CACHE.pop(ck, None)
        if hit is not None:
            _TABLE_CANON_CACHE[ck] = hit
            resolved[tkey] = hit
            continue
        uncached[tkey] = tbl
        key_map[tkey] = ck

    if not uncached:
        return replace(desired, tables=resolved)

    failed_tables: dict[str, str] = {}
    items = list(uncached.items())
    for start in range(0, len(items), _CANON_BATCH_SIZE):
        batch = dict(items[start : start + _CANON_BATCH_SIZE])
        await _canonicalize_batch(
            pool,
            batch,
            desired,
            has_trgm=has_trgm,
            key_map=key_map,
            resolved=resolved,
            failed_tables=failed_tables,
        )
    _check_existing_canon_failures(desired, failed_tables, existing_tables)
    return replace(desired, tables=resolved)
