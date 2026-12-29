"""Parsing helpers converting live `pg_catalog` rows into normalized `TableSnapshot`s."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog._errors import MigrationError
from pgdorm.migrate._catalog._norm_types import (
    extract_check_expr,
    find_matching_paren,
    normalize_collation,
    normalize_on_delete,
    normalize_pg_type,
    normalize_sql_expr,
    parse_exclude_condef,
    parse_reloptions,
    split_top_level_commas,
    unquote_ident,
)
from pgdorm.migrate._catalog._pooler import _TRAILING_ORDER_RE, _extract_expr_and_opclass
from pgdorm.migrate._catalog._snap_index import IndexSnapshot, PartitionSnapshot, PolicySnapshot
from pgdorm.migrate._catalog._snap_parts import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._catalog._snap_schema import TableSnapshot
from pgdorm.migrate.enums import IndexOrder, PartitionStrategy, PolicyCmd
from pgdorm.query._internal import (
    APPEND_ONLY_FUNCTION_BODY,
    APPEND_ONLY_FUNCTION_NAME,
    append_only_row_trigger_name,
    append_only_truncate_trigger_name,
)

# PostgreSQL pg_trigger.tgtype bitmasks:
# ROW (1) | BEFORE (2) | DELETE (8) | UPDATE (16) = 27
# BEFORE (2) | TRUNCATE (32) = 34
_TG_TYPE_BEFORE_ROW_UPD_DEL = 1 | 2 | 8 | 16
_TG_TYPE_BEFORE_STMT_TRUNC = 2 | 32
_CANON_APPEND_ONLY_BODY = APPEND_ONLY_FUNCTION_BODY.strip()

_INDEXDEF_HEAD_RE = re.compile(
    r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:\"[^\"]+(?:\"\"[^\"]*)*\"|\S+)\s+"
    r"ON\s+(?:ONLY\s+)?(?:(?:\"[^\"]+(?:\"\"[^\"]*)*\"|[^.\s]+)\.)?"
    r"(?:\"[^\"]+(?:\"\"[^\"]*)*\"|\S+)\s+"
    r"USING\s+(?:\"((?:[^\"]|\"\")+)\"|([A-Za-z_][A-Za-z0-9_]*))\s*(?=\()",
    re.IGNORECASE,
)
_INDEX_INCLUDE_RE = re.compile(r"^INCLUDE\s*(?=\()", re.IGNORECASE)
_INDEX_NND_RE = re.compile(r"^NULLS\s+NOT\s+DISTINCT\b", re.IGNORECASE)
_INDEX_WITH_RE = re.compile(r"^WITH\s*(?=\()", re.IGNORECASE)
_INDEX_TABLESPACE_RE = re.compile(r'^TABLESPACE\s+(?:"(?:[^"]|"")+"|\S+)', re.IGNORECASE)
_INDEX_WHERE_RE = re.compile(r"^WHERE\s+(.+)$", re.IGNORECASE | re.DOTALL)
_FK_REF_RE = re.compile(
    r"REFERENCES\s+(?:(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))\.)?"
    r"(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))\s*\(([^)]+)\)",
    re.IGNORECASE,
)
_FK_ON_DELETE_RE = re.compile(
    r"ON\s+DELETE\s+(CASCADE|RESTRICT|NO\s+ACTION|"
    r"SET\s+NULL(?:\s*\([^)]+\))?|SET\s+DEFAULT(?:\s*\([^)]+\))?)",
    re.IGNORECASE,
)
_PART_STRAT_MAP: dict[str, PartitionStrategy] = {
    "r": PartitionStrategy.RANGE,
    "l": PartitionStrategy.LIST,
    "h": PartitionStrategy.HASH,
}
_POL_CMD_MAP: dict[str, PolicyCmd] = {
    "ALL": PolicyCmd.ALL,
    "SELECT": PolicyCmd.SELECT,
    "INSERT": PolicyCmd.INSERT,
    "UPDATE": PolicyCmd.UPDATE,
    "DELETE": PolicyCmd.DELETE,
}


def as_int(val: object) -> int:
    """Coerce a `pg_catalog` row scalar to `int`."""
    if isinstance(val, int):
        return val
    return int(str(val))


def _as_opt_str_seq(val: object) -> Sequence[str] | None:
    if val is None or isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        return None
    return [str(x) for x in val]


def _as_int_seq(val: object) -> list[int]:
    if val is None or isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        return []
    return [as_int(x) for x in val]


class _ConstraintAccum:
    __slots__ = ("chks", "exs", "fks", "nn", "pk_cols", "pk_name", "temps", "uqs")

    def __init__(self) -> None:
        self.pk_cols: tuple[str, ...] = ()
        self.pk_name: str | None = None
        self.fks: list[FkSnapshot] = []
        self.uqs: list[UniqueSnapshot] = []
        self.chks: list[CheckSnapshot] = []
        self.temps: list[TemporalSnapshot] = []
        self.exs: list[ExcludeSnapshot] = []
        self.nn: dict[str, tuple[str, bool]] = {}


@dataclass(frozen=True, kw_only=True, slots=True)
class LiveTableInputs:
    """Bundled `pg_catalog` rows and lookup maps for assembling one `TableSnapshot`."""

    rel: Sequence[object]
    rel_attrs: Sequence[Sequence[object]]
    rel_cons: Sequence[Sequence[object]]
    rel_idxs: Sequence[Sequence[object]]
    part_row: Sequence[object] | None
    ad_map: dict[tuple[int, int], str]
    rel_pols: Sequence[Sequence[object]] = ()
    desc_map: dict[tuple[int, int], str] | None = None
    rel_trgs: Sequence[Sequence[object]] = ()


def _index_order_from_key(raw_key: str) -> IndexOrder:
    m = _TRAILING_ORDER_RE.search(raw_key.strip())
    if m is None:
        return IndexOrder.ASC
    tail = " ".join(m.group(0).upper().split())
    if tail == "DESC NULLS LAST":
        return IndexOrder.DESC_NULLS_LAST
    if tail.startswith("DESC"):
        return IndexOrder.DESC
    if "NULLS FIRST" in tail:
        return IndexOrder.ASC_NULLS_FIRST
    return IndexOrder.ASC


def _consume_index_paren_group(
    src: str, open_idx: int, *, name: str, indexdef: str
) -> tuple[str, int]:
    close_idx = find_matching_paren(src, open_idx)
    if close_idx == -1:
        raise MigrationError(f"Unable to parse index definition for '{name}': {indexdef!r}")
    return src[open_idx + 1 : close_idx], close_idx + 1


def _parse_indexdef_tail(
    rest: str, *, name: str, indexdef: str
) -> tuple[tuple[str, ...], str | None]:
    s = rest.strip()
    inc: tuple[str, ...] = ()
    where_sql: str | None = None
    if (m_inc := _INDEX_INCLUDE_RE.match(s)) is not None:
        inc_body, end_i = _consume_index_paren_group(s, m_inc.end(), name=name, indexdef=indexdef)
        inc = tuple(unquote_ident(c) for c in split_top_level_commas(inc_body))
        s = s[end_i:].strip()
    if (m_nnd := _INDEX_NND_RE.match(s)) is not None:
        s = s[m_nnd.end() :].strip()
    if (m_with := _INDEX_WITH_RE.match(s)) is not None:
        _, end_i = _consume_index_paren_group(s, m_with.end(), name=name, indexdef=indexdef)
        s = s[end_i:].strip()
    if (m_ts := _INDEX_TABLESPACE_RE.match(s)) is not None:
        s = s[m_ts.end() :].strip()
    if (m_where := _INDEX_WHERE_RE.match(s)) is not None:
        where_sql = normalize_sql_expr(m_where.group(1))
        s = ""
    if s:
        raise MigrationError(f"Unable to parse index definition for '{name}': {indexdef!r}")
    return inc, where_sql


def parse_indexdef(
    indexdef: str,
    *,
    name: str,
    unique: bool,
    valid: bool,
    nulls_not_distinct: bool,
    reloptions: Sequence[str] | None,
) -> IndexSnapshot:
    """Parse `pg_get_indexdef` output into a normalized `IndexSnapshot`."""
    src = indexdef.strip()
    m = _INDEXDEF_HEAD_RE.match(src)
    if m is None:
        raise MigrationError(f"Unable to parse index definition for '{name}': {indexdef!r}")
    using = (m.group(1) or m.group(2) or "btree").replace('""', '"').lower()
    keys_body, rest_pos = _consume_index_paren_group(src, m.end(), name=name, indexdef=indexdef)
    raw_keys = split_top_level_commas(keys_body)
    if not raw_keys:
        raise MigrationError(f"Unable to parse index definition for '{name}': {indexdef!r}")
    inc, where_sql = _parse_indexdef_tail(src[rest_pos:], name=name, indexdef=indexdef)
    cols: list[str] = []
    orders: list[IndexOrder] = []
    opclasses: list[str | None] = []
    exprs: list[str | None] = []
    for i, raw_k in enumerate(raw_keys):
        expr_txt, is_expr, opclass = _extract_expr_and_opclass(raw_k)
        cols.append(f"expr_{i}" if is_expr else unquote_ident(expr_txt))
        exprs.append(normalize_sql_expr(expr_txt) if is_expr else None)
        orders.append(_index_order_from_key(raw_k))
        opclasses.append(opclass)
    return IndexSnapshot(
        name=name,
        columns=tuple(cols),
        unique=unique,
        using=using,
        where_sql=where_sql,
        valid=valid,
        nulls_not_distinct=nulls_not_distinct,
        column_orders=tuple(orders) if any(o is not IndexOrder.ASC for o in orders) else (),
        opclasses=tuple(opclasses) if any(o is not None for o in opclasses) else (),
        exprs=tuple(exprs) if any(e is not None for e in exprs) else (),
        include=inc,
        storage_params=parse_reloptions(reloptions),
    )


def _parse_fk_condef(
    cname: str, ckeys: tuple[str, ...], row: Sequence[object], cdef: str
) -> FkSnapshot:
    m_ref = _FK_REF_RE.search(cdef)
    if m_ref is None:
        raise MigrationError(f"Unable to parse foreign key definition for '{cname}': {cdef!r}")
    cat_sch = str(row[12]) if len(row) > 12 and row[12] is not None else None
    cat_tbl = str(row[13]) if len(row) > 13 and row[13] is not None else None
    r_sch = cat_sch or m_ref.group(1) or m_ref.group(2)
    r_tbl = cat_tbl or m_ref.group(3) or m_ref.group(4) or ""
    r_cols = tuple(
        c.strip().removeprefix("PERIOD ").strip().strip('"') for c in m_ref.group(5).split(",")
    )
    m_od = _FK_ON_DELETE_RE.search(cdef)
    return FkSnapshot(
        name=cname,
        columns=ckeys,
        ref_schema=r_sch,
        ref_table=r_tbl,
        ref_columns=r_cols,
        on_delete=normalize_on_delete(m_od.group(1)) if m_od else None,
        validated=bool(row[6]),
        enforced=bool(row[7]),
        deferrable=bool(row[8]),
        initially_deferred=bool(row[9]),
        period=bool(row[10]) or "PERIOD " in cdef.upper(),
    )


def _record_pk_or_unique(
    acc: _ConstraintAccum, cname: str, ctype: str, ckeys: tuple[str, ...], cdef: str
) -> None:
    if "WITHOUT OVERLAPS" in cdef.upper() and ckeys:
        acc.temps.append(
            TemporalSnapshot(
                name=cname,
                columns=ckeys[:-1],
                range_column=ckeys[-1],
                is_primary_key=ctype == "p",
            )
        )
    elif ctype == "p":
        acc.pk_cols = ckeys
        acc.pk_name = cname
    else:
        acc.uqs.append(
            UniqueSnapshot(
                name=cname,
                columns=ckeys,
                nulls_not_distinct="NULLS NOT DISTINCT" in cdef.upper(),
            )
        )


def _record_single_constraint(
    acc: _ConstraintAccum, row: Sequence[object], attnum_to_name: dict[int, str]
) -> None:
    cname, ctype, cdef = str(row[1]), str(row[2]), str(row[11] or "")
    ckeys = tuple(attnum_to_name[k] for k in _as_int_seq(row[3]) if k in attnum_to_name)
    if ctype in ("p", "u"):
        _record_pk_or_unique(acc, cname, ctype, ckeys, cdef)
    elif ctype == "c":
        inner = extract_check_expr(cdef)
        acc.chks.append(
            CheckSnapshot(
                name=cname,
                expr_sql=normalize_sql_expr(inner if inner is not None else cdef),
                validated=bool(row[6]),
                enforced=bool(row[7]),
            )
        )
    elif ctype == "n" and len(ckeys) == 1:
        acc.nn[ckeys[0]] = (cname, bool(row[6]))
    elif ctype == "x":
        using, elems, where_sql = parse_exclude_condef(cdef)
        acc.exs.append(
            ExcludeSnapshot(name=cname, using=using, elements=elems, where_sql=where_sql)
        )
    elif ctype == "f":
        acc.fks.append(_parse_fk_condef(cname, ckeys, row, cdef))


def _parse_rel_constraints(
    rows: Sequence[Sequence[object]], attnum_to_name: dict[int, str]
) -> _ConstraintAccum:
    acc = _ConstraintAccum()
    for row in rows:
        _record_single_constraint(acc, row, attnum_to_name)
    return acc


def _qualify_live_type(raw_type: str, type_schema: str | None) -> str:
    norm = normalize_pg_type(raw_type)
    if not type_schema or type_schema == "pg_catalog":
        return norm
    # Preserve array suffix if present while qualifying non-pg_catalog user types (enums/domains).
    base = norm.removesuffix("[]")
    suffix = "[]" if norm.endswith("[]") else ""
    if "." in base:
        return norm
    return f"{type_schema}.{base}{suffix}"


def _extract_attr_collation(attr: Sequence[object]) -> str | None:
    if not attr[7]:
        return None
    cname = str(attr[7])
    csch = str(attr[8]) if len(attr) > 8 and attr[8] is not None else None
    raw_coll = f"{csch}.{cname}" if (csch and csch != "pg_catalog") else cname
    return normalize_collation(raw_coll)


def _build_column_snapshot(
    oid_i: int,
    attr: Sequence[object],
    pk_set: set[str],
    nn_map: dict[str, tuple[str, bool]],
    ad_map: dict[tuple[int, int], str],
    desc_map: dict[tuple[int, int], str] | None = None,
) -> ColumnSnapshot:
    attnum, aname, gen_ch = as_int(attr[1]), str(attr[2]), str(attr[6])
    raw_expr = ad_map.get((oid_i, attnum))
    nn_info = nn_map.get(aname)
    is_gen = gen_ch in ("s", "v")
    type_schema = str(attr[9]) if len(attr) > 9 and attr[9] is not None else None
    return ColumnSnapshot(
        name=aname,
        pg_type=_qualify_live_type(str(attr[3]), type_schema),
        nullable=not bool(attr[4]),
        primary_key=aname in pk_set,
        identity=str(attr[5]) in ("a", "d"),
        default_sql=normalize_sql_expr(raw_expr) if (not is_gen and raw_expr) else None,
        generated_expr=normalize_sql_expr(raw_expr) if (is_gen and raw_expr) else None,
        generated_stored=gen_ch == "s",
        not_null_constraint=nn_info[0] if nn_info else None,
        not_null_validated=nn_info[1] if nn_info else True,
        collation=_extract_attr_collation(attr),
        comment=(desc_map or {}).get((oid_i, attnum)),
    )


def _parse_policies(rows: Sequence[Sequence[object]]) -> tuple[PolicySnapshot, ...]:
    out: list[PolicySnapshot] = []
    for row in rows:
        raw_roles = _as_opt_str_seq(row[4]) or ()
        rnames = tuple("PUBLIC" if r.lower() == "public" else r for r in raw_roles)
        if not rnames:
            rnames = ("PUBLIC",)
        out.append(
            PolicySnapshot(
                name=str(row[2]),
                permissive=str(row[3]).upper() == "PERMISSIVE",
                cmd=_POL_CMD_MAP.get(str(row[5]).upper(), PolicyCmd.ALL),
                roles=rnames,
                using_sql=normalize_sql_expr(str(row[6])) if row[6] is not None else None,
                with_check_sql=normalize_sql_expr(str(row[7])) if row[7] is not None else None,
            )
        )
    return tuple(sorted(out, key=lambda p: p.name))


def _parse_partition(
    part_row: Sequence[object] | None, attnum_to_name: dict[int, str]
) -> PartitionSnapshot | None:
    if part_row is None:
        return None
    strat = _PART_STRAT_MAP.get(str(part_row[1]), PartitionStrategy.RANGE)
    if len(part_row) >= 4 and part_row[3]:
        partdef = str(part_row[3]).strip()
        lpar = partdef.find("(")
        rpar = partdef.rfind(")")
        if lpar != -1 and rpar > lpar:
            inner = partdef[lpar + 1 : rpar]
            cols = tuple(c.strip().strip('"') for c in split_top_level_commas(inner) if c.strip())
            if cols:
                return PartitionSnapshot(strategy=strat, columns=cols)
    raw_attrs = part_row[2]
    if isinstance(raw_attrs, (list, tuple)):
        attnums = [as_int(x) for x in raw_attrs]
    else:
        cleaned = str(raw_attrs).replace("{", "").replace("}", "").replace(",", " ")
        attnums = [int(x) for x in cleaned.split() if x.isdigit()]
    p_cols = tuple(attnum_to_name[a] for a in attnums if a in attnum_to_name)
    return PartitionSnapshot(strategy=strat, columns=p_cols)


def _has_intact_append_only_triggers(
    table_schema: str,
    table_name: str,
    rel_trgs: Sequence[Sequence[object]],
) -> bool:
    if not rel_trgs:
        return False
    row_trg = append_only_row_trigger_name(table_name)
    trunc_trg = append_only_truncate_trigger_name(table_name)
    has_row = False
    has_trunc = False
    for row in rel_trgs:
        tgname = str(row[1])
        tgenabled = str(row[2])
        tgtype = as_int(row[3])
        proname = str(row[5])
        proc_schema = str(row[6])
        prosrc = str(row[7] or "").strip()
        if (
            tgenabled != "O"
            or proname != APPEND_ONLY_FUNCTION_NAME
            or proc_schema != table_schema
            or prosrc != _CANON_APPEND_ONLY_BODY
        ):
            continue
        if tgname == row_trg and tgtype == _TG_TYPE_BEFORE_ROW_UPD_DEL:
            has_row = True
        elif tgname == trunc_trg and tgtype == _TG_TYPE_BEFORE_STMT_TRUNC:
            has_trunc = True
    return has_row and has_trunc


def build_live_table(inputs: LiveTableInputs) -> TableSnapshot:
    """Assemble a normalized `TableSnapshot` from introspected `pg_catalog` rows."""
    rel = inputs.rel
    oid_i = as_int(rel[0])
    attnum_to_name = {as_int(a[1]): str(a[2]) for a in inputs.rel_attrs}
    parsed = _parse_rel_constraints(inputs.rel_cons, attnum_to_name)
    pk_set = set(parsed.pk_cols)
    cols = tuple(
        _build_column_snapshot(oid_i, a, pk_set, parsed.nn, inputs.ad_map, inputs.desc_map)
        for a in inputs.rel_attrs
    )
    con_names = {x.name for x in (*parsed.uqs, *parsed.temps, *parsed.exs)}
    if parsed.pk_name:
        con_names.add(parsed.pk_name)
    idxs = tuple(
        parse_indexdef(
            str(ix[7]),
            name=str(ix[1]),
            unique=bool(ix[2]),
            valid=bool(ix[4]),
            nulls_not_distinct=bool(ix[5]),
            reloptions=_as_opt_str_seq(ix[6]),
        )
        for ix in inputs.rel_idxs
        if not bool(ix[3]) and str(ix[1]) not in con_names
    )
    return TableSnapshot(
        name=str(rel[2]),
        schema=str(rel[1]),
        columns=cols,
        primary_key_columns=parsed.pk_cols,
        primary_key_name=parsed.pk_name,
        foreign_keys=tuple(parsed.fks),
        unique_constraints=tuple(parsed.uqs),
        checks=tuple(parsed.chks),
        temporal_constraints=tuple(parsed.temps),
        excludes=tuple(parsed.exs),
        indexes=idxs,
        partition_by=_parse_partition(inputs.part_row, attnum_to_name),
        unlogged=str(rel[4]) == "u",
        append_only=_has_intact_append_only_triggers(str(rel[1]), str(rel[2]), inputs.rel_trgs),
        storage_params=parse_reloptions(_as_opt_str_seq(rel[8])) if len(rel) > 8 else (),
        comment=(inputs.desc_map or {}).get((oid_i, 0)),
        rls_enabled=bool(rel[5]),
        rls_forced=bool(rel[6]),
        policies=_parse_policies(inputs.rel_pols),
    )
