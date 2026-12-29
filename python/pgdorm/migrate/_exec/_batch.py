"""Batch grouping, pipelined flushing, concurrent role race recovery, and step execution."""

from collections.abc import Awaitable, Sequence
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationError,
    MigrationPlan,
    MigrationStep,
    PythonAction,
    QueryAction,
)
from pgdorm.migrate._exec._partition_index import (
    check_or_clean_concurrent_index,
    execute_online_partitioned_index,
)
from pgdorm.migrate._plan import PlanOp, normalize_migration_ops
from pgdorm.query import CompiledQuery, Executable
from pgdorm.runtime import Pool, PostgresError, Transaction


class _AsyncCtx(Protocol):
    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> object: ...


class _EnqueuePipeline(_AsyncCtx, Protocol):
    def _enqueue(
        self, stmt: Executable[object] | None, compiled: CompiledQuery, *, with_handle: bool = True
    ) -> object: ...


@runtime_checkable
class _HasSavepoint(Protocol):
    def savepoint(self) -> _AsyncCtx: ...


@runtime_checkable
class _HasExecuteDdl(Protocol):
    def _execute_ddl(self, ddl: object) -> Awaitable[object]: ...


@runtime_checkable
class _HasPipeline(Protocol):
    def pipeline(self) -> _EnqueuePipeline: ...


def is_duplicate_role_error(exc: Exception) -> bool:
    """Return True when `exc` is PG `42710` duplicate_object or `pg_authid` 23505 race."""
    if isinstance(exc, PostgresError) and exc.sqlstate == "42710":
        return True
    if isinstance(exc, PostgresError) and exc.sqlstate == "23505":
        return (
            exc.constraint_name == "pg_authid_rolname_index"
            or "pg_authid_rolname_index" in f"{exc.message} {exc}"
        )
    return False


async def run_idempotent_create_role(pool: object, ddl: object) -> None:
    """Execute a `CREATE ROLE` DDL statement, tolerating concurrent creation races."""
    try:
        if isinstance(pool, _HasSavepoint):
            async with pool.savepoint():
                await _exec_ddl_on(pool, ddl)
        else:
            await _exec_ddl_on(pool, ddl)
    except Exception as exc:
        if is_duplicate_role_error(exc):
            return
        raise


_STRUCTURAL_BARRIERS: frozenset[str] = frozenset(
    {
        "rename_table",
        "rename_column",
        "alter_column_type",
        "drop_table",
        "drop_schema",
    }
)


_CIC_DEPENDENT_KINDS: frozenset[str] = frozenset(
    {"add_unique", "add_primary_key", "drop_index", "rename_index", "reindex_index"}
)
_CIC_TABLE_MUT_KINDS: frozenset[str] = frozenset(
    {"rename_column", "rename_table", "drop_column", "drop_table", "alter_column_type"}
)


def _hoist_transactional_before_cic(steps: Sequence[MigrationStep]) -> list[MigrationStep]:
    """Keep transactional DDL atomic before non-dependent CREATE INDEX CONCURRENTLY steps."""
    cic_tables = {
        s.target_table.split(".", 1)[-1]
        for s in steps
        if not s.transactional and s.op_kind == "create_index" and s.target_table
    }
    if not cic_tables or any(s.op_kind in _CIC_DEPENDENT_KINDS for s in steps):
        return list(steps)
    if any(
        s.op_kind in _CIC_TABLE_MUT_KINDS
        and s.target_table
        and s.target_table.split(".", 1)[-1] in cic_tables
        for s in steps
    ):
        return list(steps)
    return [s for s in steps if s.transactional] + [s for s in steps if not s.transactional]


def _flush_tx_group(
    groups: list[tuple[bool, list[tuple[int, MigrationStep]]]],
    current_tx: list[tuple[int, MigrationStep]],
) -> None:
    if current_tx:
        groups.append((True, list(current_tx)))
        current_tx.clear()


