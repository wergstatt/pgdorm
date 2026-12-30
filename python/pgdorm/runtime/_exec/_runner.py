"""Single-dispatch execution runners decoupling normal execution from SQL branch coverage."""

from collections.abc import Awaitable, Sequence
from typing import Protocol

from pgdorm.query import CompiledQuery, Executable
from pgdorm.query._internal import hydration_target
from pgdorm.runtime._exec._compile_wire import (
    COMMIT_WIRE_STMT,
    TxEnvelope,
    compiled_to_wire,
    execute_standalone_compiled,
    run_with_stale_retry,
)
from pgdorm.runtime._exec._exec_helpers import (
    PipelineOpProto,
    expand_pipeline_ops,
    wrap_tx_timeout_batch,
)
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    PgConnection,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    is_sql_cov_active,
    table_row_factory_for_target,
    translate_wire_error,
)


class ExecutionRunner(Protocol):
    """Strategy interface for direct vs SQL-coverage-probed statement execution."""

    def run_standalone(
        self,
        engine: PoolEngine,
        stmt: Executable[object],
        compiled: CompiledQuery,
        *,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        wire_compiled: CompiledQuery | None = None,
        client_json: bool = False,
        envelope: TxEnvelope | None = None,
    ) -> Awaitable[WireStmtResult]: ...

    def run_silent(
        self,
        conn: PgConnection,
        engine: PoolEngine | None,
        stmt: Executable[object],
        compiled: CompiledQuery,
    ) -> Awaitable[WireStmtResult]: ...

    def run_in_tx(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        pre_stmts: Sequence[WireStmt] = (),
        wire_compiled: CompiledQuery | None = None,
        local_settings: Sequence[tuple[str, str]] = (),
        client_json: bool = False,
    ) -> Awaitable[WireStmtResult]: ...

    def run_pipeline_in_tx(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        ops: Sequence[PipelineOpProto],
        *,
        prefix: Sequence[WireStmt] = (),
        commit: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
    ) -> Awaitable[list[WireStmtResult]]: ...

    def run_pipeline_standalone(
        self,
        engine: PoolEngine,
        ops: Sequence[PipelineOpProto],
        *,
        env: TxEnvelope,
        local_settings: Sequence[tuple[str, str]] = (),
        standalone_temps: set[str] | None = None,
    ) -> Awaitable[list[WireStmtResult]]: ...

    def prepare_stream(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        in_tx: bool,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        prefix: list[WireStmt] | None = None,
    ) -> Awaitable[tuple[list[WireStmt], list[BatchFlushSummary]]]: ...


