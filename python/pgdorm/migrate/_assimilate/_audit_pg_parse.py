from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._audit import (
    ExclusionConstraintInfo,
    FkMetaInfo,
    ViewInfo,
)
from pgdorm.migrate._catalog import as_int
from pgdorm.query import ResultRow

_CONFUPD_MAP: frozendict[str, str] = frozendict(
    {"r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class RelInventory:
    table_oids: list[int]
    view_oids: list[int]
    table_name_by_oid: dict[int, str]
    view_seed: tuple[tuple[int, str, bool], ...]
    foreign_tables: tuple[str, ...]
    non_part_table_oids: list[int]
    table_row_estimates: dict[str, int]


def classify_relations(rel_rows: Sequence[ResultRow]) -> RelInventory:
    table_oids: list[int] = []
    view_oids: list[int] = []
    table_name_by_oid: dict[int, str] = {}
    view_seed: list[tuple[int, str, bool]] = []
    foreign_tables: list[str] = []
    non_part_oids: list[int] = []
    row_estimates: dict[str, int] = {}
    for row in rel_rows:
        oid_raw, name_raw, kind_raw, is_part_raw = row[0], row[1], row[2], row[3]
        oid_i, name_s, kind_s = as_int(oid_raw), str(name_raw), str(kind_raw)
        if kind_s in ("r", "p") and not bool(is_part_raw):
            table_oids.append(oid_i)
            table_name_by_oid[oid_i] = name_s
            if len(row) > 4 and isinstance(row[4], (int, float)) and row[4] >= 0:
                row_estimates[name_s] = int(row[4])
            if kind_s == "r":
                non_part_oids.append(oid_i)
        elif kind_s in ("v", "m"):
            view_oids.append(oid_i)
            view_seed.append((oid_i, name_s, kind_s == "m"))
        elif kind_s == "f":
            foreign_tables.append(name_s)
    return RelInventory(
        table_oids=table_oids,
        view_oids=view_oids,
        table_name_by_oid=table_name_by_oid,
        view_seed=tuple(view_seed),
        foreign_tables=tuple(sorted(foreign_tables)),
        non_part_table_oids=sorted(non_part_oids),
        table_row_estimates=row_estimates,
    )


def parse_constraints(
    rows: Sequence[ResultRow], table_name_by_oid: dict[int, str]
) -> tuple[tuple[ExclusionConstraintInfo, ...], tuple[FkMetaInfo, ...]]:
    exclusions: list[ExclusionConstraintInfo] = []
    fk_metas: list[FkMetaInfo] = []
    for con_rel_r, cname_r, ctype_r, upd_r, defer_r, cdef_r in rows:
        tname_s, cname_s, ctype_s = table_name_by_oid[as_int(con_rel_r)], str(cname_r), str(ctype_r)
        if ctype_s == "x":
            exclusions.append(
                ExclusionConstraintInfo(table=tname_s, name=cname_s, definition=str(cdef_r))
            )
            continue
        on_upd = _CONFUPD_MAP.get(str(upd_r)) if ctype_s == "f" else None
        if on_upd is not None or bool(defer_r):
            fk_metas.append(
                FkMetaInfo(table=tname_s, name=cname_s, on_update=on_upd, deferrable=bool(defer_r))
            )
    return tuple(exclusions), tuple(fk_metas)


def parse_views(
    view_seed: tuple[tuple[int, str, bool], ...],
    view_def_rows: Sequence[ResultRow],
    view_dep_rows: Sequence[ResultRow],
    table_name_by_oid: dict[int, str],
    *,
    include_definitions: bool,
) -> tuple[ViewInfo, ...]:
    view_def_by_oid = {as_int(void_r): str(vdef_r) for void_r, vdef_r in view_def_rows}
    view_dep_tables: dict[int, set[str]] = defaultdict(set)
    for void_r, ref_oid_r in view_dep_rows:
        view_dep_tables[as_int(void_r)].add(table_name_by_oid[as_int(ref_oid_r)])
    return tuple(
        ViewInfo(
            name=vname_s,
            materialized=is_mat,
            depends_on_tables=tuple(sorted(view_dep_tables.get(void_i, set()))),
            definition=view_def_by_oid.get(void_i) if include_definitions else None,
        )
        for void_i, vname_s, is_mat in view_seed
    )


def parse_attrs_and_serials(
    attr_rows: Sequence[ResultRow],
    serial_rows: Sequence[ResultRow],
    table_name_by_oid: dict[int, str],
) -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
    attname_map: dict[tuple[int, int], str] = {}
    multidim: set[tuple[str, str]] = set()
    for rel_r, attnum_r, attname_r, ndims_r in attr_rows:
        rel_i, cname_s = as_int(rel_r), str(attname_r)
        attname_map[(rel_i, as_int(attnum_r))] = cname_s
        if as_int(ndims_r) > 1 and rel_i in table_name_by_oid:
            multidim.add((table_name_by_oid[rel_i], cname_s))
    serial_owned = {
        (table_name_by_oid[as_int(rel_r)], attname_map[(as_int(rel_r), as_int(sub_r))])
        for rel_r, sub_r in serial_rows
    }
    return frozenset(serial_owned), frozenset(multidim)
