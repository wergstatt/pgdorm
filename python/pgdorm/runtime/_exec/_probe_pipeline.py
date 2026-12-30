"""Pipeline and streaming SQL coverage probe runners preserving 1-RTT observability."""

from collections.abc import Sequence

from pgdorm.query import CompiledQuery, Executable
from pgdorm.runtime._exec._compile_wire import (
    COMMIT_SILENT_WIRE_STMT,
    COMMIT_WIRE_STMT,
    TxEnvelope,
)
from pgdorm.runtime._exec._exec_helpers import (
    PipelineOpProto,
    rollback_if_in_tx,
    wrap_tx_timeout_batch,
)
from pgdorm.runtime._exec._probe_schema import lookup_safe_functions, record_schema_cov_after_dml
from pgdorm.runtime._exec._probe_wire import (
    _encode_probe_wire,
    _exec_silent_probe_savepoint,
    _merge_flushes,
)
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    ExecutedStmtInfo,
    PgConnection,
    PgWireError,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    translate_wire_error,
)
from pgdorm.runtime._sql_cov import finish_probe, prepare_query_probe


async def run_stream_probe_before_portal(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[object] | None,
    compiled: CompiledQuery,
    *,
    in_tx: bool,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> None:
    """Run a silent coverage probe before opening a streaming portal so break/aclose is safe."""
    safe_fns = await lookup_safe_functions(conn, engine, compiled, in_tx=in_tx)
    _, pending = prepare_query_probe(stmt, compiled, safe_functions=safe_fns)
    if pending is None:
        return
    probe = pending.probe
    if probe is None or probe.probe_sql is None:
        finish_probe(pending, hits=None, rows_affected=None)
        return
    probe_stmt = _encode_probe_wire(probe)
    env = (
        TxEnvelope()
        if in_tx
        else TxEnvelope.for_standalone(
            engine,
            read_only=read_only,
            local_settings=local_settings,
            force_tx=True,
            silent=True,
        )
    )
    if env.prefix:
        await conn.execute_batch(list(env.prefix))
    hits, probe_err = await _exec_silent_probe_savepoint(conn, probe_stmt)
    if env.suffix:
        await conn.execute_batch(list(env.suffix))
    finish_probe(pending, hits=hits, rows_affected=None, probe_error=probe_err)


async def _run_single_probed_op(
    conn: PgConnection,
    engine: PoolEngine,
    op: PipelineOpProto,
    *,
    idx: int,
    stmt_offset: int,
    local_settings: Sequence[tuple[str, str]],
    flushes: list[BatchFlushSummary],
) -> WireStmtResult:
    stmt = op.stmt
    compiled = op.compiled
    wire = op.wire
    if stmt is None or compiled is None or compiled.op_tag == "ddl":
        return (
            await conn.execute_batch(
                [wire],
                on_flush=flushes.append,
                stmt_offset=-(stmt_offset + idx),
                report_stmt_index=True,
                per_statement_timing=engine.wants_per_stmt_timing(),
            )
        )[0]
    safe_fns = await lookup_safe_functions(conn, engine, compiled, in_tx=True)
    _, pending = prepare_query_probe(stmt, compiled, safe_functions=safe_fns)
    probe = pending.probe if pending is not None else None
    probe_sql = probe.probe_sql if probe is not None else None
    before_main = probe is not None and probe.probe_timing == "before_main"
    hits: list[bool] | None = None
    probe_err: str | None = None
    if probe is not None and probe_sql is not None and before_main:
        hits, probe_err = await _exec_silent_probe_savepoint(conn, _encode_probe_wire(probe))
    main_batch, main_idx = wrap_tx_timeout_batch(wire, compiled.timeout_ms)
    try:
        res = (
            await conn.execute_batch(
                main_batch,
                on_flush=flushes.append,
                stmt_offset=-(stmt_offset + idx),
                report_stmt_index=True,
                per_statement_timing=engine.wants_per_stmt_timing(),
            )
        )[main_idx]
    except BaseException as exc:
        pg_exc = translate_wire_error(exc) if isinstance(exc, PgWireError) else exc
        finish_probe(
            pending, hits=hits, rows_affected=None, probe_error=probe_err, exec_error=pg_exc
        )
        await record_schema_cov_after_dml(
            conn,
            engine,
            pending,
            rows_affected=None,
            exec_error=pg_exc,
            in_tx=True,
            local_settings=local_settings,
            search_path=compiled.search_path,
        )
        raise
    if probe is not None and probe_sql is not None and not before_main:
        hits, probe_err = await _exec_silent_probe_savepoint(conn, _encode_probe_wire(probe))
    finish_probe(pending, hits=hits, rows_affected=res.rows_affected, probe_error=probe_err)
    await record_schema_cov_after_dml(
        conn,
        engine,
        pending,
        rows_affected=res.rows_affected,
        in_tx=True,
        local_settings=local_settings,
        search_path=compiled.search_path,
    )
    return res


def _append_unexecuted_ops(
    flushes: list[BatchFlushSummary],
    remaining: Sequence[PipelineOpProto],
    *,
    commit: bool,
) -> None:
    tail: list[ExecutedStmtInfo] = [
        ExecutedStmtInfo(
            sql=op.wire.sql,
            op_tag=op.wire.op_tag,
            shape_hash=op.wire.shape_hash or 0,
        )
        for op in remaining
        if not op.wire.silent
    ]
    if commit:
        tail.append(ExecutedStmtInfo(sql="COMMIT"))
    if tail:
        flushes.append(
            BatchFlushSummary(
                sync_count=0,
                wall_us=0,
                statements=tuple(tail),
            )
        )


def _emit_pipeline_flush(
    engine: PoolEngine,
    flushes: list[BatchFlushSummary],
    exc: BaseException | None = None,
) -> None:
    err_ss = exc.fields.sqlstate if isinstance(exc, PgWireError) else None
    err_msg = exc.fields.message if isinstance(exc, PgWireError) else None
    merged = _merge_flushes(flushes, err_sqlstate=err_ss, err_message=err_msg)
    if merged is not None:
        engine.record_flush(merged)


async def run_probed_pipeline_ops(
    conn: PgConnection,
    engine: PoolEngine,
    ops: Sequence[PipelineOpProto],
    *,
    prefix: Sequence[WireStmt],
    commit: bool,
    in_tx: bool,
    local_settings: Sequence[tuple[str, str]] = (),
    stmt_offset: int = 0,
) -> list[WireStmtResult]:
    """Execute pipeline ops under active SQL coverage while preserving 1-RTT observability."""
    flushes: list[BatchFlushSummary] = []
    if prefix:
        await conn.execute_batch(list(prefix), on_flush=flushes.append)
    elif not in_tx:
        silent_env = TxEnvelope.for_standalone(engine, force_tx=True, silent=True)
        await conn.execute_batch(list(silent_env.prefix))

    op_results: list[WireStmtResult] = []
    failed_idx = 0
    try:
        for idx, op in enumerate(ops):
            failed_idx = idx
            op_results.append(
                await _run_single_probed_op(
                    conn,
                    engine,
                    op,
                    idx=idx,
                    stmt_offset=stmt_offset,
                    local_settings=local_settings,
                    flushes=flushes,
                )
            )
        if commit:
            failed_idx = len(ops)
            await conn.execute_batch([COMMIT_WIRE_STMT], on_flush=flushes.append)
        elif not in_tx and not prefix:
            await conn.execute_batch([COMMIT_SILENT_WIRE_STMT])
    except BaseException as exc:
        if not in_tx:
            await rollback_if_in_tx(conn)
        _append_unexecuted_ops(
            flushes, ops[failed_idx + 1 :], commit=commit and failed_idx < len(ops)
        )
        _emit_pipeline_flush(engine, flushes, exc)
        raise

    _emit_pipeline_flush(engine, flushes)
    return op_results
