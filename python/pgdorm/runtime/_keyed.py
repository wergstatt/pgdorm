from dataclasses import dataclass

from pgdorm._pgdorm import RustTx
from pgdorm.enums import PoolMode
from pgdorm.model import QueryBuildError, Table
from pgdorm.query import KeyedFixpointPlan, count, select
from pgdorm.runtime._pipeline import Pipeline


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointResult[T: Table]:
    """Convergence summary returned by `Transaction.iterate_keyed()`."""

    table: type[T]
    rounds: int
    total_updates: int
    row_count: int


async def _run_keyed_init[T: Table](
    rust_tx: RustTx,
    plan: KeyedFixpointPlan[T],
    *,
    search_path: str | None,
    pool_mode: PoolMode,
) -> None:
    if not (plan.ddl or plan.reset_stmt is not None or plan.seed_stmt is not None):
        return
    init_pipe = Pipeline(rust_tx, search_path=search_path, pool_mode=pool_mode)
    for ddl_q in plan.ddl:
        init_pipe._add_compiled(ddl_q)
    if plan.reset_stmt is not None:
        init_pipe.add(plan.reset_stmt)
    if plan.seed_stmt is not None:
        init_pipe.add(plan.seed_stmt)
    await init_pipe.flush()


async def _count_state_rows[T: Table](
    rust_tx: RustTx,
    state_table: type[T],
    *,
    count_rows: bool,
    search_path: str | None,
    pool_mode: PoolMode,
) -> int:
    if not count_rows:
        return 0
    cnt_pipe = Pipeline(rust_tx, search_path=search_path, pool_mode=pool_mode)
    h_cnt = cnt_pipe.scalar(select(state_table).columns(count()))
    await cnt_pipe.flush()
    return h_cnt.one()


async def execute_keyed_fixpoint[T: Table](
    rust_tx: RustTx,
    plan: KeyedFixpointPlan[T],
    *,
    max_rounds: int = 64,
    count_rows: bool = True,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> KeyedFixpointResult[T]:
    """Execute a `KeyedFixpointPlan` in fused 1-RTT pipeline rounds until fixpoint."""
    if isinstance(max_rounds, bool) or max_rounds < 1:
        raise QueryBuildError(f"max_rounds must be a positive int, got {max_rounds!r}")

    await _run_keyed_init(rust_tx, plan, search_path=search_path, pool_mode=pool_mode)

    rounds = 0
    total_updates = 0
    while rounds < max_rounds:
        pipe = Pipeline(rust_tx, search_path=search_path, pool_mode=pool_mode)
        handles = [pipe.add(stmt) for stmt in plan.step_stmts]
        await pipe.flush()
        rounds += 1
        delta = sum(handles[idx].rows_affected for idx in plan.tracked_indices)
        total_updates += delta
        if delta == 0:
            row_count = await _count_state_rows(
                rust_tx,
                plan.state_table,
                count_rows=count_rows,
                search_path=search_path,
                pool_mode=pool_mode,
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
