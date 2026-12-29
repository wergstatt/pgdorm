"""Chunked row streaming (`stream_query_batches`) over psycopg 3.3+ AsyncCursor.stream."""

import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing

from pgdorm.runtime._primitives._driver_conn import (
    PgConnection,
    _extract_columns,
    _make_psycopg_row_factory,
)
from pgdorm.runtime._primitives._errors import translate_wire_error
from pgdorm.runtime._primitives._ext_types import validate_str_result_cols
from pgdorm.runtime._primitives._pg_codecs import normalize_params
from pgdorm.runtime._primitives._wire_types import (
    BatchFlushSummary,
    ColumnDesc,
    ExecutedStmtInfo,
    PgWireError,
    WireStmt,
    pg_error_fields_from_diagnostic,
)


async def _exec_stream_prefix(conn: PgConnection, pre: list[WireStmt]) -> list[ExecutedStmtInfo]:
    if not pre:
        return []
    pre_res = await conn.execute_batch(pre)
    return [
        ExecutedStmtInfo(
            sql=s.sql,
            op_tag=s.op_tag,
            shape_hash=s.shape_hash or 0,
            prepared_hit=r.prepared_hit,
            rows=len(r.rows),
            rows_affected=r.rows_affected,
        )
        for s, r in zip(pre, pre_res, strict=True)
        if not s.silent
    ]


