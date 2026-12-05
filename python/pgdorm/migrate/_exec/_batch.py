"""Round-trip-lean execution: pipeline consecutive migration steps and batch ledger writes."""

from collections.abc import Sequence
from datetime import datetime
from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery, ddl_as_query
from pgdorm.enums import ExtractField
from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationEventTypeEnum,
    MigrationStatusEnum,
    MigrationStep,
    PythonAction,
    QueryAction,
)
from pgdorm.migrate._exec._schema import (
    HazardLevelType,
    LockModeType,
    MigrationEventRecord,
    MigrationEventType,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.model import Expr
from pgdorm.query import (
    Executable,
    InsertFromSelect,
    cast,
    extract,
    func,
    insert,
    lit,
    select_expr,
)
from pgdorm.runtime import Transaction


async def run_steps_committed(
    tx: Transaction,
    steps: Sequence[MigrationStep],
    *,
    ddl_lock_key: str,
    ledger: Sequence[Executable[object]] = (),
) -> None:
    """Run `steps` in `tx` and commit, sharing one pipeline between consecutive SQL steps.

    The DDL advisory lock, every DDL/query step, the `ledger` rows and `COMMIT` ride a single
    Sync; a Python action flushes the statements queued before it and runs against the open
    transaction.
    """
    lock = select_expr(func("pg_advisory_xact_lock", func("hashtext", ddl_lock_key)))
    batch: list[RustCompiledQuery] = [tx._compile(lock)]
    for step in steps:
        match step.action:
            case DdlAction(ddl=ddl):
                batch.append(ddl_as_query(ddl))
            case QueryAction(query=query):
                batch.append(query)
            case PythonAction(fn=fn):
                await tx._rust.execute_pipeline(batch, commit=False)
                batch = []
                await fn(tx)
            case _:
                assert_never(step.action)
    batch.extend(tx._compile(row) for row in ledger)
    await tx._rust.execute_pipeline(batch, commit=True)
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
