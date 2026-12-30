"""Violating-row pre-checks and failed-validation cleanup for two-phase constraints."""

import logging
from collections.abc import Mapping, Sequence

from pgdorm.migrate._catalog import (
    ConstraintPrecheckSpec,
    MigrationError,
    MigrationPlan,
    MigrationStep,
)
from pgdorm.migrate._exec._ledger_models import (
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
)
from pgdorm.migrate._exec._ledger_queries import record_step_event
from pgdorm.migrate._exec._policy import LockPolicy, StepRecordEvent, step_sql_identity
from pgdorm.migrate.enums import MigrationEventTypeEnum, MigrationStatusEnum
from pgdorm.model import func
from pgdorm.query import CompiledQuery, select, select_expr, update
from pgdorm.query._internal import CompiledDdl, compile_constraint_precheck
from pgdorm.runtime import Pool, PostgresError, sqlstate_of

_LOG = logging.getLogger(__name__)
_VALIDATION_VIOLATION_SQLSTATES: frozenset[str] = frozenset({"23502", "23514", "23503"})
_SCHEMA_MUTATION_OPS: frozenset[str] = frozenset({"create_table", "add_column"})


def _format_precheck_message(plan: MigrationPlan, spec: ConstraintPrecheckSpec) -> str:
    target = f"{spec.schema}.{spec.table}"
    if spec.kind == "not_null":
        col = spec.columns[0]
        return (
            f"Migration {plan.version} ({plan.title}) stopped before altering '{target}': "
            f"column '{col}' contains NULL values that violate NOT NULL constraint "
            f"'{spec.constraint_name}'. Backfill NULL rows in '{target}.{col}' before "
            "re-running. Database state: no schema changes were applied for this constraint."
        )
    if spec.kind == "check":
        return (
            f"Migration {plan.version} ({plan.title}) stopped before altering '{target}': "
            f"existing rows violate CHECK constraint '{spec.constraint_name}' "
            f"({spec.check_expr_sql}). Backfill or fix violating rows in '{target}' before "
            "re-running. Database state: no schema changes were applied for this constraint."
        )
    cols = ", ".join(spec.columns)
    ref = f"{spec.ref_schema}.{spec.ref_table}" if spec.ref_schema else str(spec.ref_table)
    return (
        f"Migration {plan.version} ({plan.title}) stopped before altering '{target}': "
        f"column(s) ({cols}) contain orphan references missing from '{ref}' for FOREIGN KEY "
        f"'{spec.constraint_name}'. Backfill or remove orphan rows in '{target}' before "
        "re-running. Database state: no schema changes were applied for this constraint."
    )


async def _has_violating_row(pool: Pool, spec: ConstraintPrecheckSpec) -> bool:
    cq = compile_constraint_precheck(
        spec.kind,
        spec.schema,
        spec.table,
        columns=spec.columns,
        check_expr_sql=spec.check_expr_sql,
        ref_schema=spec.ref_schema,
        ref_table=spec.ref_table,
        ref_columns=spec.ref_columns,
    )
    async with pool.pipeline() as pipe:
        handle = pipe._enqueue(None, cq, with_handle=True)
    return bool(handle.all())


async def run_group_prechecks(
    pool: Pool,
    plan: MigrationPlan,
    rec_id: int,
    pending: Sequence[tuple[int, MigrationStep]],
) -> None:
    """Check for existing violating rows before adding NOT VALID constraints."""
    mutated_tables: set[str] = set()
    for step_idx, step in pending:
        if step.op_kind in _SCHEMA_MUTATION_OPS and step.target_table:
            mutated_tables.add(step.target_table)
            continue
        spec = step.precheck
        if spec is None:
            continue
        if step.target_table and step.target_table in mutated_tables:
            continue
        if await _has_violating_row(pool, spec):
            msg = _format_precheck_message(plan, spec)
            await record_step_event(
                pool,
                StepRecordEvent(
                    migration_record_id=rec_id,
                    step_index=step_idx,
                    step=step,
                    status=MigrationStatusEnum.FAILED,
                    duration_ms=0,
                    event_type=MigrationEventTypeEnum.STEP_FAIL,
                    error_detail=msg,
                ),
            )
            raise MigrationError(msg)


