from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from pgdorm.migrate._catalog import IndexSnapshot, TableSnapshot, normalize_sql_expr
from pgdorm.migrate._plan._ops import (
    AddForeignKey,
    CreateIndex,
    CreateTable,
    DropIndex,
    MigrationOp,
    RenameIndex,
    SetComment,
    SyncTypeTable,
)
from pgdorm.migrate._plan._ops_misc import build_sync_type_table_diff
from pgdorm.migrate.enums import CommentPolicy


def diff_table_comments(
    tname: str,
    cur: TableSnapshot | None,
    des: TableSnapshot,
    *,
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_tbl_c = cur.comment if cur is not None else None
    if des.comment != cur_tbl_c and (
        des.comment is not None or comment_policy is CommentPolicy.MANAGE
    ):
        ops.append(SetComment(kind="table", table=tname, comment=des.comment))
    cur_cols = cur.column_map() if cur is not None else {}
    for col in des.columns:
        cur_col = cur_cols.get(col.name)
        cur_c = cur_col.comment if cur_col is not None else None
        if col.comment != cur_c and (
            col.comment is not None or comment_policy is CommentPolicy.MANAGE
        ):
            ops.append(SetComment(kind="column", table=tname, column=col.name, comment=col.comment))
    return ops


type _IdxSig = tuple[
    tuple[str, ...],
    tuple[str, ...],
    bool,
    bool,
    str | None,
    str,
    str | None,
    tuple[str | None, ...],
]


def _index_sig(idx: IndexSnapshot) -> _IdxSig:
    w = (normalize_sql_expr(idx.where_sql) or "").lower() or None
    exprs = tuple((normalize_sql_expr(e) or "").lower() or None for e in idx.exprs)
    return (
        idx.columns,
        idx.column_orders,
        idx.unique,
        idx.nulls_not_distinct,
        w,
        idx.using.lower(),
        idx.opclass,
        exprs,
    )


def pk_col_for_type_table(tbl: TableSnapshot) -> tuple[str, str] | None:
    pks = [c for c in tbl.columns if c.primary_key]
    return (pks[0].name, pks[0].pg_type) if len(pks) == 1 else None  # pragma: no branch


def _build_fk_dep_graph(
    names: list[str], tables: dict[str, TableSnapshot], schema: str
) -> tuple[dict[str, set[str]], dict[tuple[str, str], list[str]]]:
    key_by_pair = {(tables[n].schema or schema, tables[n].name): n for n in names}
    deps: dict[str, set[str]] = {n: set() for n in names}
    fk_by_dep: dict[tuple[str, str], list[str]] = defaultdict(list)
    for name in names:
        tbl = tables[name]
        t_schema = tbl.schema or schema
        for fk in tbl.foreign_keys:
            ref_key = key_by_pair.get((fk.ref_schema or t_schema, fk.ref_table))
            if ref_key is not None and ref_key != name:
                deps[name].add(ref_key)
                fk_by_dep[(name, ref_key)].append(fk.name)
    return deps, fk_by_dep


def topo_sort_tables(
    tables: dict[str, TableSnapshot],
    *,
    schema: str,
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    names = sorted(tables)
    deps, fk_by_dep = _build_fk_dep_graph(names, tables, schema)
    deferred_fks: dict[str, list[str]] = defaultdict(list)
    while True:
        sorter: TopologicalSorter[str] = TopologicalSorter({n: sorted(deps[n]) for n in names})
        try:
            sorter.prepare()
            break
        except CycleError as exc:
            path: list[str] = list(exc.args[1])
            cycle = set(path[path.index(path[-1]) : -1])
            pick = min(cycle)
            for dep in sorted(deps[pick] & cycle):
                deferred_fks[pick].extend(fk_by_dep[(pick, dep)])
                deps[pick].remove(dep)
    ordered: list[str] = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        ordered.extend(ready)
        sorter.done(*ready)
    return ordered, {k: tuple(sorted(set(v))) for k, v in deferred_fks.items()}


def diff_new_tables(new_map: dict[str, TableSnapshot], *, schema: str) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    create_order, deferred_map = topo_sort_tables(new_map, schema=schema)
    deferred_ops: list[AddForeignKey] = []
    for tname in create_order:
        tbl = new_map[tname]
        defer_names = deferred_map.get(tname, ())
        ops.append(CreateTable(table=tbl, defer_fks=defer_names))
        if defer_names:
            defer_set = set(defer_names)
            deferred_ops.extend(
                AddForeignKey(table=tbl.name, schema=tbl.schema, fk=fk)
                for fk in tbl.foreign_keys
                if fk.name in defer_set
            )
        if tbl.type_seeds:
            pk_info = pk_col_for_type_table(tbl)
            if pk_info is not None:  # pragma: no branch - TypeTable always has a PK
                ops.append(
                    SyncTypeTable(
                        table=tbl.name,
                        schema=tbl.schema,
                        pk_column=pk_info[0],
                        pk_pg_type=pk_info[1],
                        seeds=tbl.type_seeds,
                    )
                )
    ops.extend(deferred_ops)
    return ops


def diff_table_indexes(
    tname: str,
    cur_valid_indexes: list[IndexSnapshot],
    des: TableSnapshot,
    *,
    dropped_col_names: set[str],
    is_part: bool,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_idx_by_sig = {_index_sig(i): i for i in cur_valid_indexes}
    des_idx_by_sig = {_index_sig(i): i for i in des.indexes}
    for sig, idx in cur_idx_by_sig.items():
        if sig not in des_idx_by_sig:
            if not (set(idx.columns) & dropped_col_names):
                ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        else:
            des_idx = des_idx_by_sig[sig]
            if idx.name != des_idx.name:
                ops.append(RenameIndex(table=tname, old_name=idx.name, new_name=des_idx.name))
    for sig, idx in des_idx_by_sig.items():
        if sig not in cur_idx_by_sig:
            ops.append(CreateIndex(table=tname, index=idx, partitioned=is_part))
    return ops


def diff_table_seeds(tname: str, cur: TableSnapshot, des: TableSnapshot) -> list[MigrationOp]:
    return list(
        build_sync_type_table_diff(
            tname, cur.type_seeds, des.type_seeds, pk_col_for_type_table(des)
        )
    )
