"""Silent 1-RTT SAVEPOINT shadow-probe execution for SQL AST branch coverage."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pgdorm.enums import PoolMode
from pgdorm.query import CompiledQuery
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    make_set_configs_stmt,
)
from pgdorm.runtime._exec._exec_helpers import (
    rollback_if_in_tx,
    wrap_tx_timeout_batch,
)
from pgdorm.runtime._exec._probe_schema import (
    lookup_safe_functions,
    record_schema_cov_after_dml,
)
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    ExecutedStmtInfo,
    PgConnection,
    PgWireError,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    decode_data_row,
    encode_param,
    oid_for_pg_type_name,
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


def is_sql_cov_active() -> bool:
    return _STATE.active > 0 and _PAUSED.get() <= 0


def _encode_probe_wire(probe: object) -> WireStmt:
    probe_sql: str = str(getattr(probe, "probe_sql", ""))
    params_in: Sequence[object] = getattr(probe, "probe_params", ())
    param_types: Sequence[str] = getattr(probe, "probe_param_types", ())
    param_oids_raw: Sequence[int] = getattr(probe, "probe_param_oids", ())
    enc_params: list[bytes | None] = []
    fmts: list[int] = []
    oids: list[int] = []
    for i, val in enumerate(params_in):
        oid = param_oids_raw[i] if i < len(param_oids_raw) else 0
        if oid == 0 and i < len(param_types):
            oid = oid_for_pg_type_name(param_types[i])
        p, f = encode_param(val, oid)
        enc_params.append(p)
        fmts.append(f)
        oids.append(oid)
    return WireStmt(
        sql=probe_sql,
        params=tuple(enc_params),
        param_formats=tuple(fmts),
        param_oids=tuple(oids),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


def _decode_probe_hits(res: WireStmtResult) -> list[bool]:
    if not res.raw_rows or not res.columns:
        return []
    col_oids = tuple(c.type_oid for c in res.columns)
    col_fmts = tuple(c.format_code for c in res.columns)
    row = decode_data_row(res.raw_rows[0], col_oids, col_fmts)
    if len(row) == 1 and isinstance(row[0], (list, tuple)):
        return [bool(v) for v in row[0]]
    return [bool(v) for v in row]


def _merge_flushes(
    flushes: list[BatchFlushSummary],
    *,
    err_sqlstate: str | None = None,
    err_message: str | None = None,
) -> BatchFlushSummary | None:
    if not flushes and err_sqlstate is None:
        return None
    stmts: list[ExecutedStmtInfo] = []
    tx_b = rx_b = wall = 0
    for f in flushes:
        stmts.extend(f.statements)
        tx_b += f.bytes_sent
        rx_b += f.bytes_recv
        wall += f.wall_us
    if not stmts and err_sqlstate is None:
        return None
    return BatchFlushSummary(
        sync_count=1,
        bytes_sent=tx_b,
        bytes_recv=rx_b,
        wall_us=max(1, wall),
        statements=tuple(stmts),
        error_sqlstate=err_sqlstate,
        error_message=err_message,
    )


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


async def _exec_silent_probe_savepoint(
    conn: PgConnection,
    probe_stmt: WireStmt,
) -> tuple[list[bool] | None, str | None]:
    sp_batch = [
        WireStmt(sql="SAVEPOINT _pgdorm_cov", cacheable=False, silent=True),
        WireStmt(sql="SET LOCAL jit = off", cacheable=False, silent=True),
        probe_stmt,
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
    stmt: object,
    compiled: CompiledQuery,
    *,
    in_tx: bool,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    wire_compiled: CompiledQuery | None = None,
) -> WireStmtResult:
    """Execute `compiled` (or `wire_compiled`) with silent SAVEPOINT shadow probe on `conn`."""
    ctx = _ProbeContext(
        in_tx=in_tx,
        read_only=read_only,
        local_settings=tuple(local_settings),
        silent_main=False,
    )
    return await _run_probed_impl(conn, engine, stmt, compiled, ctx, wire_compiled=wire_compiled)


async def run_probed_silent(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: object,
    compiled: CompiledQuery,
) -> WireStmtResult:
    """Execute a silent `after_connect` query under active SQL coverage."""
    ctx = _ProbeContext(in_tx=False, silent_main=True)
    return await _run_probed_impl(conn, engine, stmt, compiled, ctx)


async def _run_probed_impl(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: object,
    compiled: CompiledQuery,
    ctx: _ProbeContext,
    *,
    wire_compiled: CompiledQuery | None = None,
) -> WireStmtResult:
    safe_fns = await lookup_safe_functions(conn, engine, compiled, in_tx=ctx.in_tx)
    probed_compiled, pending = prepare_query_probe(stmt, compiled, safe_functions=safe_fns)  # ty: ignore[invalid-argument-type]
    probe = pending.probe if pending is not None else None
    probe_sql: str | None = getattr(probe, "probe_sql", None) if probe is not None else None
    exec_compiled = wire_compiled if wire_compiled is not None else probed_compiled

    if probe_sql is None:
        return await _run_unprobed_with_pending(conn, engine, exec_compiled, pending, ctx)
    return await _run_with_savepoint_probe(conn, engine, exec_compiled, pending, probe, ctx)


def _build_unprobed_batch(
    engine: PoolEngine,
    compiled: CompiledQuery,
    ctx: _ProbeContext,
) -> tuple[list[WireStmt], int]:
    timeout_ms: int | None = getattr(compiled, "timeout_ms", None)
    main = compiled_to_wire(compiled, silent=ctx.silent_main)
    if ctx.in_tx:
        return wrap_tx_timeout_batch(main, timeout_ms)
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
    probe: object,
    ctx: _ProbeContext,
) -> WireStmtResult:
    before_main = str(getattr(probe, "probe_timing", "read_only")) == "before_main"
    probe_stmt = _encode_probe_wire(probe)
    main_stmt = compiled_to_wire(compiled, silent=ctx.silent_main)
    timeout_ms: int | None = getattr(compiled, "timeout_ms", None)
    wrap_tx = not ctx.in_tx and _needs_standalone_tx(
        engine, read_only=ctx.read_only, local_settings=ctx.local_settings, timeout_ms=timeout_ms
    )

    flushes: list[BatchFlushSummary] = []
    capture = None if ctx.silent_main else flushes.append
    await _begin_standalone_probe_tx(
        conn, engine, ctx, timeout_ms=timeout_ms, wrap_tx=wrap_tx, capture=capture
    )

    hits: list[bool] | None = None
    probe_err: str | None = None
    try:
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
