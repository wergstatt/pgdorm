from dataclasses import dataclass

from pgdorm._pgdorm import RustTx
from pgdorm.enums import PoolMode
from pgdorm.model import QueryBuildError, Table
from pgdorm.query import KeyedFixpointPlan, count, select
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._exec._pipeline import Pipeline


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointResult[T: Table]:
    """Convergence summary returned by `Transaction.iterate_keyed()`."""

    table: type[T]
    rounds: int
    total_updates: int
    row_count: int


async def _run_keyed_round[T: Table](
    rust_tx: RustTx,
    plan: KeyedFixpointPlan[T],
    *,
    include_init: bool,
    search_path: str | None,
    pool_mode: PoolMode,
) -> int:
    pipe = Pipeline(rust_tx, search_path=search_path, pool_mode=pool_mode)
    if include_init:
        for ddl_q in plan.ddl:
            pipe._add_compiled(ddl_q)
        if plan.reset_stmt is not None:
            pipe._add_compiled(compile_statement(plan.reset_stmt, search_path=search_path))
        if plan.seed_stmt is not None:
            pipe.add(plan.seed_stmt)
    handles = [pipe.add(stmt) for stmt in plan.step_stmts]
    await pipe.flush()
    return sum(handles[idx].rows_affected for idx in plan.tracked_indices)


async def _count_state_rows[T: Table](
    rust_tx: RustTx,
    state_table: type[T],
    *,
    search_path: str | None,
) -> int:
    compiled = compile_statement(select(state_table).columns(count()), search_path=search_path)
    rows, _ = await rust_tx.execute_compiled(compiled)
    row = rows[0]
    assert isinstance(row, tuple) and isinstance(row[0], int)
    return row[0]


async def execute_keyed_fixpoint[T: Table](
    rust_tx: RustTx,
    plan: KeyedFixpointPlan[T],
    *,
    max_rounds: int = 64,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> KeyedFixpointResult[T]:
    """Execute a `KeyedFixpointPlan` in fused 1-RTT pipeline rounds until fixpoint."""
    if isinstance(max_rounds, bool) or max_rounds < 1:
        raise QueryBuildError(f"max_rounds must be a positive int, got {max_rounds!r}")

    has_init = bool(plan.ddl or plan.reset_stmt is not None or plan.seed_stmt is not None)
    rounds = 0
    total_updates = 0
    while rounds < max_rounds:
        # Fuse DDL/reset/seed directly with round 1 to save 1 RTT with zero extra statements.
        delta = await _run_keyed_round(
            rust_tx,
            plan,
            include_init=(has_init and rounds == 0),
            search_path=search_path,
            pool_mode=pool_mode,
        )
        rounds += 1
        total_updates += delta
        if delta == 0:
            row_count = await _count_state_rows(
                rust_tx,
                plan.state_table,
                search_path=search_path,
            )
            return KeyedFixpointResult(
                table=plan.state_table,
                rounds=rounds,
                total_updates=total_updates,
                row_count=row_count,
            )

    raise QueryBuildError(
        f"Keyed fixpoint on {plan.state_table.__name__} did not converge "
        f"within max_rounds={max_rounds}"
    )
