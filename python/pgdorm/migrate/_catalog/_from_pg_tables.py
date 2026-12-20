"""Table, constraint, and catalog lookup assembly helpers for `pg_catalog` introspection."""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.enums import PartitionStrategy
from pgdorm.migrate._catalog._ext_filter import IntrospectedRel, classify_table_indexes
from pgdorm.migrate._catalog._models_objects import (
    CheckSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._catalog._pooler import (
    as_int,
    as_int_list,
    build_table_columns,
    decode_confdeltype,
    parse_exclude_condef,
)
from pgdorm.migrate._catalog._sql_norm import normalize_sql_expr
from pgdorm.model import AnyTable
from pgdorm.query import ResultRow

_CHECK_WRAP_RE = re.compile(
    r"^CHECK\s*\((.*)\)(?:\s+NOT\s+(?:VALID|ENFORCED))?$", re.IGNORECASE | re.DOTALL
)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_PART_STRATEGIES = frozendict(
    {"r": PartitionStrategy.RANGE, "l": PartitionStrategy.LIST, "h": PartitionStrategy.HASH}
)

type TableConstraints = tuple[
    tuple[FkSnapshot, ...],
    tuple[UniqueSnapshot, ...],
    tuple[TemporalSnapshot, ...],
    tuple[ExcludeSnapshot, ...],
    tuple[CheckSnapshot, ...],
]


def _filter_target_rels(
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


def _index_attr_rows(
    attr_rows: Sequence[ResultRow],
) -> tuple[dict[int, dict[int, str]], dict[int, list[ResultRow]]]:
    attname_by_rel: dict[int, dict[int, str]] = defaultdict(dict)
    attrs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in attr_rows:
        relid = as_int(row[0])
        attname_by_rel[relid][as_int(row[1])] = str(row[2])
        attrs_by_rel[relid].append(row)
    return attname_by_rel, attrs_by_rel


def _index_descriptions(
    desc_rows: Sequence[ResultRow],
) -> tuple[dict[int, str], dict[tuple[int, int], str]]:
    table_comments: dict[int, str] = {}
    col_comments: dict[tuple[int, int], str] = {}
    for objoid_r, subid_r, desc_r in desc_rows:
        if not desc_r:  # pragma: no cover - PG removes row on IS ''; guards external catalog writes
            continue
        text = str(desc_r)
        oid, subid = as_int(objoid_r), as_int(subid_r)
        if subid == 0:
            table_comments[oid] = text
        elif subid > 0:  # pragma: no branch - pg_class pg_description objsubid is >= 0
            col_comments[(oid, subid)] = text
    return table_comments, col_comments


def strip_check_wrapper(condef: str) -> str:
    m = _CHECK_WRAP_RE.match(condef.strip())
    inner = m.group(1) if m else condef
    return normalize_sql_expr(inner) or inner


@dataclass(frozen=True, kw_only=True, slots=True)
class _CatalogLookup:
    attrs_by_rel: Mapping[int, Sequence[ResultRow]]
    attname_by_rel: dict[int, dict[int, str]]
    def_map: dict[tuple[int, int], str]
    pk_order: Mapping[int, tuple[int, ...]]
    pk_names: Mapping[int, str]
    nn_by_col: dict[tuple[int, int], tuple[str, bool]]
    cons_by_rel: Mapping[int, Sequence[ResultRow]]
    idxs_by_rel: Mapping[int, Sequence[ResultRow]]
    rel_name_by_oid: dict[int, tuple[str, str]]
    nnd_by_idx_oid: Mapping[int, bool]
    part_by_rel: Mapping[int, tuple[str, list[int]]]
    user_type_nsp: Mapping[int, str]
    live_seeds: Mapping[tuple[str, str], tuple[tuple[str, str], ...]]
    policies_by_rel: Mapping[int, tuple[PolicySnapshot, ...]]
    table_comments: Mapping[int, str]
    col_comments: Mapping[tuple[int, int], str]


def _build_table_constraints(rel_oid: int, lookup: _CatalogLookup) -> TableConstraints:
    col_map = lookup.attname_by_rel[rel_oid]
    fks: list[FkSnapshot] = []
    uniques: list[UniqueSnapshot] = []
    temporals: list[TemporalSnapshot] = []
    excludes: list[ExcludeSnapshot] = []
    checks: list[CheckSnapshot] = []
    for row in lookup.cons_by_rel[rel_oid]:
        conname, contype, convalidated, conenforced = (
            str(row[1]),
            str(row[2]),
            bool(row[3]),
            bool(row[13]),
        )
        key_cols = tuple(col_map[n] for n in as_int_list(row[4]) if n in col_map)
        if contype == "f":
            ref_oid = as_int(row[5])
            ref_schema, ref_table = lookup.rel_name_by_oid[ref_oid]
            ref_col_map = lookup.attname_by_rel[ref_oid]
            fks.append(
                FkSnapshot(
                    name=conname,
                    columns=key_cols,
                    ref_schema=ref_schema,
                    ref_table=ref_table,
                    ref_columns=tuple(
                        ref_col_map[n] for n in as_int_list(row[6]) if n in ref_col_map
                    ),
                    on_delete=decode_confdeltype(
                        str(row[7]), as_int_list(row[8]) if row[8] is not None else None, col_map
                    ),
                    validated=convalidated,
                    deferrable=bool(row[11]),
                    initially_deferred=bool(row[12]),
                    enforced=conenforced,
                    period=bool(row[14]),
                )
            )
        elif contype in ("u", "p") and _WITHOUT_OVERLAPS_RE.search(str(row[10])) and key_cols:
            temporals.append(
                TemporalSnapshot(
                    name=conname,
                    columns=key_cols[:-1],
                    range_column=key_cols[-1],
                    is_primary_key=(contype == "p"),
                )
            )
        elif contype == "u":
            uniques.append(
                UniqueSnapshot(
                    name=conname,
                    columns=key_cols,
                    nulls_not_distinct=lookup.nnd_by_idx_oid.get(as_int(row[9]), False),
                )
            )
        elif contype == "x":
            using, elements, where_sql = parse_exclude_condef(str(row[10]))
            excludes.append(
                ExcludeSnapshot(
                    name=conname,
                    using=using,
                    elements=elements,
                    where_sql=where_sql,
                )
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
        tuple(sorted(excludes, key=lambda e: e.name)),
        tuple(sorted(checks, key=lambda c: c.name)),
    )


def _build_table_snapshot(
    rel: IntrospectedRel, lookup: _CatalogLookup, *, schema_tag: str | None
) -> TableSnapshot:
    col_map = lookup.attname_by_rel[rel.oid]
    pk_nums = lookup.pk_order.get(rel.oid, ())
    part_info = lookup.part_by_rel.get(rel.oid)
    fks, uniques, temporals, excludes, checks = _build_table_constraints(rel.oid, lookup)
    indexes, unmanaged = classify_table_indexes(lookup.idxs_by_rel[rel.oid], col_map)
    part_spec = (
        PartitionSnapshot(
            strategy=(
                _PART_STRATEGIES[part_info[0]]
                if part_info[0] in _PART_STRATEGIES
                else PartitionStrategy(part_info[0].lower())
            ),
            columns=tuple(col_map[n] for n in part_info[1] if n > 0 and n in col_map),
        )
        if part_info is not None
        else None
    )
    attr_rows = lookup.attrs_by_rel[rel.oid]
    base_cols = build_table_columns(
        rel.oid,
        attr_rows,
        lookup.def_map,
        set(pk_nums),
        lookup.nn_by_col,
        lookup.user_type_nsp,
    )
    cols = tuple(
        replace(col, comment=comment)
        if (comment := lookup.col_comments.get((rel.oid, as_int(row[1])))) is not None
        else col
        for col, row in zip(base_cols, attr_rows, strict=True)
    )
    return TableSnapshot(
        name=rel.relname,
        schema=schema_tag,
        columns=cols,
        primary_key_columns=tuple(col_map[n] for n in pk_nums if n in col_map),
        primary_key_name=lookup.pk_names.get(rel.oid),
        foreign_keys=fks,
        unique_constraints=uniques,
        checks=checks,
        temporal_constraints=temporals,
        excludes=excludes,
        indexes=indexes,
        unmanaged_indexes=unmanaged,
        partition_by=part_spec,
        type_seeds=lookup.live_seeds.get((rel.schema, rel.relname), ()),
        unlogged=(rel.relpersistence == "u"),
        comment=lookup.table_comments.get(rel.oid),
        rls_enabled=rel.rls_enabled,
        rls_forced=rel.rls_forced,
        policies=lookup.policies_by_rel.get(rel.oid, ()),
    )


def _match_type_tables(
    type_tables: Sequence[AnyTable],
    present_keys: set[tuple[str, str]],
    *,
    default_schema: str,
    single_schema: str | None,
) -> list[tuple[tuple[str, str], AnyTable]]:
    return [
        (key, tbl)
        for tbl in type_tables
        if tbl.__pg_is_type_table__
        for key in (
            (
                single_schema
                if single_schema is not None
                else (tbl.__pg_schema__ or default_schema),
                tbl.__pg_table__,
            ),
        )
        if key in present_keys
    ]
