import re
from collections import defaultdict
from collections.abc import Mapping, Sequence

from pgdorm.migrate._catalog._ext_filter import IntrospectedRel, classify_table_indexes
from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    FkSnapshot,
    PartitionSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    build_table_columns,
    decode_confdeltype,
)
from pgdorm.query import ResultRow

_CHECK_WRAP_RE = re.compile(
    r"^CHECK\s*\((.*)\)(?:\s+NOT\s+(?:VALID|ENFORCED))?$", re.IGNORECASE | re.DOTALL
)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_PART_STRATEGIES = frozendict({"r": "RANGE", "l": "LIST", "h": "HASH"})

type TableConstraints = tuple[
    tuple[FkSnapshot, ...],
    tuple[UniqueSnapshot, ...],
    tuple[TemporalSnapshot, ...],
    tuple[CheckSnapshot, ...],
]


def filter_target_rels(
    rel_rows: Sequence[IntrospectedRel],
    ignore_tables: frozenset[str],
    ext_owned_oids: Mapping[int, str],
) -> list[IntrospectedRel]:
    return [
        r
        for r in rel_rows
        if r.relname not in ignore_tables
        and f"{r.schema}.{r.relname}" not in ignore_tables
        and r.oid not in ext_owned_oids
    ]


def index_attr_rows(
    attr_rows: Sequence[ResultRow],
) -> tuple[dict[int, dict[int, str]], dict[int, list[ResultRow]]]:
    attname_by_rel: dict[int, dict[int, str]] = defaultdict(dict)
    attrs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in attr_rows:
        relid = as_int(row[0])
        attname_by_rel[relid][as_int(row[1])] = str(row[2])
        attrs_by_rel[relid].append(row)
    return attname_by_rel, attrs_by_rel


def strip_check_wrapper(condef: str) -> str:
    m = _CHECK_WRAP_RE.match(condef.strip())
    inner = m.group(1) if m else condef
    return normalize_sql_expr(inner) or inner


def build_table_constraints(
    con_rows: Sequence[ResultRow],
    col_map: dict[int, str],
    rel_name_by_oid: dict[int, tuple[str, str]],
    attname_by_rel: dict[int, dict[int, str]],
    nnd_by_idx_oid: Mapping[int, bool],
) -> TableConstraints:
    fks: list[FkSnapshot] = []
    uniques: list[UniqueSnapshot] = []
    temporals: list[TemporalSnapshot] = []
    checks: list[CheckSnapshot] = []
    for row in con_rows:
        conname, contype, convalidated = str(row[1]), str(row[2]), bool(row[3])
        conenforced = bool(row[13])
        key_cols = tuple(col_map[n] for n in as_int_list(row[4]) if n in col_map)
        if contype == "f":
            ref_oid = as_int(row[5])
            ref_schema, ref_table = rel_name_by_oid[ref_oid]
            ref_col_map = attname_by_rel[ref_oid]
            ref_cols = tuple(ref_col_map[n] for n in as_int_list(row[6]) if n in ref_col_map)
            setnull_cols = as_int_list(row[8]) if row[8] is not None else None
            fks.append(
                FkSnapshot(
                    name=conname,
                    columns=key_cols,
                    ref_schema=ref_schema,
                    ref_table=ref_table,
                    ref_columns=ref_cols,
                    on_delete=decode_confdeltype(str(row[7]), setnull_cols, col_map),
                    validated=convalidated,
                    deferrable=bool(row[11]),
                    initially_deferred=bool(row[12]),
                    enforced=conenforced,
                )
            )
        elif contype in ("u", "p"):
            if _WITHOUT_OVERLAPS_RE.search(str(row[10])) and key_cols:
                temporals.append(
                    TemporalSnapshot(
                        name=conname,
                        columns=key_cols[:-1],
                        range_column=key_cols[-1],
                        is_primary_key=(contype == "p"),
                    )
                )
            elif contype == "u":
                nnd = nnd_by_idx_oid.get(as_int(row[9]), False)
                uniques.append(
                    UniqueSnapshot(name=conname, columns=key_cols, nulls_not_distinct=nnd)
                )
        elif contype == "c":
            checks.append(
                CheckSnapshot(
                    name=conname,
                    expr_sql=strip_check_wrapper(str(row[10])),
                    validated=convalidated,
                    enforced=conenforced,
                )
            )
    return (
        tuple(sorted(fks, key=lambda f: f.name)),
        tuple(sorted(uniques, key=lambda u: u.name)),
        tuple(sorted(temporals, key=lambda t: t.name)),
        tuple(sorted(checks, key=lambda c: c.name)),
    )


def build_table_snapshot(
    rel: IntrospectedRel,
    *,
    schema_tag: str | None,
    attrs: Sequence[ResultRow],
    col_map: dict[int, str],
    def_map: dict[tuple[int, int], str],
    pk_nums: tuple[int, ...],
    pk_name: str | None,
    nn_by_col: dict[tuple[int, int], tuple[str, bool]],
    con_rows: Sequence[ResultRow],
    idx_rows: Sequence[ResultRow],
    rel_name_by_oid: dict[int, tuple[str, str]],
    attname_by_rel: dict[int, dict[int, str]],
    nnd_by_idx_oid: Mapping[int, bool],
    part_info: tuple[str, list[int]] | None,
    user_type_nsp: Mapping[int, str],
    seeds: tuple[tuple[str, str], ...],
    comment: str | None,
) -> TableSnapshot:
    fks, uniques, temporals, checks = build_table_constraints(
        con_rows, col_map, rel_name_by_oid, attname_by_rel, nnd_by_idx_oid
    )
    indexes, unmanaged = classify_table_indexes(idx_rows, col_map)
    part_spec = (
        PartitionSnapshot(
            strategy=_PART_STRATEGIES.get(part_info[0], part_info[0].upper()),
            columns=tuple(col_map[n] for n in part_info[1] if n > 0 and n in col_map),
        )
        if part_info is not None
        else None
    )
    return TableSnapshot(
        name=rel.relname,
        schema=schema_tag,
        columns=build_table_columns(
            rel.oid, attrs, def_map, set(pk_nums), nn_by_col, user_type_nsp
        ),
        primary_key_columns=tuple(col_map[n] for n in pk_nums if n in col_map),
        primary_key_name=pk_name,
        foreign_keys=fks,
        unique_constraints=uniques,
        checks=checks,
        temporal_constraints=temporals,
        indexes=indexes,
        unmanaged_indexes=unmanaged,
        partition_by=part_spec,
        type_seeds=seeds,
        unlogged=(rel.relpersistence == "u"),
        comment=comment,
    )
