"""Temp-table DDL builders, row packers, and snapshot appliers for PG canonicalization."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm.enums import OnCommit
from pgdorm.migrate._catalog._from_pg_parse import as_int, parse_indexdef
from pgdorm.migrate._catalog._norm_sql import normalize_sql_expr
from pgdorm.migrate._catalog._pg_catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgPolicy,
)
from pgdorm.migrate._catalog._snap_index import IndexSnapshot, PolicySnapshot
from pgdorm.migrate._catalog._snap_parts import CheckSnapshot, ColumnSnapshot
from pgdorm.migrate._catalog._snap_schema import TableSnapshot
from pgdorm.model import func
from pgdorm.query import ReadQuery, select
from pgdorm.query._internal import CompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class TempColSpec:
    name: str
    pg_type: str
    nullable: bool = True
    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    default_sql: str | None = None
    generated: object = None
    collation: str | None = None
    not_null_name: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class TempGenSpec:
    expr_sql: str
    mode: str


@dataclass(frozen=True, kw_only=True, slots=True)
class TempTableSpec:
    name: str
    schema: str | None
    columns: tuple[TempColSpec, ...]
    checks: tuple[CheckSnapshot, ...]
    temp: object = OnCommit.DROP
    unlogged: bool = False
    pk_order: tuple[str, ...] = ()
    unique_constraints: tuple[object, ...] = ()
    foreign_keys: tuple[object, ...] = ()
    temporal_constraints: tuple[object, ...] = ()
    excludes: tuple[object, ...] = ()
    partition_by: object = None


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


def can_canon_index_opclasses(
    opclasses: Sequence[str | None], *, has_pg_trgm: bool, using: str
) -> bool:
    """Return True when PG can parse the index opclasses inside a `pg_temp` canonicalization tx."""
    if using in ("hnsw", "ivfflat"):
        return False
    for opc in opclasses:
        if opc is None:
            continue
        low = opc.lower()
        if "trgm" in low and not has_pg_trgm:
            return False
        if "vector" in low or "halfvec" in low:
            return False
    return True


def build_temp_table_ddl(tname: str, tbl: TableSnapshot) -> CompiledDdl:
    cols = tuple(
        TempColSpec(
            name=c.name,
            pg_type=c.pg_type,
            nullable=True,
            default_sql=None if c.generated_expr is not None else c.default_sql,
            generated=(
                TempGenSpec(
                    expr_sql=c.generated_expr,
                    mode="stored" if c.generated_stored else "virtual",
                )
                if c.generated_expr is not None
                else None
            ),
        )
        for c in tbl.columns
    )
    spec = TempTableSpec(name=tname, schema="pg_temp", columns=cols, checks=tbl.checks)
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
        if raw and raw.upper().startswith("CHECK ("):
            out.append(replace(ck, expr_sql=normalize_sql_expr(raw[7:-1])))
        else:
            out.append(ck)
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
    return replace(
        tbl,
        columns=_canon_table_columns(tbl, rows.attrs.get(tname, {}), rows.attrdefs.get(tname, {})),
        checks=_canon_table_checks(tbl.checks, rows.checks.get(tname, {})),
        indexes=_canon_table_indexes(
            tname, tbl.indexes, rows.indexes.get(tname, {}), idx_alias_map
        ),
        policies=_canon_table_policies(tbl.policies, rows.policies.get(tname, {})),
    )
