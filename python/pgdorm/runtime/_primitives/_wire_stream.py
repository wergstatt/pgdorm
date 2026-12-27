"""1-RTT streaming query and binary/text COPY IN operations over PgConnection."""

import time
from collections.abc import AsyncIterator, Callable

from pgdorm.runtime._primitives import _wire_proto as wp
from pgdorm.runtime._primitives._wire import (
    BatchFlushSummary,
    PgConnection,
    PgWireError,
    PreparedEntry,
)
from pgdorm.runtime._primitives._wire_types import (
    ColumnDesc,
    ExecutedStmtInfo,
    WireStmt,
    parse_command_tag_rows,
    parse_error_fields,
)


class _StreamState:
    __slots__ = ("batch", "cur_cols", "finished", "first_err", "idx", "total_rows")

    def __init__(self) -> None:
        self.idx = 0
        self.cur_cols: tuple[ColumnDesc, ...] = ()
        self.batch: list[bytes] = []
        self.total_rows = 0
        self.first_err: PgWireError | None = None
        self.finished = False


def _resolve_cols(
    entry: PreparedEntry | None, cur_cols: tuple[ColumnDesc, ...]
) -> tuple[ColumnDesc, ...]:
    if cur_cols:
        return cur_cols
    return entry.columns if entry is not None and entry.columns else ()


def _step_stream_msg(
    tag: int,
    payload: bytes,
    entry: PreparedEntry | None,
    *,
    is_target: bool,
    batch_size: int,
    st: _StreamState,
) -> tuple[tuple[ColumnDesc, ...], list[bytes]] | None:
    if tag == wp.TAG_ROW_DESCRIPTION:
        st.cur_cols = wp.parse_row_description(payload)
        if entry is not None:
            entry.columns = st.cur_cols
        return None
    if tag == wp.TAG_NO_DATA:
        st.cur_cols = ()
        if entry is not None:
            entry.columns = ()
        return None
    if tag == wp.TAG_DATA_ROW and is_target:
        st.batch.append(payload)
        st.total_rows += 1
        if len(st.batch) >= batch_size:
            out = (_resolve_cols(entry, st.cur_cols), st.batch)
            st.batch = []
            return out
        return None
    if tag in (wp.TAG_COMMAND_COMPLETE, wp.TAG_EMPTY_QUERY):
        out_final: tuple[tuple[ColumnDesc, ...], list[bytes]] | None = None
        if is_target and st.batch:
            out_final = (_resolve_cols(entry, st.cur_cols), st.batch)
            st.batch = []
        st.idx += 1
        st.cur_cols = ()
        return out_final
    return None


async def _read_stream_loop(
    proto: wp.PgWireProtocol,
    all_stmts: list[WireStmt],
    planned: list[tuple[PreparedEntry | None, bool, bool]],
    target_idx: int,
    batch_size: int,
    st: _StreamState,
) -> AsyncIterator[tuple[tuple[ColumnDesc, ...], list[bytes]]]:
    n_stmts = len(all_stmts)
    while True:
        tag, payload = await proto.read_message()
        if tag == wp.TAG_READY_FOR_QUERY:
            st.finished = True
            return
        if tag == wp.TAG_ERROR:
            if st.first_err is None:
                e_idx = min(st.idx, n_stmts - 1)
                e_stmt = all_stmts[e_idx]
                st.first_err = PgWireError(
                    parse_error_fields(payload),
                    stmt_index=e_idx,
                    sql=e_stmt.sql,
                    op_tag=e_stmt.op_tag,
                )
            continue
        if st.first_err is not None or st.idx >= n_stmts:
            continue
        chunk = _step_stream_msg(
            tag,
            payload,
            planned[st.idx][0],
            is_target=st.idx == target_idx,
            batch_size=batch_size,
            st=st,
        )
        if chunk is not None:
            yield chunk


def _emit_stream_flush(
    on_flush: Callable[[BatchFlushSummary], None] | None,
    all_stmts: list[WireStmt],
    planned: list[tuple[PreparedEntry | None, bool, bool]],
    target_idx: int,
    st: _StreamState,
    metrics: tuple[int, int, int],
) -> None:
    if on_flush is None:
        return
    bytes_sent, bytes_recv, wall_us = metrics
    infos = tuple(
        ExecutedStmtInfo(
            sql=s.sql,
            op_tag=s.op_tag,
            shape_hash=s.shape_hash or 0,
            prepared_hit=planned[i][1],
            rows=st.total_rows if i == target_idx else 0,
            rows_affected=st.total_rows if i == target_idx else 0,
        )
        for i, s in enumerate(all_stmts)
        if not s.silent
    )
    on_flush(
        BatchFlushSummary(
            sync_count=1,
            bytes_sent=bytes_sent,
            bytes_recv=bytes_recv,
            wall_us=wall_us,
            statements=infos,
            error_sqlstate=st.first_err.fields.sqlstate if st.first_err else None,
            error_message=st.first_err.fields.message if st.first_err else None,
        )
    )