def _emit_stream_flush(
    on_flush: Callable[[BatchFlushSummary], None] | None,
    *,
    stmt: WireStmt,
    pre_infos: list[ExecutedStmtInfo],
    suf: list[WireStmt],
    metrics: tuple[int, int, int],
    err_info: PgWireError | None,
) -> None:
    if on_flush is None:
        return
    sync_count, total_rows, t0 = metrics
    infos: list[ExecutedStmtInfo] = list(pre_infos)
    if not stmt.silent:
        infos.append(
            ExecutedStmtInfo(
                sql=stmt.sql,
                op_tag=stmt.op_tag,
                shape_hash=stmt.shape_hash or 0,
                prepared_hit=False,
                rows=total_rows,
                rows_affected=total_rows,
            )
        )
    infos.extend(ExecutedStmtInfo(sql=s.sql, op_tag=s.op_tag) for s in suf if not s.silent)
    on_flush(
        BatchFlushSummary(
            sync_count=sync_count,
            wall_us=max(1, (time.perf_counter_ns() - t0) // 1000),
            statements=tuple(infos),
            error_sqlstate=err_info.fields.sqlstate if err_info is not None else None,
            error_message=err_info.fields.message if err_info is not None else None,
        )
    )


def _handle_stream_psy_error(
    conn: PgConnection,
    stmt: WireStmt,
    exc: Exception,
    *,
    stmt_index: int | None,
    err_holder: list[PgWireError],
) -> None:
    from psycopg import Error as PsyError  # noqa: PLC0415

    assert isinstance(exc, PsyError)
    if exc.sqlstate:
        fields = pg_error_fields_from_diagnostic(exc.diag, fallback_message=str(exc))
        err = PgWireError(fields, stmt_index=stmt_index, sql=stmt.sql, op_tag=stmt.op_tag)
        err_holder.append(err)
        conn._handle_batch_err_cache(err.fields.sqlstate, err.sql)
        raise err from exc
    conn.poisoned = True
    raise translate_wire_error(exc) from exc


def _open_stream_cursor(raw_conn: object, stmt: WireStmt, *, use_bin: bool) -> object:
    from psycopg import AsyncConnection  # noqa: PLC0415

    assert isinstance(raw_conn, AsyncConnection)
    if stmt.row_factory_builder is None:
        return raw_conn.cursor(binary=use_bin)
    builder = stmt.row_factory_builder

    def _checked_builder(cols: tuple[ColumnDesc, ...]) -> Callable[[Sequence[object]], object]:
        validate_str_result_cols(cols, stmt.str_cols)
        return builder(cols)

    return raw_conn.cursor(binary=use_bin, row_factory=_make_psycopg_row_factory(_checked_builder))


def _first_stream_cols(cur: object, stmt: WireStmt) -> tuple[ColumnDesc, ...]:
    from psycopg import AsyncCursor  # noqa: PLC0415

    assert isinstance(cur, AsyncCursor)
    cols = _extract_columns(cur)
    if not stmt.raw_json and stmt.str_cols:
        validate_str_result_cols(cols, stmt.str_cols)
    return cols


async def _iter_cursor_chunks(
    cur: object,
    stmt: WireStmt,
    norm_p: tuple[object, ...] | None,
    *,
    use_bin: bool,
    batch_size: int,
    keep_conn_alive: bool,
) -> AsyncGenerator[tuple[tuple[ColumnDesc, ...], list[object]]]:
    from psycopg import AsyncCursor  # noqa: PLC0415

    assert isinstance(cur, AsyncCursor)
    batch: list[object] = []
    append = batch.append
    cols: tuple[ColumnDesc, ...] = ()
    row_stream = cur.stream(stmt.sql.encode("utf-8"), norm_p, binary=use_bin, size=batch_size)
    assert isinstance(row_stream, AsyncGenerator)
    async with aclosing(row_stream):
        try:
            async for row in row_stream:
                if not cols:
                    cols = _first_stream_cols(cur, stmt)
                append(row)
                if len(batch) >= batch_size:
                    yield cols, batch
                    batch = []
                    append = batch.append
        except GeneratorExit:
            if keep_conn_alive:
                async for _ in row_stream:
                    pass
            raise
    if batch:
        yield cols, batch


async def _cleanup_early_stream_exit(
    conn: PgConnection, suf: list[WireStmt], *, keep_conn_alive: bool
) -> None:
    if not keep_conn_alive:
        conn.poisoned = True
        return
    if suf and not conn.is_closed and not conn.poisoned and conn.tx_status == b"T":
        try:
            await conn.execute_batch(suf)
        except Exception:  # noqa: BLE001 — poison conn if suffix restore fails
            conn.poisoned = True
        except BaseException:
            conn.poisoned = True
            raise


async def stream_query_batches(
    conn: PgConnection,
    stmt: WireStmt,
    *,
    batch_size: int,
    prefix_stmts: list[WireStmt] | None = None,
    suffix_stmts: list[WireStmt] | None = None,
    on_flush: Callable[[BatchFlushSummary], None] | None = None,
    keep_conn_alive: bool = False,
) -> AsyncGenerator[tuple[tuple[ColumnDesc, ...], list[object]]]:
    """Stream query rows in `batch_size` chunks via libpq chunked rows (`cur.stream`)."""
    from psycopg import AsyncCursor  # noqa: PLC0415
    from psycopg import Error as PsyError  # noqa: PLC0415

    pre, suf = prefix_stmts or [], suffix_stmts or []
    t0, sync_count, total_rows = time.perf_counter_ns(), (2 if pre else 1), 0
    err_holder: list[PgWireError] = []
    pre_infos = await _exec_stream_prefix(conn, pre)
    if (ext_names := conn._batch_ext_names([stmt])) is not None:
        await conn.ensure_ext_types(ext_names)

    use_bin = stmt.result_binary and (0 not in stmt.result_formats)
    norm_p = normalize_params(
        stmt.params, stmt.param_oids, param_types=stmt.param_types, ext_types=conn._ext_types
    )
    cur_cm = _open_stream_cursor(conn._conn, stmt, use_bin=use_bin)
    assert isinstance(cur_cm, AsyncCursor)
    conn._dirty_stream_mode = True
    conn._in_flight = True
    try:
        async with (
            cur_cm as cur,
            aclosing(
                _iter_cursor_chunks(
                    cur,
                    stmt,
                    norm_p,
                    use_bin=use_bin,
                    batch_size=batch_size,
                    keep_conn_alive=keep_conn_alive,
                )
            ) as chunks,
        ):
            async for cols, chunk in chunks:
                total_rows += len(chunk)
                yield cols, chunk
        if suf:
            await conn.execute_batch(suf)
    except PsyError as exc:
        _handle_stream_psy_error(conn, stmt, exc, stmt_index=None, err_holder=err_holder)
    except GeneratorExit:
        await _cleanup_early_stream_exit(conn, suf, keep_conn_alive=keep_conn_alive)
        raise
    except BaseException:
        conn.poisoned = True
        raise
    finally:
        conn._in_flight = False
        conn._queries_run += 1
        conn.touch()
        _emit_stream_flush(
            on_flush,
            stmt=stmt,
            pre_infos=pre_infos,
            suf=suf,
            metrics=(sync_count, total_rows, t0),
            err_info=err_holder[0] if err_holder else None,
        )