class _DirectRunner:
    """Zero-overhead production runner with no SQL coverage probing."""

    __slots__ = ()

    def run_standalone(
        self,
        engine: PoolEngine,
        stmt: Executable[object],
        compiled: CompiledQuery,
        *,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        wire_compiled: CompiledQuery | None = None,
        client_json: bool = False,
        envelope: TxEnvelope | None = None,
    ) -> Awaitable[WireStmtResult]:
        raw_json = wire_compiled is not None
        exec_q = wire_compiled if wire_compiled is not None else compiled
        rf = (
            None
            if (raw_json or client_json)
            else table_row_factory_for_target(hydration_target(stmt))
        )
        return execute_standalone_compiled(
            engine,
            exec_q,
            read_only=read_only,
            local_settings=local_settings,
            raw_json=raw_json,
            client_json=client_json,
            row_factory_builder=rf,
            envelope=envelope,
        )

    async def run_silent(
        self,
        conn: PgConnection,
        engine: PoolEngine | None,
        stmt: Executable[object],
        compiled: CompiledQuery,
    ) -> WireStmtResult:
        _ = (engine, stmt)
        wire = compiled_to_wire(compiled, silent=True)
        try:
            return (await conn.execute_batch([wire]))[0]
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

    async def run_in_tx(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        pre_stmts: Sequence[WireStmt] = (),
        wire_compiled: CompiledQuery | None = None,
        local_settings: Sequence[tuple[str, str]] = (),
        client_json: bool = False,
    ) -> WireStmtResult:
        _ = local_settings
        exec_q = wire_compiled if wire_compiled is not None else compiled
        raw_json = wire_compiled is not None
        rf = (
            None
            if (raw_json or client_json or stmt is None)
            else table_row_factory_for_target(hydration_target(stmt))
        )
        wire = compiled_to_wire(
            exec_q,
            raw_json=raw_json,
            client_json=client_json,
            row_factory_builder=rf,
            engine=engine,
        )
        tx_batch, res_idx = wrap_tx_timeout_batch(wire, exec_q.timeout_ms)
        batch = [*pre_stmts, *tx_batch] if pre_stmts else tx_batch
        results = (
            await conn.execute_batch(batch, on_flush=engine.record_flush, per_statement_timing=True)
            if engine.wants_per_stmt_timing()
            else await conn.execute_batch(batch, on_flush=engine.record_flush)
        )
        return results[len(pre_stmts) + res_idx]

    async def run_pipeline_in_tx(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        ops: Sequence[PipelineOpProto],
        *,
        prefix: Sequence[WireStmt] = (),
        commit: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
    ) -> list[WireStmtResult]:
        _ = local_settings
        op_wires, op_indices, _ = expand_pipeline_ops(ops)
        offset = len(prefix)
        batch = [*prefix, *op_wires, *([COMMIT_WIRE_STMT] if commit else ())]
        results = (
            await conn.execute_batch(
                batch,
                on_flush=engine.record_flush,
                stmt_offset=0,
                report_stmt_index=True,
                per_statement_timing=True,
            )
            if engine.wants_per_stmt_timing()
            else await conn.execute_batch(
                batch, on_flush=engine.record_flush, stmt_offset=0, report_stmt_index=True
            )
        )
        return [results[offset + idx] for idx in op_indices]

    async def run_pipeline_standalone(
        self,
        engine: PoolEngine,
        ops: Sequence[PipelineOpProto],
        *,
        env: TxEnvelope,
        local_settings: Sequence[tuple[str, str]] = (),
        standalone_temps: set[str] | None = None,
    ) -> list[WireStmtResult]:
        _ = local_settings
        op_wires, op_indices, _ = expand_pipeline_ops(ops)
        batch, offset = env.wrap(op_wires)

        async def _exec(conn: PgConnection) -> list[WireStmtResult]:
            results = (
                await conn.execute_batch(
                    batch,
                    on_flush=engine.record_flush,
                    stmt_offset=0,
                    report_stmt_index=True,
                    per_statement_timing=True,
                )
                if engine.wants_per_stmt_timing()
                else await conn.execute_batch(
                    batch, on_flush=engine.record_flush, stmt_offset=0, report_stmt_index=True
                )
            )
            if standalone_temps:
                conn.initialized_temps.update(standalone_temps)
            return [results[offset + idx] for idx in op_indices]

        return await run_with_stale_retry(engine, _exec, allow_retry=True)

    async def prepare_stream(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        in_tx: bool,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        prefix: list[WireStmt] | None = None,
    ) -> tuple[list[WireStmt], list[BatchFlushSummary]]:
        _ = (conn, engine, stmt, compiled, in_tx, read_only, local_settings)
        return (prefix if prefix is not None else []), []