async def stream_query_batches(
    conn: PgConnection,
    stmt: WireStmt,
    *,
    batch_size: int,
    prefix_stmts: list[WireStmt] | None = None,
    suffix_stmts: list[WireStmt] | None = None,
    on_flush: Callable[[BatchFlushSummary], None] | None = None,
    keep_conn_alive: bool = False,
) -> AsyncIterator[tuple[tuple[ColumnDesc, ...], list[bytes]]]:
    """Execute a query in 1 RTT and yield `(columns, raw_rows)` batches incrementally."""
    t0 = time.perf_counter_ns()
    proto = conn._proto
    tx0, rx0 = proto.bytes_sent, proto.bytes_recv
    pre = prefix_stmts or []
    all_stmts = [*pre, stmt, *(suffix_stmts or [])]
    target_idx = len(pre)
    out, planned, new_keys = conn.plan_batch_frames(all_stmts)

    st = _StreamState()
    conn._in_flight = True
    try:
        proto.send(out)
        async for item in _read_stream_loop(proto, all_stmts, planned, target_idx, batch_size, st):
            yield item
    except BaseException:
        if not st.finished and not keep_conn_alive:
            conn.poisoned = True
        raise
    finally:
        if not st.finished and not conn.poisoned:
            await conn.drain_to_ready()
        conn._in_flight = False
        conn._queries_run += sum(1 for s in all_stmts if not s.silent)
        conn.touch()
        metrics = (
            proto.bytes_sent - tx0,
            proto.bytes_recv - rx0,
            max(1, (time.perf_counter_ns() - t0) // 1000),
        )
        _emit_stream_flush(on_flush, all_stmts, planned, target_idx, st, metrics)
    if st.first_err is not None:
        for k in new_keys:
            conn._cache.pop(k, None)
        if st.first_err.fields.sqlstate in ("0A000", "26000"):
            conn.clear_prepared_cache()
        raise st.first_err


async def _wait_copy_in_ready(proto: wp.PgWireProtocol, copy_sql: str) -> PgWireError | None:
    first_err: PgWireError | None = None
    while True:
        tag, payload = await proto.read_message()
        if tag == wp.TAG_COPY_IN_RESPONSE:
            return None
        if tag == wp.TAG_ERROR and first_err is None:
            first_err = PgWireError(parse_error_fields(payload), sql=copy_sql)
        elif tag == wp.TAG_READY_FOR_QUERY:
            return first_err


async def _finish_copy_in(
    proto: wp.PgWireProtocol, copy_sql: str
) -> tuple[int, PgWireError | None]:
    rows_copied = 0
    first_err: PgWireError | None = None
    while True:
        tag, payload = await proto.read_message()
        if tag == wp.TAG_COMMAND_COMPLETE:
            cmd = payload.rstrip(b"\x00").decode("utf-8", errors="replace")
            rows_copied = parse_command_tag_rows(cmd)
        elif tag == wp.TAG_ERROR and first_err is None:
            first_err = PgWireError(parse_error_fields(payload), sql=copy_sql)
        elif tag == wp.TAG_READY_FOR_QUERY:
            return rows_copied, first_err


async def execute_copy_in(
    conn: PgConnection,
    copy_sql: str,
    chunks: list[bytes],
    *,
    on_flush: Callable[[BatchFlushSummary], None] | None = None,
) -> int:
    """Execute COPY ... FROM STDIN streaming binary or text chunks."""
    t0 = time.perf_counter_ns()
    proto = conn._proto
    tx0, rx0 = proto.bytes_sent, proto.bytes_recv
    conn._in_flight = True
    first_err: PgWireError | None = None
    rows_copied = 0
    try:
        proto.send(wp.pack_frame(ord("Q"), copy_sql.encode("utf-8") + b"\x00"))
        first_err = await _wait_copy_in_ready(proto, copy_sql)
        if first_err is None:
            for chunk in chunks:
                proto.send(wp.pack_frame(ord("d"), chunk))
            proto.send(wp.COPY_DONE_FRAME)
            rows_copied, first_err = await _finish_copy_in(proto, copy_sql)
    except BaseException:
        conn.poisoned = True
        raise
    finally:
        conn._in_flight = False
        conn._queries_run += 1
        conn.touch()
        if on_flush is not None:
            on_flush(
                BatchFlushSummary(
                    sync_count=1,
                    bytes_sent=proto.bytes_sent - tx0,
                    bytes_recv=proto.bytes_recv - rx0,
                    wall_us=max(1, (time.perf_counter_ns() - t0) // 1000),
                    statements=(
                        ExecutedStmtInfo(
                            sql=copy_sql,
                            op_tag=None,
                            prepared_hit=False,
                            rows_affected=rows_copied,
                        ),
                    ),
                    error_sqlstate=first_err.fields.sqlstate if first_err else None,
                    error_message=first_err.fields.message if first_err else None,
                )
            )
    if first_err is not None:
        raise first_err
    return rows_copied
