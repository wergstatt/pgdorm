"""Keyed fixpoint iteration (`tx.iterate_keyed(...)`) helper."""

from collections.abc import Awaitable, Callable
from typing import Protocol

from pgdorm.enums import OnCommit, PoolMode
from pgdorm.model import QueryBuildError, Table
from pgdorm.query import CompiledQuery, count, select
from pgdorm.query._internal import KeyedFixpointPlan, build_keyed_fixpoint_plan
from pgdorm.runtime._exec._compile_wire import compiled_to_wire, ddl_to_wire
from pgdorm.runtime._exec._ddl_ops import ensure_temp_table_initialized
from pgdorm.runtime._exec._probe_wire import is_sql_cov_active
from pgdorm.runtime._primitives import (
    KeyedFixpointResult,
    PgConnection,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    hydrate_rows,
)


class _FixpointTx(Protocol):
    _conn: PgConnection
    _pool_mode: PoolMode
    _tx_temp_tables: set[str]
    _pending_temp_tables: set[str]

    def _compile(self, stmt: object) -> CompiledQuery: ...

    def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> Awaitable[list[WireStmtResult]]: ...

    def _execute_compiled(
        self, compiled: CompiledQuery, *, stmt: object = None
    ) -> Awaitable[WireStmtResult]: ...


async def _run_keyed_rounds[T: Table](
    tx: _FixpointTx,
    state_table: type[T],
    plan: KeyedFixpointPlan,
    max_rounds: int,
    *,
    first_prefix: list[WireStmt] | None = None,
) -> KeyedFixpointResult[T]:
    step_compiled = [tx._compile(s) for s in plan.step_stmts]
    step_wires = [compiled_to_wire(c) for c in step_compiled]
    total_updates = 0
    for round_num in range(1, max_rounds + 1):
        if is_sql_cov_active():
            results = [
                await tx._execute_compiled(c, stmt=s)
                for s, c in zip(plan.step_stmts, step_compiled, strict=True)
            ]
        else:
            prefix = first_prefix if round_num == 1 and first_prefix else []
            all_res = await tx._ensure_begun_and_exec([*prefix, *step_wires])
            results = all_res[len(prefix) :]
        delta = sum(results[i].rows_affected for i in plan.tracked_indices)
        total_updates += delta
        if delta == 0:
            cnt_wire = compiled_to_wire(tx._compile(select(state_table).columns(count())))
            cnt_res = (await tx._ensure_begun_and_exec([cnt_wire]))[0]
            raw_cnt = extract_scalar_row(hydrate_rows(cnt_res.raw_rows, cnt_res.columns)[0])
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
    seed: object = None,
    step: Callable[[type[T]], object] | object,
    max_rounds: int = 64,
) -> KeyedFixpointResult[T]:
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1:
        raise QueryBuildError(
            f"iterate_keyed() max_rounds must be a positive int, got {max_rounds!r}"
        )
    tname = getattr(state_table, "__pg_table__", None)
    tschema = getattr(state_table, "__pg_schema__", "pg_temp")
    key = f"{tschema}.{tname}" if isinstance(tname, str) else ""
    already_in_tx = bool(key and key in tx._tx_temp_tables)
    create_ddl = (
        not already_in_tx
        and isinstance(state_table, type)
        and issubclass(state_table, Table)
        and ensure_temp_table_initialized(tx._conn, state_table)
    )
    plan = build_keyed_fixpoint_plan(
        state_table,
        seed=seed,  # ty: ignore[invalid-argument-type]
        step=step,  # ty: ignore[invalid-argument-type]
        create_ddl=create_ddl,
        reset_existing=(not create_ddl and seed is not None),
        pool_mode=tx._pool_mode,
    )
    tx._tx_temp_tables.add(key)
    if create_ddl and getattr(state_table, "__pg_temp_mode__", None) is OnCommit.DELETE_ROWS:
        tx._pending_temp_tables.add(key)

    prep_wires: list[WireStmt] = [ddl_to_wire(d) for d in plan.ddl]
    if plan.reset_stmt is not None:
        prep_wires.append(compiled_to_wire(tx._compile(plan.reset_stmt)))
    if is_sql_cov_active():
        if prep_wires:
            await tx._ensure_begun_and_exec(prep_wires)
        if plan.seed_stmt is not None:
            await tx._execute_compiled(tx._compile(plan.seed_stmt), stmt=plan.seed_stmt)
        return await _run_keyed_rounds(tx, state_table, plan, max_rounds)
    if plan.seed_stmt is not None:
        prep_wires.append(compiled_to_wire(tx._compile(plan.seed_stmt)))
    return await _run_keyed_rounds(tx, state_table, plan, max_rounds, first_prefix=prep_wires)
