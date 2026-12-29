"""Silent 1-RTT SAVEPOINT shadow-probe execution for SQL AST branch coverage."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pgdorm.enums import PoolMode
from pgdorm.query import CompiledQuery, Executable
from pgdorm.query._internal import PreparedProbe
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    make_set_configs_stmt,
)
from pgdorm.runtime._exec._exec_helpers import (
    rollback_if_in_tx,
    wrap_tx_timeout_batch,
)
from pgdorm.runtime._exec._probe_schema import decode_probe_hits as _decode_probe_hits
from pgdorm.runtime._exec._probe_schema import encode_probe_wire as _encode_probe_wire
from pgdorm.runtime._exec._probe_schema import (
    lookup_safe_functions,
    record_schema_cov_after_dml,
)
from pgdorm.runtime._exec._probe_schema import merge_probe_flushes as _merge_flushes
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    PgConnection,
    PgWireError,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    translate_wire_error,
)
from pgdorm.runtime._sql_cov import (
    _PAUSED,
    _STATE,
    _PendingProbe,
    finish_probe,
    prepare_query_probe,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ProbeContext:
    in_tx: bool
    read_only: bool = False
    local_settings: tuple[tuple[str, str], ...] = ()
    silent_main: bool = False
    pre_stmts: tuple[WireStmt, ...] = ()
    raw_json: bool = False
    client_json: bool = False


def is_sql_cov_active() -> bool:
    return _STATE.active > 0 and _PAUSED.get() <= 0


def _needs_standalone_tx(
    engine: PoolEngine,
    *,
    read_only: bool,
    local_settings: Sequence[tuple[str, str]],
    timeout_ms: int | None,
) -> bool:
    if read_only or local_settings or timeout_ms is not None:
        return True
    return engine.pool_mode is PoolMode.TRANSACTION and engine.search_path_sql is not None


def _build_standalone_prefix(
    engine: PoolEngine,
    *,
    read_only: bool,
    local_settings: Sequence[tuple[str, str]],
    timeout_ms: int | None,
    silent: bool,
) -> list[WireStmt]:
    batch: list[WireStmt] = [
        WireStmt(
            sql=build_begin_sql(read_only=True if read_only else None),
            cacheable=not silent,
            silent=silent,
        )
    ]
    all_pairs: list[tuple[str, str]] = []
    if engine.pool_mode is PoolMode.TRANSACTION and engine.search_path_sql is not None:
        all_pairs.append(("search_path", engine.search_path_sql))
    all_pairs.extend(local_settings)
    if timeout_ms is not None:
        all_pairs.append(("statement_timeout", f"{timeout_ms}ms"))
    batch.extend(make_set_configs_stmt(all_pairs, silent=silent))
    return batch


_PROBE_SETUP_SQL = (
    "SELECT set_config('_pgdorm.prev_st', current_setting('statement_timeout'), true), "
    "set_config('jit', 'off', true), "
    "set_config('statement_timeout', '0', true)"
)
_PROBE_RESTORE_SQL = (
    "SELECT set_config('statement_timeout', current_setting('_pgdorm.prev_st'), true)"
)


async def _exec_silent_probe_savepoint(
    conn: PgConnection,
    probe_stmt: WireStmt,
) -> tuple[list[bool] | None, str | None]:
    sp_batch = [
        WireStmt(sql="SAVEPOINT _pgdorm_cov", cacheable=False, silent=True),
        WireStmt(sql=_PROBE_SETUP_SQL, cacheable=False, silent=True),
        probe_stmt,
        WireStmt(sql=_PROBE_RESTORE_SQL, cacheable=False, silent=True),
        WireStmt(sql="RELEASE SAVEPOINT _pgdorm_cov", cacheable=False, silent=True),
    ]
    try:
        res = await conn.execute_batch(sp_batch)
        return _decode_probe_hits(res[2]), None
    except Exception as exc:  # noqa: BLE001 — isolate probe failure via savepoint rollback
        await _rollback_probe_savepoint(conn)
        return None, str(exc)


async def _rollback_probe_savepoint(conn: PgConnection) -> None:
    if conn.is_closed or conn.poisoned or conn.tx_status not in (b"T", b"E"):
        return
    try:
        await conn.execute_batch(
            [
                WireStmt(sql="ROLLBACK TO SAVEPOINT _pgdorm_cov", cacheable=False, silent=True),
                WireStmt(sql="RELEASE SAVEPOINT _pgdorm_cov", cacheable=False, silent=True),
            ]
        )
    except BaseException:  # noqa: BLE001 — poison broken connection
        conn.poisoned = True


async def run_probed_on_conn(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[object] | None,
    compiled: CompiledQuery,
    *,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    wire_compiled: CompiledQuery | None = None,
    client_json: bool = False,
) -> WireStmtResult:
    """Execute `compiled` (or `wire_compiled`) with silent SAVEPOINT shadow probe on `conn`."""
    ctx = _ProbeContext(
        in_tx=False,
        read_only=read_only,
        local_settings=tuple(local_settings),
        silent_main=False,
        raw_json=(wire_compiled is not None),
        client_json=client_json,
    )
    return await _run_probed_impl(conn, engine, stmt, compiled, ctx, wire_compiled=wire_compiled)


async def run_probed_in_tx(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[object] | None,
    compiled: CompiledQuery,
    *,
    local_settings: Sequence[tuple[str, str]] = (),
    wire_compiled: CompiledQuery | None = None,
    pre_stmts: Sequence[WireStmt] = (),
    client_json: bool = False,
) -> WireStmtResult:
    """Execute `compiled` inside a transaction with fused `pre_stmts` and SQL coverage."""
    ctx = _ProbeContext(
        in_tx=True,
        local_settings=tuple(local_settings),
        pre_stmts=tuple(pre_stmts),
        raw_json=(wire_compiled is not None),
        client_json=client_json,
    )
    return await _run_probed_impl(conn, engine, stmt, compiled, ctx, wire_compiled=wire_compiled)


async def run_probed_silent(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[object] | None,
    compiled: CompiledQuery,
) -> WireStmtResult:
    """Execute a silent `after_connect` query under active SQL coverage."""
    ctx = _ProbeContext(in_tx=False, silent_main=True)
    return await _run_probed_impl(conn, engine, stmt, compiled, ctx)


async def _run_probed_impl(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[object] | None,
    compiled: CompiledQuery,
    ctx: _ProbeContext,
    *,
    wire_compiled: CompiledQuery | None = None,
) -> WireStmtResult:
    if compiled.requires_pg19 and 0 < engine.server_version_num < 190000:
        raise RuntimeError(
            f"Statement requires PostgreSQL 19+ (connected server is {engine.server_version})"
        )
    safe_fns = await lookup_safe_functions(conn, engine, compiled, in_tx=ctx.in_tx)
    probed_compiled, pending = prepare_query_probe(stmt, compiled, safe_functions=safe_fns)
    probe = pending.probe if pending is not None else None
    exec_compiled = wire_compiled if wire_compiled is not None else probed_compiled

    if probe is None or probe.probe_sql is None:
        return await _run_unprobed_with_pending(conn, engine, exec_compiled, pending, ctx)
    return await _run_with_savepoint_probe(conn, engine, exec_compiled, pending, probe, ctx)


def _build_unprobed_batch(
    engine: PoolEngine,
    compiled: CompiledQuery,
    ctx: _ProbeContext,
) -> tuple[list[WireStmt], int]:
    timeout_ms = compiled.timeout_ms
    main = compiled_to_wire(
        compiled,
        silent=ctx.silent_main,
        raw_json=ctx.raw_json,
        client_json=ctx.client_json,
    )
    if ctx.in_tx:
        tx_batch, tx_idx = wrap_tx_timeout_batch(main, timeout_ms)
        return [*ctx.pre_stmts, *tx_batch], len(ctx.pre_stmts) + tx_idx
    if _needs_standalone_tx(
        engine, read_only=ctx.read_only, local_settings=ctx.local_settings, timeout_ms=timeout_ms
    ):
        pre = _build_standalone_prefix(
            engine,
            read_only=ctx.read_only,
            local_settings=ctx.local_settings,
            timeout_ms=timeout_ms,
            silent=ctx.silent_main,
        )
        commit_stmt = WireStmt(sql="COMMIT", cacheable=not ctx.silent_main, silent=ctx.silent_main)
        return [*pre, main, commit_stmt], len(pre)
    return [main], 0


async def _run_unprobed_with_pending(
    conn: PgConnection,
    engine: PoolEngine,
    compiled: CompiledQuery,
    pending: _PendingProbe | None,
    ctx: _ProbeContext,
) -> WireStmtResult:
    batch, main_idx = _build_unprobed_batch(engine, compiled, ctx)
    on_flush = None if ctx.silent_main else engine.record_flush
    try:
        res = (await conn.execute_batch(batch, on_flush=on_flush))[main_idx]
    except BaseException as exc:  # noqa: BLE001 — cleanup & re-raise translated error
        if not ctx.in_tx:
            await rollback_if_in_tx(conn)
        pg_exc = translate_wire_error(exc) if isinstance(exc, PgWireError) else exc
        finish_probe(pending, hits=None, rows_affected=None, exec_error=pg_exc)
        await record_schema_cov_after_dml(
            conn,
            engine,
            pending,
            rows_affected=None,
            exec_error=pg_exc,
            in_tx=ctx.in_tx,
            local_settings=ctx.local_settings,
            search_path=compiled.search_path,
        )
        raise pg_exc from (exc if pg_exc is not exc else None)

    finish_probe(pending, hits=None, rows_affected=res.rows_affected)
    await record_schema_cov_after_dml(
        conn,
        engine,
        pending,
        rows_affected=res.rows_affected,
        in_tx=ctx.in_tx,
        local_settings=ctx.local_settings,
        search_path=compiled.search_path,
    )
    return res


def _emit_merged_flush(
    engine: PoolEngine,
    flushes: list[BatchFlushSummary],
    *,
    silent_main: bool,
    exc: BaseException | None = None,
) -> None:
    if silent_main:
        return
    err_ss = exc.fields.sqlstate if isinstance(exc, PgWireError) else None
    err_msg = exc.fields.message if isinstance(exc, PgWireError) else None
    merged = _merge_flushes(flushes, err_sqlstate=err_ss, err_message=err_msg)
    if merged is not None:
        engine.record_flush(merged)


async def _finalize_probe_exc(
    conn: PgConnection,
    engine: PoolEngine,
    pending: _PendingProbe | None,
    ctx: _ProbeContext,
    exc: BaseException,
    *,
    probe_state: tuple[list[BatchFlushSummary], list[bool] | None, str | None, str | None],
) -> BaseException:
    flushes, hits, probe_err, search_path = probe_state
    if not ctx.in_tx:
        await rollback_if_in_tx(conn)
    pg_exc = translate_wire_error(exc) if isinstance(exc, PgWireError) else exc
    _emit_merged_flush(engine, flushes, silent_main=ctx.silent_main, exc=exc)
    finish_probe(pending, hits=hits, rows_affected=None, probe_error=probe_err, exec_error=pg_exc)
    await record_schema_cov_after_dml(
        conn,
        engine,
        pending,
        rows_affected=None,
        exec_error=pg_exc,
        in_tx=ctx.in_tx,
        local_settings=ctx.local_settings,
        search_path=search_path,
    )
    return pg_exc


async def _begin_standalone_probe_tx(
    conn: PgConnection,
    engine: PoolEngine,
    ctx: _ProbeContext,
    *,
    timeout_ms: int | None,
    wrap_tx: bool,
    capture: Callable[[BatchFlushSummary], None] | None,
) -> None:
    if ctx.in_tx:
        if ctx.pre_stmts:
            await conn.execute_batch(list(ctx.pre_stmts), on_flush=capture)
        return
    pre = _build_standalone_prefix(
        engine,
        read_only=ctx.read_only,
        local_settings=ctx.local_settings,
        timeout_ms=timeout_ms,
        silent=not wrap_tx or ctx.silent_main,
    )
    await conn.execute_batch(pre, on_flush=capture if wrap_tx else None)


async def _commit_standalone_probe_tx(
    conn: PgConnection,
    ctx: _ProbeContext,
    *,
    wrap_tx: bool,
    capture: Callable[[BatchFlushSummary], None] | None,
) -> None:
    if ctx.in_tx:
        return
    commit_stmt = WireStmt(
        sql="COMMIT",
        cacheable=wrap_tx and not ctx.silent_main,
        silent=not wrap_tx or ctx.silent_main,
    )
    await conn.execute_batch([commit_stmt], on_flush=capture if wrap_tx else None)


async def _run_with_savepoint_probe(
    conn: PgConnection,
    engine: PoolEngine,
    compiled: CompiledQuery,
    pending: _PendingProbe | None,
    probe: PreparedProbe,
    ctx: _ProbeContext,
) -> WireStmtResult:
    before_main = probe.probe_timing == "before_main"
    probe_stmt = _encode_probe_wire(probe)
    main_stmt = compiled_to_wire(
        compiled,
        silent=ctx.silent_main,
        raw_json=ctx.raw_json,
        client_json=ctx.client_json,
    )
    timeout_ms = compiled.timeout_ms
    wrap_tx = not ctx.in_tx and _needs_standalone_tx(
        engine, read_only=ctx.read_only, local_settings=ctx.local_settings, timeout_ms=timeout_ms
    )

    flushes: list[BatchFlushSummary] = []
    capture = None if ctx.silent_main else flushes.append
    hits: list[bool] | None = None
    probe_err: str | None = None
    try:
        await _begin_standalone_probe_tx(
            conn, engine, ctx, timeout_ms=timeout_ms, wrap_tx=wrap_tx, capture=capture
        )
        if before_main:
            hits, probe_err = await _exec_silent_probe_savepoint(conn, probe_stmt)
        main_batch, main_idx = (
            wrap_tx_timeout_batch(main_stmt, timeout_ms) if ctx.in_tx else ([main_stmt], 0)
        )
        main_res = (await conn.execute_batch(main_batch, on_flush=capture))[main_idx]
        if not before_main:
            hits, probe_err = await _exec_silent_probe_savepoint(conn, probe_stmt)
        await record_schema_cov_after_dml(
            conn,
            engine,
            pending,
            rows_affected=main_res.rows_affected,
            in_tx=True,
            local_settings=ctx.local_settings,
            search_path=compiled.search_path,
        )
        await _commit_standalone_probe_tx(conn, ctx, wrap_tx=wrap_tx, capture=capture)
    except BaseException as exc:  # noqa: BLE001 — cleanup & re-raise translated error
        pg_exc = await _finalize_probe_exc(
            conn,
            engine,
            pending,
            ctx,
            exc,
            probe_state=(flushes, hits, probe_err, compiled.search_path),
        )
        raise pg_exc from (exc if pg_exc is not exc else None)

    _emit_merged_flush(engine, flushes, silent_main=ctx.silent_main)
    finish_probe(pending, hits=hits, rows_affected=main_res.rows_affected, probe_error=probe_err)
    return main_res
