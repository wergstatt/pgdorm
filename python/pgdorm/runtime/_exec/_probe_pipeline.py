"""Pipeline and streaming SQL coverage probe runners preserving 1-RTT observability."""

from collections.abc import Sequence
from typing import Protocol

from pgdorm.query import CompiledQuery
from pgdorm.runtime._exec._compile_wire import make_search_path_prefix
from pgdorm.runtime._exec._exec_helpers import rollback_if_in_tx, wrap_tx_timeout_batch
from pgdorm.runtime._exec._probe_schema import lookup_safe_functions, record_schema_cov_after_dml
from pgdorm.runtime._exec._probe_wire import (
    _build_standalone_prefix,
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
    stmt: object,
    compiled: CompiledQuery,
    *,
    in_tx: bool,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> None:
    """Run a silent coverage probe before opening a streaming portal so break/aclose is safe."""
    safe_fns = await lookup_safe_functions(conn, engine, compiled, in_tx=in_tx)
    _, pending = prepare_query_probe(stmt, compiled, safe_functions=safe_fns)  # ty: ignore[invalid-argument-type]
    if pending is None:
        return
    probe = pending.probe
    probe_sql: str | None = getattr(probe, "probe_sql", None) if probe is not None else None
    if probe_sql is None:
        finish_probe(pending, hits=None, rows_affected=None)
        return
    probe_stmt = _encode_probe_wire(probe)
    if not in_tx:
        pre = _build_standalone_prefix(
            engine,
            read_only=read_only,
            local_settings=local_settings,
            timeout_ms=None,
            silent=True,
        )
        await conn.execute_batch(pre)
    hits, probe_err = await _exec_silent_probe_savepoint(conn, probe_stmt)
    if not in_tx:
        await conn.execute_batch([WireStmt(sql="COMMIT", cacheable=False, silent=True)])
    finish_probe(pending, hits=hits, rows_affected=None, probe_error=probe_err)


class _ProbedOpProto(Protocol):
    @property
    def stmt(self) -> object: ...

    @property
    def compiled(self) -> CompiledQuery: ...

    @property
    def wire(self) -> WireStmt: ...


async def _run_single_probed_op(
    conn: PgConnection,
    engine: PoolEngine,
    op: _ProbedOpProto,
    *,
    idx: int,
    stmt_offset: int,
    local_settings: Sequence[tuple[str, str]],
    flushes: list[BatchFlushSummary],
) -> WireStmtResult:
    stmt = op.stmt
    compiled = op.compiled
    wire = op.wire
    if stmt is None or getattr(compiled, "op_tag", None) == "ddl":
        return (
            await conn.execute_batch(
                [wire], on_flush=flushes.append, stmt_offset=-(stmt_offset + idx)
            )
        )[0]
    safe_fns = await lookup_safe_functions(conn, engine, compiled, in_tx=True)
    _, pending = prepare_query_probe(stmt, compiled, safe_functions=safe_fns)  # ty: ignore[invalid-argument-type]
    probe = pending.probe if pending is not None else None
    probe_sql: str | None = getattr(probe, "probe_sql", None) if probe is not None else None
    before_main = str(getattr(probe, "probe_timing", "read_only")) == "before_main"
    hits: list[bool] | None = None
    probe_err: str | None = None
    if probe_sql is not None and before_main:
        hits, probe_err = await _exec_silent_probe_savepoint(conn, _encode_probe_wire(probe))
    main_batch, main_idx = wrap_tx_timeout_batch(wire, getattr(compiled, "timeout_ms", None))
    try:
        res = (
            await conn.execute_batch(
                main_batch,
                on_flush=flushes.append,
                stmt_offset=-(stmt_offset + idx),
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
    if probe_sql is not None and not before_main:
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
    remaining: Sequence[_ProbedOpProto],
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
                bytes_sent=0,
                bytes_recv=0,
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
    ops: Sequence[_ProbedOpProto],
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
        await conn.execute_batch(
            [WireStmt(sql="BEGIN", cacheable=False, silent=True), *make_search_path_prefix(engine)]
        )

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
            await conn.execute_batch([WireStmt(sql="COMMIT")], on_flush=flushes.append)
        elif not in_tx and not prefix:
            await conn.execute_batch([WireStmt(sql="COMMIT", cacheable=False, silent=True)])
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
