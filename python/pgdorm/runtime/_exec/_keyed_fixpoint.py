"""Keyed fixpoint iteration (`tx.iterate_keyed(...)`) helper."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pgdorm.enums import OnCommit, PoolMode
from pgdorm.model import QueryBuildError, Table, TableInfo
from pgdorm.query import (
    CompiledQuery,
    Executable,
    KeyedSeed,
    KeyedStepInput,
    PreparedQuery,
    count,
    select,
)
from pgdorm.query._internal import KeyedFixpointPlan, build_keyed_fixpoint_plan
from pgdorm.runtime._exec._compile_wire import compiled_to_wire, ddl_to_wire
from pgdorm.runtime._exec._ddl_ops import ensure_temp_table_initialized
from pgdorm.runtime._exec._runner import active_runner
from pgdorm.runtime._primitives import (
    KeyedFixpointResult,
    PgConnection,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    hydrate_rows,
)


class _FixpointTx(Protocol):
    _engine: PoolEngine
    _pool_mode: PoolMode
    _tx_temp_tables: set[str]
    _pending_temp_tables: set[str]

    @property
    def _begun(self) -> bool: ...

    @property
    def _conn(self) -> PgConnection: ...

    @property
    def _local_settings(self) -> Sequence[tuple[str, str]]: ...

    def _build_begin_prefix(self) -> list[WireStmt]: ...

    def _compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery: ...

    def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> Awaitable[list[WireStmtResult]]: ...

    def _guarded[T](
        self,
        work: Awaitable[T],
        *,
        enforce_deadline: bool = True,
        commit: bool = False,
    ) -> Awaitable[T]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _KeyedOp:
    stmt: Executable[object] | None
    compiled: CompiledQuery | None
    wire: WireStmt


async def _exec_fixpoint_round(
    tx: _FixpointTx,
    ops: list[_KeyedOp],
) -> list[WireStmtResult]:
    prefix: Sequence[WireStmt] = () if tx._begun else tx._build_begin_prefix()
    return await tx._guarded(
        active_runner().run_pipeline_in_tx(
            tx._conn,
            tx._engine,
            ops,
            prefix=prefix,
            commit=False,
            local_settings=tx._local_settings,
        )
    )


async def _run_keyed_rounds[T: Table](
    tx: _FixpointTx,
    state_table: type[T],
    plan: KeyedFixpointPlan,
    max_rounds: int,
    *,
    first_prefix_ops: list[_KeyedOp] | None = None,
    on_first_round: Callable[[], None] | None = None,
) -> KeyedFixpointResult[T]:
    step_compiled = [tx._compile(s) for s in plan.step_stmts]
    step_wires = [compiled_to_wire(c, engine=tx._engine) for c in step_compiled]
    step_ops = [
        _KeyedOp(stmt=s, compiled=c, wire=w)
        for s, c, w in zip(plan.step_stmts, step_compiled, step_wires, strict=True)
    ]
    pre_ops = first_prefix_ops or []
    total_updates = 0
    for round_num in range(1, max_rounds + 1):
        round_pre = pre_ops if round_num == 1 else []
        all_res = await _exec_fixpoint_round(tx, [*round_pre, *step_ops])
        results = all_res[len(round_pre) :]
        if round_num == 1 and on_first_round is not None:
            on_first_round()
        delta = sum(results[i].rows_affected for i in plan.tracked_indices)
        total_updates += delta
        if delta == 0:
            cnt_wire = compiled_to_wire(
                tx._compile(select(state_table).columns(count())), engine=tx._engine
            )
            cnt_res = (await tx._ensure_begun_and_exec([cnt_wire]))[0]
            raw_cnt = extract_scalar_row(hydrate_rows(cnt_res.rows, cnt_res.columns)[0])
            row_count = int(str(raw_cnt))
            return KeyedFixpointResult(
                table=state_table,
                rounds=round_num,
                total_updates=total_updates,
                row_count=row_count,
            )
    raise QueryBuildError(
        f"iterate_keyed() on {state_table.__name__} did not converge within max_rounds={max_rounds}"
    )


async def run_iterate_keyed[T: Table](
    tx: _FixpointTx,
    state_table: type[T],
    *,
    seed: KeyedSeed = None,
    step: KeyedStepInput[T],
    max_rounds: int = 64,
) -> KeyedFixpointResult[T]:
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1:
        raise QueryBuildError(
            f"iterate_keyed() max_rounds must be a positive int, got {max_rounds!r}"
        )
    meta = TableInfo.try_of(state_table) if isinstance(state_table, type) else None
    key = f"{meta.schema or 'pg_temp'}.{meta.table}" if meta is not None and meta.table else ""
    already_in_tx = bool(key and key in tx._tx_temp_tables)
    create_ddl = (
        not already_in_tx
        and isinstance(state_table, type)
        and issubclass(state_table, Table)
        and ensure_temp_table_initialized(tx._conn, state_table)
    )
    plan = build_keyed_fixpoint_plan(
        state_table,
        seed=seed,
        step=step,
        create_ddl=create_ddl,
        reset_existing=(not create_ddl and seed is not None),
        pool_mode=tx._pool_mode,
    )

    def _mark_created() -> None:
        tx._tx_temp_tables.add(key)
        if create_ddl and meta is not None and meta.temp_mode is OnCommit.DELETE_ROWS:
            tx._pending_temp_tables.add(key)

    prep_ops: list[_KeyedOp] = [
        _KeyedOp(stmt=None, compiled=None, wire=ddl_to_wire(d)) for d in plan.ddl
    ]
    if plan.reset_stmt is not None:
        rc = tx._compile(plan.reset_stmt)
        prep_ops.append(
            _KeyedOp(stmt=None, compiled=rc, wire=compiled_to_wire(rc, engine=tx._engine))
        )
    if plan.seed_stmt is not None:
        sc = tx._compile(plan.seed_stmt)
        prep_ops.append(
            _KeyedOp(stmt=plan.seed_stmt, compiled=sc, wire=compiled_to_wire(sc, engine=tx._engine))
        )
    return await _run_keyed_rounds(
        tx,
        state_table,
        plan,
        max_rounds,
        first_prefix_ops=prep_ops,
        on_first_round=_mark_created,
    )
