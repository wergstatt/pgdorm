"""CLI commands for syncing and checking the canonical SQL object mirror."""

import json

from pgdorm.migrate._assimilate import introspect_catalog_extras
from pgdorm.migrate._catalog import (
    FunctionSnapshot,
    SchemaSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
)
from pgdorm.migrate._cli._types import AppContext, CmdResult, ObjectsSyncCmd
from pgdorm.migrate._plan import check_object_mirror, sync_object_mirror
from pgdorm.model import JsonObject


async def _live_object_snapshot(ctx: AppContext) -> SchemaSnapshot:
    funcs: list[FunctionSnapshot] = []
    views: list[ViewSnapshot] = []
    trgs: list[TriggerSnapshot] = []
    for sch in ctx.app.schemas:
        ext = await introspect_catalog_extras(ctx.pool, sch, include_definitions=True)
        funcs.extend(
            FunctionSnapshot(
                schema=sch,
                name=r.name,
                identity_args=r.identity_args,
                definition=r.definition or "",
            )
            for r in ext.routines
            if r.definition
        )
        views.extend(
            ViewSnapshot(
                schema=sch,
                name=v.name,
                materialized=v.materialized,
                definition=v.definition or "",
            )
            for v in ext.views
            if v.definition
        )
        trgs.extend(
            TriggerSnapshot(schema=sch, table=t.table, name=t.name, definition=t.definition or "")
            for t in ext.triggers
            if t.definition
        )
    return SchemaSnapshot(
        schema=ctx.schema,
        schemas=tuple(ctx.app.schemas),
        tables={},
        functions=tuple(funcs),
        views=tuple(views),
        triggers=tuple(trgs),
    )


async def cmd_objects_sync(ctx: AppContext, cmd: ObjectsSyncCmd) -> CmdResult:
    snap = await _live_object_snapshot(ctx)
    res = sync_object_mirror(snap, ctx.migrations_dir, prune=cmd.prune)
    payload: JsonObject = {
        "written": [str(p) for p in res.written],
        "removed": [str(p) for p in res.removed],
        "unchanged": [str(p) for p in res.unchanged],
    }
    out = (
        json.dumps(payload, indent=2)
        if ctx.as_json
        else f"Synced object mirror in {ctx.migrations_dir}: "
        f"{len(res.written)} written, {len(res.removed)} removed, {len(res.unchanged)} unchanged."
    )
    return CmdResult(output=out)


async def cmd_objects_check(ctx: AppContext) -> CmdResult:
    snap = await _live_object_snapshot(ctx)
    res = check_object_mirror(snap, ctx.migrations_dir)
    payload: JsonObject = {
        "in_sync": res.in_sync,
        "drifts": [{"kind": d.kind, "path": str(d.path)} for d in res.drifts],
    }
    out = (
        json.dumps(payload, indent=2)
        if ctx.as_json
        else (
            "Object mirror is in sync."
            if res.in_sync
            else "\n".join(f"[{d.kind.upper()}] {d.path}" for d in res.drifts)
        )
    )
    return CmdResult(output=out, exit_code=0 if res.in_sync else 2)