def _group_steps(
    steps: Sequence[MigrationStep],
) -> list[tuple[bool, list[tuple[int, MigrationStep]]]]:
    """Partition steps into transactional batches and standalone non-transactional groups."""
    groups: list[tuple[bool, list[tuple[int, MigrationStep]]]] = []
    current_tx: list[tuple[int, MigrationStep]] = []
    for idx, step in enumerate(steps):
        if not step.transactional:
            _flush_tx_group(groups, current_tx)
            groups.append((False, [(idx, step)]))
        elif step.separate_tx:
            _flush_tx_group(groups, current_tx)
            groups.append((True, [(idx, step)]))
        elif step.op_kind in _STRUCTURAL_BARRIERS:
            _flush_tx_group(groups, current_tx)
            current_tx.append((idx, step))
        else:
            current_tx.append((idx, step))
    _flush_tx_group(groups, current_tx)
    return groups


async def _exec_ddl_on(conn: object, ddl: object) -> None:
    if isinstance(conn, _HasExecuteDdl):
        await conn._execute_ddl(ddl)
        return
    # coverage-boundary: internal caller always passes Pool or Transaction
    raise TypeError(  # pragma: no cover
        f"Connection object {type(conn).__name__} does not support DDL execution"
    )


async def _exec_ddl_action(
    conn: object,
    step: MigrationStep,
    action: DdlAction,
    *,
    known_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    if action.partitioned_index is not None:
        await execute_online_partitioned_index(conn, step)
        return
    if action.concurrent_index is not None and isinstance(conn, Pool):
        idx_sch, idx_name = action.concurrent_index
        if (known_indexes is None or (idx_sch, idx_name) in known_indexes) and (
            await check_or_clean_concurrent_index(conn, idx_sch, idx_name)
        ):
            return
    if step.op_kind == "create_role":
        await run_idempotent_create_role(conn, action.ddl)
    else:
        await _exec_ddl_on(conn, action.ddl)


async def _exec_query_action(conn: object, action: QueryAction) -> None:
    if isinstance(conn, _HasPipeline):
        async with conn.pipeline() as pipe:
            pipe._enqueue(None, action.query, with_handle=False)
        return
    # coverage-boundary: internal caller always passes Pool or Transaction
    raise TypeError(  # pragma: no cover
        f"Connection object {type(conn).__name__} does not support query execution"
    )


async def execute_step(
    conn: object,
    step: MigrationStep,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Execute a single compiled `MigrationStep` against a `Pool` or `Transaction`."""
    action = step.action
    if isinstance(action, DdlAction):
        await _exec_ddl_action(conn, step, action, known_indexes=known_invalid_indexes)
    elif isinstance(action, QueryAction):
        await _exec_query_action(conn, action)
    else:
        assert isinstance(action, PythonAction)
        if not step.transactional and not isinstance(conn, Pool):
            raise MigrationError(
                "Non-atomic RunPython(atomic=False) requires a Pool, not a Transaction"
            )
        await action.fn(conn)


def _can_pipeline_ddl_steps(steps: Sequence[MigrationStep]) -> bool:
    if len(steps) < 2:
        return False
    for step in steps:
        if not step.transactional or step.separate_tx:
            return False
        if isinstance(step.action, DdlAction):
            if step.op_kind == "create_role" or step.action.partitioned_index is not None:
                return False
        elif not isinstance(step.action, QueryAction):
            return False
    return True


async def apply_ddl(
    pool: Pool | Transaction,
    *ops: PlanOp,
    schema: str | None = None,
    online: bool = False,
) -> MigrationPlan:
    """Compile and immediately execute one or more typed `MigrationOp`s against `pool`."""
    from pgdorm.migrate._plan import compile_plan  # noqa: PLC0415

    norm_ops = normalize_migration_ops(ops)
    raw_schema = str(schema or pool.search_path or "public")
    eff_schema = raw_schema.split(",", 1)[0].strip()
    plan = compile_plan(norm_ops, schema=eff_schema, title="apply_ddl", online=online)
    if isinstance(pool, Pool) and _can_pipeline_ddl_steps(plan.steps):
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            for step in plan.steps:
                if isinstance(step.action, DdlAction):
                    cq = CompiledQuery(
                        sql=step.action.ddl.sql, params=(), op_tag="ddl", cacheable=False
                    )
                    pipe._enqueue(None, cq, with_handle=False)
                else:
                    assert isinstance(step.action, QueryAction)
                    pipe._enqueue(None, step.action.query, with_handle=False)
        return plan
    for step in plan.steps:
        await execute_step(pool, step)
    return plan
