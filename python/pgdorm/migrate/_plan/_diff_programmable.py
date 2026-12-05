"""Diff programmable objects (functions, views, matviews, triggers) between `SchemaSnapshot`s."""

from pgdorm.migrate._catalog import SchemaSnapshot, ViewSnapshot
from pgdorm.migrate._plan._ops_function import (
    CreateOrReplaceFunction,
    CreateOrReplaceTrigger,
    DropFunction,
    DropTrigger,
)
from pgdorm.migrate._plan._ops_view import (
    CreateMaterializedView,
    CreateOrReplaceView,
    DropMaterializedView,
    DropView,
)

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


def _diff_functions(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[ProgrammableOp]:
    cur_map = {fn.key: fn for fn in current.functions}
    des_map = {fn.key: fn for fn in desired.functions}
    ops: list[ProgrammableOp] = []
    for key in sorted(set(cur_map) - set(des_map)):
        cur_fn = cur_map[key]
        ops.append(
            DropFunction(
                schema=cur_fn.schema,
                name=cur_fn.name,
                identity_args=cur_fn.identity_args,
            )
        )
    for key in sorted(des_map):
        des_fn = des_map[key]
        cur_fn = cur_map.get(key)
        if cur_fn is not None and cur_fn.body_sha256 == des_fn.body_sha256:
            continue
        ops.append(
            CreateOrReplaceFunction(
                schema=des_fn.schema,
                name=des_fn.name,
                identity_args=des_fn.identity_args,
                definition=des_fn.definition,
                body_sha256=des_fn.body_sha256,
            )
        )
    return ops


def _drop_view_op(view: ViewSnapshot) -> DropMaterializedView | DropView:
    if view.materialized:
        return DropMaterializedView(schema=view.schema, name=view.name)
    return DropView(schema=view.schema, name=view.name)


def _create_view_op(view: ViewSnapshot) -> CreateMaterializedView | CreateOrReplaceView:
    if view.materialized:
        return CreateMaterializedView(
            schema=view.schema,
            name=view.name,
            definition=view.definition,
            body_sha256=view.body_sha256,
        )
    return CreateOrReplaceView(
        schema=view.schema,
        name=view.name,
        definition=view.definition,
        body_sha256=view.body_sha256,
    )


def _diff_views(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[ProgrammableOp]:
    cur_map = {v.key: v for v in current.views}
    des_map = {v.key: v for v in desired.views}
    ops: list[ProgrammableOp] = [
        _drop_view_op(cur_map[k]) for k in sorted(set(cur_map) - set(des_map))
    ]
    for key in sorted(des_map):
        des_v, cur_v = des_map[key], cur_map.get(key)
        if (
            cur_v is not None
            and cur_v.materialized == des_v.materialized
            and cur_v.body_sha256 == des_v.body_sha256
        ):
            continue
        if cur_v is not None and (cur_v.materialized or des_v.materialized):
            ops.append(_drop_view_op(cur_v))
        ops.append(_create_view_op(des_v))
    return ops


def _diff_triggers(current: SchemaSnapshot, desired: SchemaSnapshot) -> list[ProgrammableOp]:
    cur_map = {t.key: t for t in current.triggers}
    des_map = {t.key: t for t in desired.triggers}
    ops: list[ProgrammableOp] = []
    for key in sorted(set(cur_map) - set(des_map)):
        cur_t = cur_map[key]
        ops.append(DropTrigger(schema=cur_t.schema, table=cur_t.table, name=cur_t.name))
    for key in sorted(des_map):
        des_t = des_map[key]
        cur_t = cur_map.get(key)
        if cur_t is not None and cur_t.body_sha256 == des_t.body_sha256:
            continue
        ops.append(
            CreateOrReplaceTrigger(
                schema=des_t.schema,
                table=des_t.table,
                name=des_t.name,
                definition=des_t.definition,
                body_sha256=des_t.body_sha256,
            )
        )
    return ops


def diff_programmable_objects(
    current: SchemaSnapshot, desired: SchemaSnapshot
) -> list[ProgrammableOp]:
    """Return ordered programmable object ops (functions -> views -> triggers)."""
    return [
        *_diff_functions(current, desired),
        *_diff_views(current, desired),
        *_diff_triggers(current, desired),
    ]
