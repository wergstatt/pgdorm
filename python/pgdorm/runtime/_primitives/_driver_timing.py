"""Opt-in per-statement pipeline arrival timing and cold pipeline error helpers."""

import asyncio
import contextlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pgdorm.runtime._primitives._wire_types import (
    BatchFlushSummary,
    PgWireError,
    WireStmt,
    WireStmtResult,
    _DescCursorProto,
    _PsyErrorProto,
    build_exec_infos,
    emit_flush,
)


class _PrepMapProto(Protocol):
    def __len__(self) -> int: ...
    def __contains__(self, key: object, /) -> bool: ...
    def clear(self) -> None: ...


class _PrepManagerProto(Protocol):
    prepare_threshold: int | None
    prepared_max: int
    last_hit: bool

    @property
    def _names(self) -> _PrepMapProto: ...
    @property
    def _counts(self) -> _PrepMapProto: ...
    @property
    def _to_flush(self) -> _PrepMapProto: ...

    def clear(self) -> bool: ...


class _CursorProto(_DescCursorProto, Protocol):
    @property
    def rowcount(self) -> int: ...
    @property
    def statusmessage(self) -> str | None: ...

    @property
    def row_factory(self) -> object: ...
    @row_factory.setter
    def row_factory(
        self,
        value: Callable[[_DescCursorProto], Callable[[Sequence[object]], object]],
    ) -> None: ...
    async def fetchall(self) -> list[object]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class TimedBurstContext:
    """Internal connection callbacks needed to run a timed pipeline burst."""

    dirty_stream_mode: bool
    tx_status: bytes
    use_prepared: Callable[[WireStmt], bool]
    sql_utf8: Callable[[str], bytes]
    prep_mgr: _PrepManagerProto
    on_poison: Callable[[], None]


def unwrap_pipeline_aborted(exc: _PsyErrorProto) -> _PsyErrorProto:
    """Recover the root PG error when psycopg's pipeline _exit_gen finally clobbers it."""
    if exc.sqlstate:
        return exc
    from psycopg import Error as PsyError  # noqa: PLC0415
    from psycopg.errors import OperationalError, PipelineAborted  # noqa: PLC0415

    if not isinstance(exc, PipelineAborted) and not (
        isinstance(exc, OperationalError) and "exit pipeline mode" in str(exc)
    ):
        return exc
    cur: BaseException | None = exc.__cause__ or exc.__context__
    while cur is not None:
        if isinstance(cur, PsyError) and cur.sqlstate:
            return cur
        cur = cur.__cause__ or cur.__context__
    return exc


def find_failed_cursor_index(cursors: Sequence[_DescCursorProto]) -> int:
    """Return index of first failed cursor in a pipeline burst."""
    from psycopg import pq  # noqa: PLC0415 — lazy driver import

    for idx, cur in enumerate(cursors):
        pgres = cur.pgresult
        if pgres is None or pgres.status == pq.ExecStatus.FATAL_ERROR:
            return idx
    return max(0, len(cursors) - 1)


