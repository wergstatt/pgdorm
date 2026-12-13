"""Round-trip-lean execution: pipeline consecutive migration steps and batch ledger writes."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import assert_never
from typing import cast as typing_cast

from pgdorm._pgdorm import PostgresError, RustCompiledQuery, ddl_as_query
from pgdorm.enums import ExtractField
from pgdorm.migrate._catalog import (
    DdlAction,
    EnumBackfillAction,
    LockPolicy,
    MigrationError,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationStatusEnum,
    MigrationStep,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    enforce_closed_world_fks,
    fetch_existing_schemas,
    introspect_schema,
    introspect_schemas,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._schema import (
    HazardLevelType,
    LockModeType,
    MigrationEventRecord,
    MigrationEventType,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._plan import MigrationPlan, compile_plan, diff_snapshots
from pgdorm.model import AnyTable, Expr, FrozenRegistry, Registry, RoutineSpec, case
from pgdorm.query import (
    Executable,
    InsertFromSelect,
    ResultRow,
    Select,
    cast,
    extract,
    func,
    insert,
    lit,
    select_expr,
)
from pgdorm.runtime import Pool, Transaction
from pgdorm.view import View


def type_tables(tables: Sequence[AnyTable]) -> tuple[AnyTable, ...]:
    return tuple(
        t
        for t in tables
        if t.__pg_is_type_table__ and not t.__pg_abstract__ and not t.__pg_read_only__
    )


_MULTI_LOCK_SENTINEL = "pgdorm_lock_busy"


def _schema_lock_query(ddl_lock_key: str, lock_schemas: Sequence[str]) -> Select[ResultRow]:
    multi_keys = sorted(set(lock_schemas))
    if len(multi_keys) <= 1:
        return select_expr(func("pg_advisory_xact_lock", func("hashtext", ddl_lock_key)))
    locks = [
        func("pg_try_advisory_xact_lock", func("hashtext", f"pgdorm_ddl:{s}"), returns=bool)
        for s in multi_keys
    ]
    all_locked = locks[0]
    for lk in locks[1:]:
        all_locked = all_locked & lk
    return select_expr(
        cast(case((all_locked, lit("1")), else_=lit(_MULTI_LOCK_SENTINEL)), "int4", returns=int)
    )


async def run_steps_committed(
    tx: Transaction,
    steps: Sequence[MigrationStep],
    *,
    ddl_lock_key: str,
    lock_schemas: Sequence[str] = (),
    ledger: Sequence[Executable[object]] = (),
    pre_commit: Callable[[Transaction], Awaitable[None]] | None = None,
) -> None:
    """Run `steps` in `tx` and commit, sharing one pipeline between consecutive SQL steps."""
    batch: list[RustCompiledQuery] = [tx._compile(_schema_lock_query(ddl_lock_key, lock_schemas))]
    try:
        for step in steps:
            match step.action:
                case DdlAction(ddl=ddl):
                    batch.append(ddl_as_query(ddl))
                case QueryAction(query=query):
                    batch.append(query)
                case PythonAction(fn=fn, atomic=atomic):
                    if not atomic:  # pragma: no cover - non-atomic steps never enter tx groups
                        raise MigrationError("Non-atomic RunPython cannot run inside a tx batch")
                    await tx._rust.execute_pipeline(batch, commit=False)
                    batch = []
                    # typing-boundary: atomic=True dispatches Transaction to PythonMigrationFn
                    tx_fn = typing_cast(Callable[[Transaction], Awaitable[None]], fn)
                    await tx_fn(tx)
                case EnumBackfillAction():  # pragma: no cover - batched backfill runs outside tx
                    raise MigrationError("Batched enum backfill cannot run inside a tx batch")
                case _:
                    assert_never(step.action)
        batch.extend(tx._compile(row) for row in ledger)
        if pre_commit is not None:
            await tx._rust.execute_pipeline(batch, commit=False)
            await pre_commit(tx)
            await tx._rust.commit()
        else:
            await tx._rust.execute_pipeline(batch, commit=True)
    except PostgresError as exc:
        if _MULTI_LOCK_SENTINEL in str(exc):
            raise MigrationLockError(
                f"Another migration is currently running on overlapping schema(s) "
                f"{sorted(set(lock_schemas))!r}"
            ) from exc
        raise
    tx._committed = True


def _elapsed_ms() -> Expr[int]:
    """Milliseconds since this transaction began, measured by the server right before COMMIT."""
    elapsed = func("clock_timestamp", returns=datetime) - func("now", returns=datetime)
    return cast(extract(ExtractField.EPOCH, elapsed) * 1000, "int4", returns=int)


def group_ledger_rows(
    migration_id: int, group: Sequence[tuple[int, MigrationStep]]
) -> tuple[InsertFromSelect[MigrationStepRecord] | InsertFromSelect[MigrationEventRecord], ...]:
    """Step rows and STEP_OK events that commit atomically with the group's DDL."""
    rows: list[InsertFromSelect[MigrationStepRecord] | InsertFromSelect[MigrationEventRecord]] = []
    for idx, step in group:
        rows.append(
            insert(MigrationStepRecord).from_select(
                select_expr(
                    lit(migration_id),
                    lit(idx),
                    lit(step.op_kind),
                    lit(step.target_table, "text"),
                    lit(step.sql, "text"),
                    lit(LockModeType(step.lock_mode)),
                    lit(HazardLevelType(step.hazard_level)),
                    lit(True),
                    lit(MigrationStatusType(MigrationStatusEnum.APPLIED)),
                    _elapsed_ms(),
                ),
                columns=[
                    MigrationStepRecord.migration_id,
                    MigrationStepRecord.step_index,
                    MigrationStepRecord.op_kind,
                    MigrationStepRecord.target_table,
                    MigrationStepRecord.sql_text,
                    MigrationStepRecord.lock_mode_type_id,
                    MigrationStepRecord.hazard_level_type_id,
                    MigrationStepRecord.transactional,
                    MigrationStepRecord.migration_status_type_id,
                    MigrationStepRecord.duration_ms,
                ],
            )
        )
        rows.append(
            insert(MigrationEventRecord).from_select(
                select_expr(
                    lit(migration_id),
                    lit(MigrationEventType(MigrationEventTypeEnum.STEP_OK)),
                    lit(idx),
                    _elapsed_ms(),
                    lit(step.description, "text"),
                ),
                columns=[
                    MigrationEventRecord.migration_id,
                    MigrationEventRecord.migration_event_type_id,
                    MigrationEventRecord.step_index,
                    MigrationEventRecord.duration_ms,
                    MigrationEventRecord.detail,
                ],
            )
        )
    return tuple(rows)


