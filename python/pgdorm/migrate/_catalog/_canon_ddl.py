"""DDL builders and `pg_catalog` row packers for `pg_temp` canonicalization."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.enums import GeneratedMode, OnCommit
from pgdorm.migrate._catalog._canon_helpers import restore_policy_sql
from pgdorm.migrate._catalog._from_pg_parse import as_int, parse_indexdef
from pgdorm.migrate._catalog._norm_types import extract_check_expr, normalize_sql_expr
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
from pgdorm.migrate._catalog._snap_schema import TableSnapshot
from pgdorm.model import ColumnIrSpec, ResolvedCheck, TableIrSpec, func
from pgdorm.query import ReadQuery, select
from pgdorm.query._internal import CompiledDdl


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


def _pack_policy_rows(
    pol_rows: Sequence[Sequence[object]],
    reverse_schema_map: Mapping[str, str],
    reverse_temp_map: Mapping[str, tuple[str, str]],
) -> dict[str, dict[str, tuple[str | None, str | None]]]:
    policies: dict[str, dict[str, tuple[str | None, str | None]]] = {}
    has_rev = bool(reverse_schema_map or reverse_temp_map)
    for r in pol_rows:
        u_raw = str(r[2]) if r[2] is not None else None
        w_raw = str(r[3]) if r[3] is not None else None
        if has_rev:
            u_raw = restore_policy_sql(
                u_raw, reverse_schema_map=reverse_schema_map, reverse_temp_map=reverse_temp_map
            )
            w_raw = restore_policy_sql(
                w_raw, reverse_schema_map=reverse_schema_map, reverse_temp_map=reverse_temp_map
            )
        u_sql = normalize_sql_expr(u_raw) if u_raw is not None else None
        w_sql = normalize_sql_expr(w_raw) if w_raw is not None else None
        policies.setdefault(str(r[0]), {})[str(r[1])] = (u_sql, w_sql)
    return policies


def pack_canon_rows(
    attr_rows: Sequence[Sequence[object]],
    ad_rows: Sequence[Sequence[object]],
    con_rows: Sequence[Sequence[object]],
    idx_rows: Sequence[Sequence[object]],
    pol_rows: Sequence[Sequence[object]],
    *,
    reverse_schema_map: Mapping[str, str] | None = None,
    reverse_temp_map: Mapping[str, tuple[str, str]] | None = None,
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
    policies = _pack_policy_rows(pol_rows, reverse_schema_map or {}, reverse_temp_map or {})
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