def compute_stmt_wall_us(
    t0_ns: int,
    cursors: Sequence[object],
    arrival_ns: dict[int, int],
    *,
    total_wall_us: int,
) -> tuple[int | None, ...]:
    """Compute per-statement arrival deltas (microseconds) from flush start."""
    if not cursors:
        return ()
    if len(cursors) == 1 and not arrival_ns:
        return (total_wall_us,)
    out: list[int | None] = []
    prev_ns = t0_ns
    for cur in cursors:
        arr = arrival_ns.get(id(cur))
        if arr is None:
            out.append(None)
            continue
        delta_us = max(0, (arr - prev_ns) // 1000)
        prev_ns = max(prev_ns, arr)
        out.append(delta_us)
    return tuple(out)


async def send_timed_pipeline_burst(
    conn: object,
    stmts: list[WireStmt],
    prepared_params: list[tuple[object, ...] | None],
    cursors: list[_CursorProto],
    hits: list[bool],
    ctx: TimedBurstContext,
) -> dict[int, int]:
    """Send a pipeline burst with per-statement flush requests and arrival timestamps."""
    from psycopg import AsyncConnection  # noqa: PLC0415 — lazy driver import
    from psycopg._pipeline_base import PendingResult  # noqa: PLC0415
    from psycopg.pq.abc import PGresult  # noqa: PLC0415

    assert isinstance(conn, AsyncConnection)
    arrival_ns: dict[int, int] = {}
    try:
        async with conn.pipeline() as pipe:
            orig_process = pipe._process_results

            def _timed_process(queued: PendingResult, results: list[PGresult]) -> None:
                if queued is not None:
                    arrival_ns[id(queued[0])] = time.perf_counter_ns()
                orig_process(queued, results)

            object.__setattr__(pipe, "_process_results", _timed_process)
            if ctx.dirty_stream_mode and ctx.tx_status != b"E":
                await conn.cursor().execute(b"", prepare=False)
            for stmt, norm_p in zip(stmts, prepared_params, strict=True):
                use_bin = stmt.result_binary and (0 not in stmt.result_formats)
                use_prep = ctx.use_prepared(stmt)
                cur = conn.cursor(binary=use_bin)
                cursors.append(cur)
                ctx.prep_mgr.last_hit = False
                await cur.execute(
                    ctx.sql_utf8(stmt.sql),
                    norm_p,
                    prepare=None if use_prep else False,
                    binary=use_bin,
                )
                hits.append(ctx.prep_mgr.last_hit if use_prep else False)
                pipe.command_queue.append(conn.pgconn.send_flush_request)
    except asyncio.CancelledError:
        ctx.on_poison()
        with contextlib.suppress(Exception):
            await conn.cancel_safe(timeout=0.5)
        raise
    return arrival_ns


def is_stmt_prepared(
    prep_mgr: _PrepManagerProto,
    sql_bytes: bytes,
    param_oids: tuple[int, ...],
    norm_p: tuple[object, ...] | None,
) -> bool:
    """Return True when `(sql_bytes, param_oids)` is already prepared with zero pending flushes."""
    if prep_mgr._to_flush:
        return False
    if norm_p is None:
        return (sql_bytes, ()) in prep_mgr._names
    if len(param_oids) != len(norm_p):
        return False
    for oid, val in zip(param_oids, norm_p, strict=True):
        if (oid == 0 and val is not None and type(val) is not str) or (oid != 0 and val is None):
            return False
    return (sql_bytes, param_oids) in prep_mgr._names


def make_tracking_prepare_manager(*, threshold: int | None, cap: int) -> _PrepManagerProto:
    """Create a psycopg PrepareManager that records hit/miss per statement."""
    from psycopg._preparing import Prepare, PrepareManager  # noqa: PLC0415 — lazy driver import
    from psycopg._queries import PostgresQuery  # noqa: PLC0415

    class _TrackingPrepareManager(PrepareManager):
        def __init__(self) -> None:
            super().__init__()
            self.prepare_threshold = threshold
            self.prepared_max = cap
            self.last_hit = False

        def get(self, query: PostgresQuery, prepare: bool | None = None) -> tuple[Prepare, bytes]:
            prep, name = super().get(query, prepare=prepare)
            self.last_hit = prep is Prepare.YES
            return prep, name

        def clear(self) -> bool:
            self._counts.clear()
            if not self._names:
                return False
            old_names = list(self._names.values())
            self._names.clear()
            self._to_flush.clear()
            self._to_flush.extend(old_names)
            return True

    return _TrackingPrepareManager()


def emit_timed_batch_flush(
    on_flush: Callable[[BatchFlushSummary], None],
    stmts: list[WireStmt],
    hits: list[bool],
    results: list[WireStmtResult],
    *,
    t0_ns: int,
    cursors: Sequence[object],
    arrival_ns: dict[int, int] | None,
    err_info: PgWireError | None,
) -> None:
    """Compute wall time (and optional per-statement deltas) and emit flush telemetry."""
    wall_us = max(1, (time.perf_counter_ns() - t0_ns) // 1000)
    stmt_us = (
        compute_stmt_wall_us(t0_ns, cursors, arrival_ns, total_wall_us=wall_us)
        if arrival_ns is not None
        else None
    )
    emit_flush(
        on_flush, build_exec_infos(stmts, hits, results, stmt_wall_us=stmt_us), wall_us, err_info
    )
