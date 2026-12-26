"""DDL specs, cache keys, and scratch-object builders for PostgreSQL canonicalization."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.migrate._catalog._models import DdlCheckSpec, DdlColSpec
from pgdorm.migrate._catalog._models_objects import (
    ExcludeSnapshot,
    IndexSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._catalog._pooler import as_int, as_int_list, parse_indexdef_keys
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.migrate._catalog._sql_norm import normalize_sql_expr
from pgdorm.model import DdlFkSpec
from pgdorm.query import ResultRow
from pgdorm.runtime import Pipeline

type _ColDdlKey = tuple[str, str, bool, bool, bool, str | None, str | None, bool]
type _ChkDdlKey = tuple[str, str]
type _IdxDdlKey = tuple[
    str,
    tuple[str, ...],
    str | None,
    tuple[str | None, ...],
    str,
    tuple[str | None, ...],
    tuple[str, ...],
]
type _ExDdlKey = tuple[str, str | None]
type _PolDdlKey = tuple[str, bool, str, str | None, str | None]
type _TableDdlKey = tuple[
    tuple[_ColDdlKey, ...],
    tuple[_ChkDdlKey, ...],
    tuple[_IdxDdlKey, ...],
    tuple[_ExDdlKey, ...],
    tuple[_PolDdlKey, ...],
]
type _CanonCacheKey = tuple[int, str, str, bool, _TableDdlKey]
type _CixTarget = tuple[str, str, bool, bool, bool]
_BUILTIN_INDEX_METHODS = frozenset(m.value for m in IndexMethod)


@dataclass(frozen=True, kw_only=True, slots=True)
class _StubTableDdlSpec:
    schema: str
    name: str
    columns: Sequence[DdlColSpec]
    primary_key_name: str | None = None
    pk_columns: list[str] = field(default_factory=list)
    uniques: tuple[UniqueSnapshot, ...] = ()
    temporals: tuple[TemporalSnapshot, ...] = ()
    excludes: tuple[ExcludeSnapshot, ...] = ()
    fks: tuple[DdlFkSpec, ...] = ()
    checks: tuple[DdlCheckSpec, ...] = ()
    partition_by: None = None
    unlogged: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndexDdlSpec:
    schema: str
    table: str
    name: str
    columns: list[str]
    unique: bool = False
    nulls_not_distinct: bool = False
    concurrently: bool = False
    only: bool = False
    where_sql: str | None = None
    column_orders: Sequence[IndexOrder] | None = None
    using: IndexMethod | str | None = None
    opclasses: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    exprs: list[str | None] = field(default_factory=list)
    storage_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _CanonTableResult:
    defaults: frozendict[str, str]
    checks: frozendict[str, str]
    index_wheres: frozendict[str, str] = frozendict()
    index_exprs: frozendict[str, tuple[str | None, ...]] = frozendict()
    index_opclasses: frozendict[str, tuple[str | None, ...]] = frozendict()
    exclude_wheres: frozendict[str, str] = frozendict()
    policies: frozendict[str, tuple[str | None, str | None]] = frozendict()


@dataclass(frozen=True, kw_only=True, slots=True)
class KnownExistingCatalog:
    """Pre-fetched schemas, tables, and column names avoiding a probe RTT in policy canon."""

    schemas: frozenset[str]
    rels: frozenset[tuple[str, str]]
    cols_by_rel: Mapping[tuple[str, str], frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ExprCanonMaps:
    defaults: dict[str, dict[str, str]]
    checks: dict[str, dict[str, str]]
    wheres: dict[str, dict[str, str]]
    exprs: dict[str, dict[str, tuple[str | None, ...]]]
    opclasses: dict[str, dict[str, tuple[str | None, ...]]]
    exclude_wheres: dict[str, dict[str, str]]


_MAX_CANON_CACHE = 4096
_CANON_CACHE: dict[_CanonCacheKey, _CanonTableResult] = {}


def clear_canon_cache() -> None:
    _CANON_CACHE.clear()


def _table_ddl_key(tbl: TableSnapshot) -> _TableDdlKey:
    return (
        tuple(
            (
                c.name,
                c.pg_type,
                c.nullable,
                c.primary_key,
                c.identity,
                c.default_sql,
                c.generated_expr,
                c.generated_stored,
            )
            for c in tbl.columns
        ),
        tuple((chk.name, chk.expr_sql) for chk in tbl.checks),
        tuple(
            (idx.name, idx.columns, idx.where_sql, idx.exprs, idx.using, idx.opclasses, idx.include)
            for idx in tbl.indexes
        ),
        tuple((ex.name, ex.where_sql) for ex in tbl.excludes),
        tuple((p.name, p.permissive, p.cmd, p.using_sql, p.with_check_sql) for p in tbl.policies),
    )


def can_canon_index_opclasses(
    opclasses: tuple[str | None, ...], *, has_pg_trgm: bool, using: str = "btree"
) -> bool:
    if not any(opclasses) or using.lower() not in _BUILTIN_INDEX_METHODS:
        return False
    if any(
        oc is not None and oc.rsplit(".", 1)[-1].lower() in ("gin_trgm_ops", "gist_trgm_ops")
        for oc in opclasses
    ):
        return has_pg_trgm
    return True


def _build_scratch_index_ddl(
    tbl_idx: int,
    idx_pos: int,
    tbl: TableSnapshot,
    idx: IndexSnapshot,
    *,
    has_pg_trgm: bool,
) -> tuple[str, RustCompiledDdl, bool, bool] | None:
    canon_exprs = any(idx.exprs)
    canon_opclass = can_canon_index_opclasses(
        idx.opclasses, has_pg_trgm=has_pg_trgm, using=idx.using
    )
    if idx.where_sql is None and not canon_exprs and not canon_opclass:
        return None
    cix_name = f"_pgdorm_cix_{tbl_idx}_{idx_pos}"
    cols = list(idx.columns) if canon_exprs or not any(idx.exprs) else [tbl.columns[0].name]
    ddl = RustCompiledDdl.create_index(
        CreateIndexDdlSpec(
            schema="pg_temp",
            table=f"_pgdorm_canon_{tbl_idx}",
            name=cix_name,
            columns=cols,
            where_sql=idx.where_sql,
            using=IndexMethod(idx.using.lower()) if canon_opclass else None,
            opclasses=idx.opclasses if canon_opclass else (),
            exprs=list(idx.exprs) if canon_exprs else [],
        )
    )
    return cix_name, ddl, canon_exprs, canon_opclass


def _scratch_index_ddls(
    uncached: Sequence[tuple[str, TableSnapshot, _CanonCacheKey]],
    *,
    has_pg_trgm: bool = True,
) -> tuple[list[RustCompiledDdl], dict[str, _CixTarget]]:
    ddls: list[RustCompiledDdl] = []
    cix_to_target: dict[str, _CixTarget] = {}
    for tbl_idx, (tname, tbl, _) in enumerate(uncached):
        for idx_pos, idx in enumerate(tbl.indexes):
            built = _build_scratch_index_ddl(tbl_idx, idx_pos, tbl, idx, has_pg_trgm=has_pg_trgm)
            if built is None:
                continue
            cix_name, ddl, canon_exprs, canon_opclass = built
            cix_to_target[cix_name] = (tname, idx.name, canon_exprs, canon_opclass, False)
            ddls.append(ddl)
        for ex_pos, ex in enumerate(tbl.excludes):
            if ex.where_sql is None or not tbl.columns:
                continue
            cex_name = f"_pgdorm_cex_{tbl_idx}_{ex_pos}"
            ddl = RustCompiledDdl.create_index(
                CreateIndexDdlSpec(
                    schema="pg_temp",
                    table=f"_pgdorm_canon_{tbl_idx}",
                    name=cex_name,
                    columns=[tbl.columns[0].name],
                    where_sql=ex.where_sql,
                )
            )
            cix_to_target[cex_name] = (tname, ex.name, False, False, True)
            ddls.append(ddl)
    return ddls, cix_to_target


def _parse_one_canon_index_row(
    row: ResultRow,
    cix_to_target: Mapping[str, _CixTarget],
    col_map_by_rel: Mapping[str, dict[int, str]],
    maps: _ExprCanonMaps,
) -> None:
    rel, cix_name, raw_indkey, raw_nkey, raw_pred, raw_indexdef = row
    tname, orig_name, canon_exprs, canon_opclass, is_exclude = cix_to_target[str(cix_name)]
    if raw_pred is not None and (norm_where := normalize_sql_expr(str(raw_pred))) is not None:
        target_wheres = maps.exclude_wheres if is_exclude else maps.wheres
        target_wheres[tname][orig_name] = norm_where
    if not canon_exprs and not canon_opclass:
        return
    key_attnums = as_int_list(raw_indkey)[: as_int(raw_nkey)]
    _, raw_exprs, canon_ocs = parse_indexdef_keys(
        str(raw_indexdef), key_attnums, col_map_by_rel.get(str(rel), {})
    )
    if canon_exprs and raw_exprs:  # pragma: no branch
        maps.exprs[tname][orig_name] = tuple(
            normalize_sql_expr(e) if e is not None else None for e in raw_exprs
        )
    if canon_opclass:
        maps.opclasses[tname][orig_name] = canon_ocs


def _parse_canon_index_rows(
    rows: Sequence[ResultRow],
    cix_to_target: Mapping[str, _CixTarget],
    col_map_by_rel: Mapping[str, dict[int, str]],
    maps: _ExprCanonMaps,
) -> None:
    for row in rows:
        _parse_one_canon_index_row(row, cix_to_target, col_map_by_rel, maps)


def _apply_canon_results(
    desired: SchemaSnapshot, results: Mapping[str, _CanonTableResult]
) -> SchemaSnapshot:
    new_tables: dict[str, TableSnapshot] = {}
    for tname, tbl in desired.tables.items():
        if (res := results.get(tname)) is None:
            new_tables[tname] = tbl
            continue
        new_tables[tname] = replace(
            tbl,
            columns=tuple(
                replace(
                    c,
                    default_sql=res.defaults.get(c.name, c.default_sql)
                    if (c.default_sql is not None and not c.identity and c.generated_expr is None)
                    else c.default_sql,
                    generated_expr=res.defaults.get(c.name, c.generated_expr)
                    if c.generated_expr is not None
                    else None,
                )
                for c in tbl.columns
            ),
            checks=tuple(
                replace(chk, expr_sql=res.checks.get(chk.name, chk.expr_sql)) for chk in tbl.checks
            ),
            indexes=tuple(
                replace(
                    idx,
                    where_sql=res.index_wheres.get(idx.name, idx.where_sql),
                    exprs=res.index_exprs.get(idx.name, idx.exprs),
                    opclasses=res.index_opclasses.get(idx.name, idx.opclasses),
                )
                for idx in tbl.indexes
            ),
            excludes=tuple(
                replace(ex, where_sql=res.exclude_wheres.get(ex.name, ex.where_sql))
                for ex in tbl.excludes
            ),
            policies=tuple(
                replace(
                    pol,
                    using_sql=res.policies[pol.name][0]
                    if pol.name in res.policies
                    else pol.using_sql,
                    with_check_sql=res.policies[pol.name][1]
                    if pol.name in res.policies
                    else pol.with_check_sql,
                )
                for pol in tbl.policies
            ),
        )
    return replace(desired, tables=new_tables)


def _stub_cols(tbl: TableSnapshot) -> list[DdlColSpec]:
    return [DdlColSpec(name=c.name, pg_type=c.pg_type, nullable=c.nullable) for c in tbl.columns]


def _enqueue_missing_cols(
    pipe: Pipeline,
    eff_sch: str,
    tbl: TableSnapshot,
    live_cols: frozenset[str],
) -> None:
    for col in tbl.columns:
        if col.name not in live_cols:
            pipe._add_compiled(
                ddl_as_query(
                    RustCompiledDdl.add_column(
                        eff_sch,
                        tbl.name,
                        DdlColSpec(name=col.name, pg_type=col.pg_type, nullable=True),
                    )
                )
            )


def _enqueue_policy_stubs(
    pipe: Pipeline,
    desired: SchemaSnapshot,
    all_schemas: Sequence[str],
    existing: KnownExistingCatalog,
) -> None:
    for sch in all_schemas:
        if sch not in existing.schemas:
            pipe._add_compiled(ddl_as_query(RustCompiledDdl.create_schema(sch, if_not_exists=True)))
    for tbl in desired.tables.values():
        eff_sch = tbl.schema or desired.schema
        key = (eff_sch, tbl.name)
        if key not in existing.rels:
            stub = _StubTableDdlSpec(schema=eff_sch, name=tbl.name, columns=_stub_cols(tbl))
            pipe._add_compiled(ddl_as_query(RustCompiledDdl.create_table(stub)))
        elif (
            live_cols := existing.cols_by_rel.get(key)
        ) is not None:  # pragma: no branch - cols_by_rel covers every existing rel
            _enqueue_missing_cols(pipe, eff_sch, tbl, live_cols)


def _needs_expr_canon(tbl: TableSnapshot) -> bool:
    return bool(
        tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
        or any(
            idx.where_sql is not None or any(idx.exprs) or any(idx.opclasses) for idx in tbl.indexes
        )
        or any(ex.where_sql is not None for ex in tbl.excludes)
    )