def _app_schemas(tables: Sequence[AnyTable], default_schema: str) -> tuple[str, ...]:
    found = {
        t.__pg_schema__ or default_schema
        for t in tables
        if not t.__pg_abstract__ and not t.__pg_read_only__ and t.__pg_temp_mode__ is None
    }
    return tuple(sorted(found)) if found else (default_schema,)


async def introspect_for_tables(
    conn: Pool | Transaction,
    target_schema: str,
    tables: Sequence[AnyTable],
    ignore_tables: frozenset[str],
    tts: Sequence[AnyTable],
    *,
    schemas: Sequence[str] | None = None,
) -> SchemaSnapshot:
    eff_schemas = tuple(dict.fromkeys(schemas)) if schemas else _app_schemas(tables, target_schema)
    if len(eff_schemas) > 1:
        return await introspect_schemas(
            conn,
            eff_schemas,
            default_schema=target_schema,
            ignore_tables=ignore_tables,
            type_tables=tts,
        )
    sch = eff_schemas[0]
    snap = await introspect_schema(conn, sch, ignore_tables=ignore_tables, type_tables=tts)
    if sch not in {target_schema, "public"} and (
        existing := await fetch_existing_schemas(conn, (sch,))
    ):
        return replace(snap, schemas=existing)
    return snap


_DEFAULT_LOCK_POLICY = LockPolicy()


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPolicy:
    """Shared execution, lock, hazard, and programmable-object policy for migration runners."""

    schemas: Sequence[str] | None = None
    online: bool = True
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False
    verify_checksums: bool = True
    allow_newer_migrations: bool = False
    ignore_tables: frozenset[str] = frozenset()
    manage_objects: bool | None = None
    views: Sequence[type[View]] = ()
    routines: Sequence[RoutineSpec] = ()