def track_added_constraints(
    steps: Sequence[tuple[int, MigrationStep]],
    added_constraints: dict[tuple[str, str, str], MigrationStep],
) -> None:
    """Record constraints created by `ADD ... NOT VALID` steps in this migration."""
    for _, step in steps:
        if step.adds_constraint is not None:
            added_constraints[step.adds_constraint] = step


async def _drop_added_constraint(
    pool: Pool,
    key: tuple[str, str, str],
    lock_policy: LockPolicy,
) -> None:
    sch, tbl, cname = key
    ddl = CompiledDdl.drop_constraint(sch, tbl, cname, if_exists=True)
    prelude = select_expr(
        func("set_config", "lock_timeout", lock_policy.lock_timeout, True),
        func("set_config", "statement_timeout", lock_policy.statement_timeout, True),
    ).allow_unprobeable(reason="constraint validation cleanup timeouts")
    cq = CompiledQuery(sql=ddl.sql, params=(), op_tag="ddl", cacheable=False)
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.add(prelude)
        pipe._enqueue(None, cq, with_handle=False)


async def _unmark_add_step(
    pool: Pool,
    plan: MigrationPlan,
    rec_id: int,
    add_step: MigrationStep,
    reason: str,
) -> None:
    rec_rows = await pool.all(
        select(MigrationRecord)
        .columns(MigrationRecord.migration_record_id)
        .where(
            MigrationRecord.target_schema == plan.schema,
            MigrationRecord.version == plan.version,
            MigrationRecord.migration_status_type_id.in_any(
                [MigrationStatusType.RUNNING, MigrationStatusType.FAILED]
            ),
        )
    )
    rec_ids = list({rec_id, *(r[0] for r in rec_rows)})
    await pool.execute(
        update(MigrationStepRecord)
        .set(
            migration_status_type_id=int(MigrationStatusEnum.FAILED),
            error_detail=reason,
        )
        .where(
            MigrationStepRecord.migration_record_id.in_any(rec_ids),
            MigrationStepRecord.op_kind == add_step.op_kind,
            MigrationStepRecord.sql_text == step_sql_identity(add_step),
            MigrationStepRecord.migration_status_type_id == MigrationStatusType.APPLIED,
        )
    )


async def maybe_cleanup_failed_validation(
    pool: Pool,
    plan: MigrationPlan,
    rec_id: int,
    pending: Sequence[tuple[int, MigrationStep]],
    exc: Exception,
    *,
    added_constraints: Mapping[tuple[str, str, str], MigrationStep],
    lock_policy: LockPolicy,
) -> None:
    """Drop a newly added NOT VALID constraint when its VALIDATE fails on violating rows."""
    sqlstate = sqlstate_of(exc)
    if sqlstate not in _VALIDATION_VIOLATION_SQLSTATES or len(pending) != 1:
        return
    _, step = pending[0]
    key = step.cleanup_constraint
    if key is None or key not in added_constraints:
        return
    sch, tbl, cname = key
    add_step = added_constraints[key]
    cleanup_reason = f"Rolled back after VALIDATE CONSTRAINT failed with [{sqlstate}]"
    try:
        await _drop_added_constraint(pool, key, lock_policy)
        await _unmark_add_step(pool, plan, rec_id, add_step, cleanup_reason)
    except (PostgresError, OSError, RuntimeError) as cleanup_exc:
        _LOG.warning("Failed to clean up constraint %s on %s.%s: %s", cname, sch, tbl, cleanup_exc)
        raise MigrationError(
            f"Migration {plan.version} ({plan.title}) failed validating constraint '{cname}' "
            f"on '{sch}.{tbl}' ([{sqlstate}]: {exc}). Database state: automatic cleanup failed "
            f"({cleanup_exc}); the NOT VALID constraint '{cname}' still remains on '{sch}.{tbl}'."
        ) from exc
    raise MigrationError(
        f"Migration {plan.version} ({plan.title}) failed validating constraint '{cname}' "
        f"on '{sch}.{tbl}' ([{sqlstate}]: {exc}). Database state: the newly added NOT VALID "
        f"constraint '{cname}' was dropped and its add step was marked unapplied so existing "
        "rows remain updatable. Backfill or fix violating rows and re-run the migration."
    ) from exc
