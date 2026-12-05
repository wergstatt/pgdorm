"""Round-trip-lean execution: pipeline consecutive migration steps and batch ledger writes."""

from collections.abc import Sequence
from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery, ddl_as_query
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
from pgdorm.query import func, insert, select_expr
from pgdorm.runtime import Pool, Transaction


async def run_steps_committed(
    tx: Transaction, steps: Sequence[MigrationStep], *, ddl_lock_key: str
) -> None:
    """Run `steps` in `tx` and commit, sharing one pipeline between consecutive SQL steps.

    The DDL advisory lock, every DDL/query step, and `COMMIT` ride a single Sync; a Python
    action flushes the statements queued before it and runs against the open transaction.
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
    await tx._rust.execute_pipeline(batch, commit=True)
    tx._committed = True


async def record_group_applied(
    pool: Pool,
    *,
    migration_id: int,
    group: Sequence[tuple[int, MigrationStep]],
    duration_ms: int,
) -> None:
    """Write every applied step row and its STEP_OK event in one pipelined round trip."""
    async with pool.pipeline() as pipe:
        for idx, step in group:
            pipe.add(
                insert(MigrationStepRecord).values(
                    MigrationStepRecord(
                        migration_id=migration_id,
                        step_index=idx,
                        op_kind=step.op_kind,
                        target_table=step.target_table,
                        sql_text=step.sql,
                        lock_mode_type_id=LockModeType(step.lock_mode),
                        hazard_level_type_id=HazardLevelType(step.hazard_level),
                        transactional=True,
                        migration_status_type_id=MigrationStatusType(MigrationStatusEnum.APPLIED),
                        duration_ms=duration_ms,
                    )
                )
            )
            pipe.add(
                insert(MigrationEventRecord).values(
                    MigrationEventRecord(
                        migration_id=migration_id,
                        migration_event_type_id=MigrationEventType(MigrationEventTypeEnum.STEP_OK),
                        step_index=idx,
                        duration_ms=duration_ms,
                        detail=step.description,
                    )
                )
            )