def should_manage_objects(
    source: Sequence[AnyTable] | Registry | FrozenRegistry,
    tables: Sequence[AnyTable],
    views: Sequence[type[View]],
    routines: Sequence[RoutineSpec],
    *,
    explicit: bool | None = None,
) -> bool:
    """Return True when programmable objects (views/routines/triggers) are managed closed-world."""
    if explicit is not None:
        return explicit
    return (
        isinstance(source, (Registry, FrozenRegistry))
        or bool(views)
        or bool(routines)
        or any(getattr(t, "__pg_triggers__", ()) for t in tables)
    )


def unpack_table_source(
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
    *,
    views: Sequence[type[View]] = (),
    routines: Sequence[RoutineSpec] = (),
) -> tuple[tuple[AnyTable, ...], tuple[type[View], ...], tuple[RoutineSpec, ...]]:
    if isinstance(tables, (Registry, FrozenRegistry)):
        reg_views = tuple(v for v in tables.views if isinstance(v, type) and issubclass(v, View))
        return (
            tables.tables,
            tuple(dict.fromkeys((*reg_views, *views))),
            tuple(dict.fromkeys((*tables.routines, *routines))),
        )
    phys = tuple(t for t in tables if not issubclass(t, View))
    inline_views = tuple(t for t in tables if issubclass(t, View))
    return phys, tuple(dict.fromkeys((*inline_views, *views))), tuple(routines)


@dataclass(frozen=True, kw_only=True, slots=True)
class HazardPolicy:
    allow_destructive: bool = False
    allow_breaking: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ManagedScope:
    target_schema: str
    tables: Sequence[AnyTable]
    schemas: Sequence[str] | None = None
    ignore_tables: frozenset[str] = frozenset()
    views: Sequence[type[View]] = ()
    routines: Sequence[RoutineSpec] = ()
    manage_objects: bool = False

    @property
    def type_tables(self) -> tuple[AnyTable, ...]:
        return type_tables(self.tables)


async def plan_with_snapshot(
    pool: Pool,
    scope: ManagedScope,
    *,
    title: str,
    online: bool,
    before_snapshot: SchemaSnapshot | None = None,
) -> MigrationPlan:
    managed = tuple(scope.schemas) if scope.schemas else (scope.target_schema,)
    live = (
        before_snapshot
        if before_snapshot is not None
        else await introspect_for_tables(
            pool,
            scope.target_schema,
            scope.tables,
            scope.ignore_tables,
            scope.type_tables,
            schemas=managed,
        )
    )
    raw_desired = snapshot_from_tables(
        *scope.tables,
        views=scope.views,
        routines=scope.routines,
        schema=scope.target_schema,
    )
    await enforce_closed_world_fks(
        pool,
        managed,
        desired=raw_desired,
        skip_live_check=(not live.tables and not scope.ignore_tables),
    )
    canon_desired = await canonicalize_snapshot_with_pg(
        pool, raw_desired, installed_extensions=frozenset(live.extensions)
    )
    exts = tuple(sorted(set(live.extensions) | set(canon_desired.extensions)))
    if scope.manage_objects:
        ops = diff_snapshots(live, raw_desired, canonical_desired=canon_desired)
        after_snap = replace(canon_desired, extensions=exts)
    else:
        ops = diff_snapshots(
            replace(live, functions=(), views=(), triggers=()),
            replace(raw_desired, functions=(), views=(), triggers=()),
            canonical_desired=replace(canon_desired, functions=(), views=(), triggers=()),
        )
        merged_fns = {f.key: f for f in (*live.functions, *canon_desired.functions)}
        after_snap = replace(
            canon_desired,
            extensions=exts,
            functions=tuple(sorted(merged_fns.values(), key=lambda f: f.key)),
            views=live.views,
            triggers=live.triggers,
        )
    return compile_plan(
        ops,
        schema=scope.target_schema,
        title=title,
        online=online,
        target_snapshot=after_snap,
        current_snapshot=live,
    )
