"""Round-trip-lean execution: pipeline consecutive migration steps and batch ledger writes."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import assert_never
from typing import cast as typing_cast

from pgdorm._pgdorm import PostgresError, RustCompiledDdl, RustCompiledQuery, ddl_as_query
from pgdorm.enums import ExtractField
from pgdorm.migrate._catalog import (
    CrossBoundaryFk,
    DdlAction,
    LockPolicy,
    MigrationError,
    MigrationEventTypeEnum,
    MigrationStatusEnum,
    MigrationStep,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    enforce_closed_world_fks,
    introspect_schema,
    introspect_schemas,
    merge_extension_specs,
    raise_if_fk_violations,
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
from pgdorm.model import (
    EXTENSION_SCHEMA,
    AnyTable,
    Expr,
    Extension,
    FrozenRegistry,
    Registry,
    Role,
    required_extension_specs,
)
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
    select,
    select_expr,
    unnest,
)
from pgdorm.runtime import Pool, Transaction


def type_tables(tables: Sequence[AnyTable]) -> tuple[AnyTable, ...]:
    return tuple(
        t
        for t in tables
        if t.__pg_is_type_table__ and not t.__pg_abstract__ and not t.__pg_read_only__
    )


_DUPLICATE_OBJECT_SQLSTATE = "42710"


def _schema_lock_query(target_schema: str, lock_schemas: Sequence[str]) -> Select[ResultRow]:
    return select_expr(
        *(
            func("pg_advisory_xact_lock", func("hashtext", f"pgdorm_ddl:{s}"))
            for s in sorted({target_schema, *lock_schemas})
        )
    )


async def _flush_batch(
    tx: Transaction,
    batch: list[RustCompiledQuery],
    batch_owners: list[tuple[int, MigrationStep] | None],
) -> None:
    if batch:
        await tx._rust.execute_pipeline(batch, commit=False)
        batch.clear()
        batch_owners.clear()


async def _run_create_role_savepoint(tx: Transaction, ddl: RustCompiledDdl) -> None:
    try:
        async with tx.savepoint():
            await tx._execute_ddl(ddl)
    except PostgresError as exc:
        if exc.sqlstate != _DUPLICATE_OBJECT_SQLSTATE:
            raise


def _attribute_failure(
    exc: BaseException,
    *,
    batch_owners: Sequence[tuple[int, MigrationStep] | None],
    active_step: tuple[int, MigrationStep] | None,
    fallback: tuple[int, MigrationStep],
) -> tuple[int, MigrationStep]:
    if active_step is not None:
        return active_step
    if (
        isinstance(exc, PostgresError)
        and exc.stmt_index is not None
        and 0 <= exc.stmt_index < len(batch_owners)
        and (owner := batch_owners[exc.stmt_index]) is not None
    ):
        return owner
    return fallback


async def _commit_batch(
    tx: Transaction,
    batch: list[RustCompiledQuery],
    batch_owners: list[tuple[int, MigrationStep] | None],
    ledger: Sequence[Executable[object]],
    pre_commit: Callable[[Transaction], Awaitable[None]] | None,
) -> None:
    batch.extend(tx._compile(row) for row in ledger)
    batch_owners.extend(None for _ in ledger)
    if pre_commit is not None:
        await _flush_batch(tx, batch, batch_owners)
        await pre_commit(tx)
        await tx._rust.commit()
    else:
        await tx._rust.execute_pipeline(batch, commit=True)


async def _run_python_in_tx(tx: Transaction, action: PythonAction) -> None:
    if not action.atomic:  # pragma: no cover - non-atomic steps never enter tx groups
        raise MigrationError("Non-atomic RunPython cannot run inside a tx batch")
    # typing-boundary: atomic=True dispatches Transaction to PythonMigrationFn
    tx_fn = typing_cast(Callable[[Transaction], Awaitable[None]], action.fn)
    await tx_fn(tx)


async def run_steps_committed(
    tx: Transaction,
    group: Sequence[tuple[int, MigrationStep]],
    *,
    target_schema: str,
    lock_schemas: Sequence[str] = (),
    ledger: Sequence[Executable[object]] = (),
    pre_commit: Callable[[Transaction], Awaitable[None]] | None = None,
    failed_step_ref: list[tuple[int, MigrationStep]],
) -> None:
    """Run `group` in `tx` and commit, sharing one pipeline between consecutive SQL steps."""
    batch: list[RustCompiledQuery] = [tx._compile(_schema_lock_query(target_schema, lock_schemas))]
    batch_owners: list[tuple[int, MigrationStep] | None] = [None]
    active_step: tuple[int, MigrationStep] | None = None
    try:
        for orig_idx, step in group:
            match step.action:
                case DdlAction(ddl=ddl):
                    if step.op_kind == "create_role":
                        await _flush_batch(tx, batch, batch_owners)
                        active_step = (orig_idx, step)
                        await _run_create_role_savepoint(tx, ddl)
                        active_step = None
                    else:
                        batch.append(ddl_as_query(ddl))
                        batch_owners.append((orig_idx, step))
                case QueryAction(query=query):
                    batch.append(query)
                    batch_owners.append((orig_idx, step))
                case PythonAction() as py_action:
                    await _flush_batch(tx, batch, batch_owners)
                    active_step = (orig_idx, step)
                    await _run_python_in_tx(tx, py_action)
                    active_step = None
                case _:
                    assert_never(step.action)
        await _commit_batch(tx, batch, batch_owners, ledger, pre_commit)
    except BaseException as exc:
        failed_step_ref[0] = _attribute_failure(
            exc, batch_owners=batch_owners, active_step=active_step, fallback=group[0]
        )
        raise
    tx._committed = True


def _elapsed_ms() -> Expr[int]:
    """Milliseconds since this transaction began, measured by the server right before COMMIT."""
    elapsed = func("clock_timestamp", returns=datetime) - func("now", returns=datetime)
    return cast(extract(ExtractField.EPOCH, elapsed) * 1000, "int4", returns=int)


def group_ledger_rows(
    migration_record_id: int,
    group: Sequence[tuple[int, MigrationStep]],
    *,
    event_type: MigrationEventTypeEnum = MigrationEventTypeEnum.STEP_OK,
    zero_duration: bool = False,
) -> tuple[InsertFromSelect[MigrationStepRecord], InsertFromSelect[MigrationEventRecord]]:
    """Batch step rows and events into 2 constant-shape UNNEST inserts."""
    duration = lit(0) if zero_duration else _elapsed_ms()
    step_u = unnest(
        step_index=[idx for idx, _ in group],
        op_kind=[step.op_kind for _, step in group],
        target_table=[step.target_table for _, step in group],
        sql_text=[step.sql for _, step in group],
        lock_mode=[int(LockModeType(step.lock_mode)) for _, step in group],
        hazard=[int(HazardLevelType(step.hazard_level)) for _, step in group],
        transactional=[step.transactional for _, step in group],
    )
    event_u = unnest(
        step_index=[idx for idx, _ in group],
        detail=[step.description for _, step in group],
    )
    steps_ins = insert(MigrationStepRecord).from_select(
        select(step_u).columns(
            lit(migration_record_id),
            step_u.step_index,
            step_u.op_kind,
            step_u.target_table,
            step_u.sql_text,
            step_u.lock_mode,
            step_u.hazard,
            step_u.transactional,
            lit(MigrationStatusType(MigrationStatusEnum.APPLIED)),
            duration,
        ),
        columns=[
            MigrationStepRecord.migration_record_id,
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
    events_ins = insert(MigrationEventRecord).from_select(
        select(event_u).columns(
            lit(migration_record_id),
            lit(MigrationEventType(event_type)),
            event_u.step_index,
            duration,
            event_u.detail,
        ),
        columns=[
            MigrationEventRecord.migration_record_id,
            MigrationEventRecord.migration_event_type_id,
            MigrationEventRecord.step_index,
            MigrationEventRecord.duration_ms,
            MigrationEventRecord.detail,
        ],
    )
    return steps_ins, events_ins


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
    roles: Sequence[str] = (),
) -> SchemaSnapshot:
    eff_schemas = tuple(dict.fromkeys(schemas)) if schemas else _app_schemas(tables, target_schema)
    if len(eff_schemas) > 1:
        return await introspect_schemas(
            conn,
            eff_schemas,
            default_schema=target_schema,
            ignore_tables=ignore_tables,
            type_tables=tts,
            roles=roles,
        )
    sch = eff_schemas[0]
    return await introspect_schema(
        conn, sch, ignore_tables=ignore_tables, type_tables=tts, roles=roles
    )


_DEFAULT_LOCK_POLICY = LockPolicy()


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPolicy:
    """Shared execution, lock, and hazard policy for migration runners."""

    schemas: Sequence[str] | None = None
    online: bool = True
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False
    verify_checksums: bool = True
    allow_newer_migrations: bool = False
    ignore_tables: frozenset[str] = frozenset()


def unpack_schema_source(
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
) -> tuple[tuple[AnyTable, ...], tuple[Role, ...], tuple[Extension, ...]]:
    if isinstance(tables, (Registry, FrozenRegistry)):
        return tables.tables, tables.roles, tables.extensions
    return tuple(tables), (), ()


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
    roles: tuple[Role, ...] = ()
    extensions: tuple[Extension, ...] = ()
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None

    @property
    def type_tables(self) -> tuple[AnyTable, ...]:
        return type_tables(self.tables)

    @property
    def role_names(self) -> tuple[str, ...]:
        return tuple(r.name for r in self.roles)


def preserve_live_rls(target: SchemaSnapshot, live: SchemaSnapshot) -> SchemaSnapshot:
    """Carry live imperative RLS/policy state onto non-declarative tables in a model snapshot."""
    updated = {
        k: replace(
            tbl,
            rls_enabled=live_t.rls_enabled,
            rls_forced=live_t.rls_forced,
            policies=live_t.policies,
        )
        if not (tbl.rls_enabled or tbl.rls_forced or tbl.policies)
        and (live_t := live.tables.get(k)) is not None
        and live_t.partition_by == tbl.partition_by
        and (live_t.rls_enabled or live_t.rls_forced or live_t.policies)
        else tbl
        for k, tbl in target.tables.items()
    }
    return replace(target, tables=updated)


def snapshot_invalid_index_keys(live: SchemaSnapshot) -> frozenset[tuple[str, str]]:
    """Return `(schema_name, index_name)` pairs for invalid indexes in `live`."""
    return frozenset(
        (tbl.schema or live.schema, idx.name)
        for tbl in live.tables.values()
        for idx in tbl.indexes
        if not idx.valid
    )


async def plan_with_snapshot(
    pool: Pool,
    scope: ManagedScope,
    *,
    title: str,
    online: bool,
    before_snapshot: SchemaSnapshot | None = None,
    live_violations: Sequence[CrossBoundaryFk] | None = None,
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
            roles=scope.role_names,
        )
    )
    raw_desired = snapshot_from_tables(
        *scope.tables,
        schema=scope.target_schema,
        roles=scope.roles,
        extensions=scope.extensions,
    )
    if live_violations is not None:
        raise_if_fk_violations(managed, desired=raw_desired, live_violations=live_violations)
    else:
        await enforce_closed_world_fks(
            pool,
            managed,
            desired=raw_desired,
            skip_live_check=(not live.tables and not scope.ignore_tables),
        )
    known_existing = (
        (
            frozenset(live.schemas or ((live.schema,) if live.tables else ())),
            frozenset((t.schema or live.schema, t.name) for t in live.tables.values()),
        )
        if not scope.ignore_tables
        else None
    )
    canon_desired = await canonicalize_snapshot_with_pg(
        pool,
        raw_desired,
        installed_extensions=frozenset(live.extensions),
        known_existing=known_existing,
    )
    all_exts = merge_extension_specs(required_extension_specs(scope.tables), scope.extensions)
    ext_schemas = {e.name: e.schema for e in all_exts if e.schema != EXTENSION_SCHEMA}
    exts = tuple(sorted(set(live.extensions) | set(canon_desired.extensions)))
    ops = diff_snapshots(
        live,
        raw_desired,
        canonical_desired=canon_desired,
        extension_schemas=ext_schemas,
    )
    after_snap = replace(canon_desired, extensions=exts)
    return compile_plan(
        ops,
        schema=scope.target_schema,
        title=title,
        online=online,
        target_snapshot=after_snap,
        current_snapshot=live,
    )
