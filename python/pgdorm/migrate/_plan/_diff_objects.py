"""Diff programmable objects (functions, views, matviews, triggers) between `SchemaSnapshot`s."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from graphlib import CycleError, TopologicalSorter

from pgdorm.migrate._catalog import (
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    ViewSnapshot,
    normalize_sql_sig,
)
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
from pgdorm.migrate._plan._ops_programmable import (
    CreateMaterializedView,
    CreateOrReplaceFunction,
    CreateOrReplaceTrigger,
    CreateOrReplaceView,
    DropFunction,
    DropMaterializedView,
    DropTrigger,
    DropView,
)
from pgdorm.migrate.enums import CommentPolicy

type ProgrammableOp = (
    CreateOrReplaceFunction
    | DropFunction
    | CreateOrReplaceView
    | DropView
    | CreateMaterializedView
    | DropMaterializedView
    | CreateOrReplaceTrigger
    | DropTrigger
)


def _diff_by_key[T, K: tuple[str, ...]](
    cur_items: Sequence[T],
    des_items: Sequence[T],
    *,
    key_fn: Callable[[T], K],
    same_fn: Callable[[T, T], bool],
    drop_fn: Callable[[T], ProgrammableOp],
    create_fn: Callable[[T], ProgrammableOp],
    canon_items: Sequence[T] | None = None,
    drop_before_replace: Callable[[T, T], bool] | None = None,
) -> tuple[list[ProgrammableOp], list[ProgrammableOp]]:
    cur_map = {key_fn(x): x for x in cur_items}
    des_map = {key_fn(x): x for x in des_items}
    canon_map = {key_fn(x): x for x in canon_items} if canon_items is not None else des_map
    drops: list[ProgrammableOp] = [drop_fn(cur_map[k]) for k in sorted(set(cur_map) - set(des_map))]
    creates: list[ProgrammableOp] = []
    for key in sorted(des_map):
        des_x = canon_map.get(key, des_map[key])
        cur_x = cur_map.get(key)
        if cur_x is not None and same_fn(cur_x, des_x):
            continue
        if (
            cur_x is not None
            and drop_before_replace is not None
            and drop_before_replace(cur_x, des_x)
        ):
            creates.append(drop_fn(cur_x))
        creates.append(create_fn(des_x))
    return drops, creates


def _drop_view_op(v: ViewSnapshot) -> DropMaterializedView | DropView:
    cls = DropMaterializedView if v.materialized else DropView
    return cls(schema=v.schema, name=v.name)


def _create_view_op(v: ViewSnapshot) -> CreateMaterializedView | CreateOrReplaceView:
    cls = CreateMaterializedView if v.materialized else CreateOrReplaceView
    return cls(schema=v.schema, name=v.name, definition=v.definition, body_sha256=v.body_sha256)


def diff_programmable_objects(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
) -> tuple[list[ProgrammableOp], list[ProgrammableOp]]:
    """Return `(pre_table_drops, post_table_ops)` in safe PG dependency order."""
    fn_drops, fn_creates = _diff_by_key(
        current.functions,
        desired.functions,
        canon_items=canonical_desired.functions if canonical_desired is not None else None,
        key_fn=lambda f: f.key,
        same_fn=lambda a, b: a.body_sha256 == b.body_sha256,
        drop_fn=lambda f: DropFunction(schema=f.schema, name=f.name, identity_args=f.identity_args),
        create_fn=lambda f: CreateOrReplaceFunction(
            schema=f.schema,
            name=f.name,
            identity_args=f.identity_args,
            definition=f.definition,
            body_sha256=f.body_sha256,
        ),
    )
    view_drops, view_creates = _diff_by_key(
        current.views,
        desired.views,
        canon_items=canonical_desired.views if canonical_desired is not None else None,
        key_fn=lambda v: v.key,
        same_fn=lambda a, b: a.materialized == b.materialized and a.body_sha256 == b.body_sha256,
        drop_fn=_drop_view_op,
        create_fn=_create_view_op,
        drop_before_replace=lambda a, b: a.materialized or b.materialized,
    )
    trg_drops, trg_creates = _diff_by_key(
        current.triggers,
        desired.triggers,
        canon_items=canonical_desired.triggers if canonical_desired is not None else None,
        key_fn=lambda t: t.key,
        same_fn=lambda a, b: a.body_sha256 == b.body_sha256,
        drop_fn=lambda t: DropTrigger(schema=t.schema, table=t.table, name=t.name),
        create_fn=lambda t: CreateOrReplaceTrigger(
            schema=t.schema,
            table=t.table,
            name=t.name,
            definition=t.definition,
            body_sha256=t.body_sha256,
        ),
    )
    pre_drops = [*trg_drops, *view_drops]
    post_ops = [*fn_drops, *fn_creates, *view_creates, *trg_creates]
    return pre_drops, post_ops


def diff_table_comments(
    tname: str,
    cur: TableSnapshot | None,
    des: TableSnapshot,
    *,
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> list[MigrationOp]:
    manage = comment_policy is CommentPolicy.MANAGE
    ops: list[MigrationOp] = []
    cur_tbl_c = cur.comment if cur is not None else None
    if des.comment != cur_tbl_c and (des.comment is not None or manage):
        ops.append(SetComment(kind="table", table=tname, comment=des.comment))
    cur_cols = cur.column_map() if cur is not None else {}
    for col in des.columns:
        cur_c = cur_cols[col.name].comment if col.name in cur_cols else None
        if col.comment != cur_c and (col.comment is not None or manage):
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
    exprs = tuple(normalize_sql_sig(e) for e in idx.exprs)
    cols = tuple(
        "" if (i < len(exprs) and exprs[i] is not None) else c for i, c in enumerate(idx.columns)
    )
    return (
        cols,
        idx.column_orders,
        idx.unique,
        idx.nulls_not_distinct,
        normalize_sql_sig(idx.where_sql),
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
    tables: dict[str, TableSnapshot], *, schema: str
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
        if (
            tbl.type_seeds and (pk_info := pk_col_for_type_table(tbl)) is not None
        ):  # pragma: no branch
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
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    des_by_name = {i.name: i for i in des.indexes}
    cmp_indexes = canon_des.indexes if canon_des is not None else des.indexes
    cur_idx_by_sig = {_index_sig(i): i for i in cur_valid_indexes}
    des_idx_by_sig = {_index_sig(i): des_by_name.get(i.name, i) for i in cmp_indexes}
    for sig, idx in cur_idx_by_sig.items():
        if sig not in des_idx_by_sig:
            if not (set(idx.columns) & dropped_col_names):
                ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        elif idx.name != (des_name := des_idx_by_sig[sig].name):
            ops.append(RenameIndex(table=tname, old_name=idx.name, new_name=des_name))
    ops.extend(
        CreateIndex(table=tname, index=idx, partitioned=is_part)
        for sig, idx in des_idx_by_sig.items()
        if sig not in cur_idx_by_sig
    )
    return ops


def diff_table_seeds(tname: str, cur: TableSnapshot, des: TableSnapshot) -> list[MigrationOp]:
    return list(
        build_sync_type_table_diff(
            tname, cur.type_seeds, des.type_seeds, pk_col_for_type_table(des)
        )
    )