class _ProbedRunner:
    """SQL branch-coverage runner delegating to silent SAVEPOINT shadow probes."""

    __slots__ = ()

    def run_standalone(
        self,
        engine: PoolEngine,
        stmt: Executable[object],
        compiled: CompiledQuery,
        *,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        wire_compiled: CompiledQuery | None = None,
        client_json: bool = False,
        envelope: TxEnvelope | None = None,
    ) -> Awaitable[WireStmtResult]:
        _ = envelope

        async def _run_probed(conn: PgConnection) -> WireStmtResult:
            from pgdorm.runtime._exec._probe_wire import run_probed_on_conn  # noqa: PLC0415

            return await run_probed_on_conn(
                conn,
                engine,
                stmt,
                compiled,
                read_only=read_only,
                local_settings=local_settings,
                wire_compiled=wire_compiled,
                client_json=client_json,
            )

        return run_with_stale_retry(engine, _run_probed, allow_retry=True)

    def run_silent(
        self,
        conn: PgConnection,
        engine: PoolEngine | None,
        stmt: Executable[object],
        compiled: CompiledQuery,
    ) -> Awaitable[WireStmtResult]:
        if engine is None:
            return _DIRECT_RUNNER.run_silent(conn, engine, stmt, compiled)
        from pgdorm.runtime._exec._probe_wire import run_probed_silent  # noqa: PLC0415

        return run_probed_silent(conn, engine, stmt, compiled)

    def run_in_tx(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        pre_stmts: Sequence[WireStmt] = (),
        wire_compiled: CompiledQuery | None = None,
        local_settings: Sequence[tuple[str, str]] = (),
        client_json: bool = False,
    ) -> Awaitable[WireStmtResult]:
        from pgdorm.runtime._exec._probe_wire import run_probed_in_tx  # noqa: PLC0415

        return run_probed_in_tx(
            conn,
            engine,
            stmt,
            compiled,
            local_settings=local_settings,
            wire_compiled=wire_compiled,
            pre_stmts=pre_stmts,
            client_json=client_json,
        )

    def run_pipeline_in_tx(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        ops: Sequence[PipelineOpProto],
        *,
        prefix: Sequence[WireStmt] = (),
        commit: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
    ) -> Awaitable[list[WireStmtResult]]:
        from pgdorm.runtime._exec._probe_pipeline import run_probed_pipeline_ops  # noqa: PLC0415

        return run_probed_pipeline_ops(
            conn,
            engine,
            ops,
            prefix=prefix,
            commit=commit,
            in_tx=True,
            local_settings=local_settings,
        )

    def run_pipeline_standalone(
        self,
        engine: PoolEngine,
        ops: Sequence[PipelineOpProto],
        *,
        env: TxEnvelope,
        local_settings: Sequence[tuple[str, str]] = (),
        standalone_temps: set[str] | None = None,
    ) -> Awaitable[list[WireStmtResult]]:
        async def _exec(conn: PgConnection) -> list[WireStmtResult]:
            from pgdorm.runtime._exec._probe_pipeline import run_probed_pipeline_ops  # noqa: PLC0415

            op_res = await run_probed_pipeline_ops(
                conn,
                engine,
                ops,
                prefix=env.prefix,
                commit=env.is_wrapped,
                in_tx=False,
                local_settings=local_settings,
            )
            if standalone_temps:
                conn.initialized_temps.update(standalone_temps)
            return op_res

        return run_with_stale_retry(engine, _exec, allow_retry=True)

    async def prepare_stream(
        self,
        conn: PgConnection,
        engine: PoolEngine,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        in_tx: bool,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        prefix: list[WireStmt] | None = None,
    ) -> tuple[list[WireStmt], list[BatchFlushSummary]]:
        from pgdorm.runtime._exec import _probe_pipeline  # noqa: PLC0415

        pre_flushes: list[BatchFlushSummary] = []
        eff_prefix = list(prefix) if prefix else []
        if in_tx and eff_prefix:
            await conn.execute_batch(eff_prefix, on_flush=pre_flushes.append)
            eff_prefix = []
        await _probe_pipeline.run_stream_probe_before_portal(
            conn,
            engine,
            stmt,
            compiled,
            in_tx=in_tx,
            read_only=read_only,
            local_settings=local_settings,
        )
        return eff_prefix, pre_flushes


_DIRECT_RUNNER: ExecutionRunner = _DirectRunner()
_PROBED_RUNNER: ExecutionRunner = _ProbedRunner()


def active_runner() -> ExecutionRunner:
    """Select the active execution runner (direct vs SQL-coverage probed) in one place."""
    return _PROBED_RUNNER if is_sql_cov_active() else _DIRECT_RUNNER
