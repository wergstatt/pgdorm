"""Pure-Python async PostgreSQL connection pool engine with lifecycle, stats, and failover."""

import asyncio
import contextlib
import os
import threading
import time
from collections.abc import Awaitable, Callable

from pgdorm.enums import PoolMode
from pgdorm.model import PgdormError
from pgdorm.runtime._primitives._dsn import ParsedDsn, parse_dsn, redact_dsn
from pgdorm.runtime._primitives._engine_helpers import (
    LoopBucket,
    compiled_to_silent_wire,
    hydrate_silent_rows,
    open_raw_connection,
    validate_secret_provider,
)
from pgdorm.runtime._primitives._errors import (
    PoolTimeoutError,
    TooManyRequestsError,
    WireTransportError,
    translate_wire_error,
)
from pgdorm.runtime._primitives._options import (
    PoolConfig,
    PoolStats,
    TelemetryHook,
    WireFlushInfo,
    duration_to_seconds,
)
from pgdorm.runtime._primitives._raw_listener import RawListener
from pgdorm.runtime._primitives._trace import emit_trace_flush
from pgdorm.runtime._primitives._wire import BatchFlushSummary, PgConnection
from pgdorm.runtime._primitives._wire_types import WireStmt, WireStmtResult


class PoolEngine:
    """Async connection pool engine backing Pool, ReadPool, ScopedPool, and DualPool."""

    __slots__ = (
        "_after_connect_adapter",
        "_buckets",
        "_bytes_recv",
        "_bytes_sent",
        "_closed",
        "_config",
        "_conn_bucket",
        "_conns_closed",
        "_conns_opened",
        "_created_pid",
        "_dsn_raw",
        "_errors_total",
        "_listeners",
        "_lock",
        "_max_size",
        "_parsed_dsn",
        "_pool_mode",
        "_prepared_hits",
        "_prepared_misses",
        "_prepared_statements",
        "_queries_executed",
        "_rtts_total",
        "_search_path_sql",
        "_telemetry",
        "_wall_us_total",
        "channel_binding",
        "pool_id",
        "server_version",
        "server_version_num",
        "tls_active",
    )

    def __init__(
        self,
        dsn: str,
        parsed: ParsedDsn,
        *,
        max_size: int,
        search_path_sql: str | None,
        pool_mode: PoolMode,
        prepared_statements: bool,
        config: PoolConfig,
    ) -> None:
        self.pool_id = id(self)
        self._created_pid = os.getpid()
        self._dsn_raw, self._parsed_dsn = dsn, parsed
        self._max_size, self._search_path_sql = max_size, search_path_sql
        self._pool_mode, self._prepared_statements, self._config = (
            pool_mode,
            prepared_statements,
            config,
        )
        self._lock = threading.Lock()
        self._buckets: dict[int, LoopBucket] = {}
        self._conn_bucket: dict[int, LoopBucket] = {}
        self._listeners: set[RawListener] = set()
        self._closed = False
        self._telemetry: TelemetryHook | None = None
        self._after_connect_adapter: (
            Callable[[PgConnection, PoolEngine], Awaitable[None]] | None
        ) = None
        self._conns_opened = self._conns_closed = self._queries_executed = 0
        self._rtts_total = self._prepared_hits = self._prepared_misses = 0
        self._errors_total = self._wall_us_total = self._bytes_sent = self._bytes_recv = 0
        self.server_version, self.server_version_num = "", 0
        self.tls_active = self.channel_binding = False

    @classmethod
    async def create(
        cls,
        dsn: str,
        *,
        max_size: int,
        search_path_sql: str | None,
        pool_mode: PoolMode,
        prepared_statements: bool,
        config: PoolConfig,
        after_connect_adapter: Callable[[PgConnection, PoolEngine], Awaitable[None]] | None = None,
    ) -> PoolEngine:
        validate_secret_provider(config.password, "password")
        validate_secret_provider(config.oauth_token, "oauth_token")
        try:
            parsed = parse_dsn(dsn)
        except ValueError as exc:
            raise WireTransportError(str(exc)) from exc
        engine = cls(
            dsn,
            parsed,
            max_size=max_size,
            search_path_sql=search_path_sql,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
            config=config,
        )
        engine._after_connect_adapter = after_connect_adapter
        conn = await engine._open_connection()
        engine._record_handshake_meta(conn)
        engine._get_loop_bucket().idle.append(conn)
        return engine

    def _prune_stale_buckets_locked(self, active_key: int) -> None:
        for k, b in list(self._buckets.items()):
            if k == active_key:
                continue
            if b.loop.is_closed() or (not b.loop.is_running() and not b.in_use):
                while b.idle:
                    self._close_conn(b.idle.popleft())
                if b.loop.is_closed():
                    self._buckets.pop(k, None)

    def _get_loop_bucket(self) -> LoopBucket:
        loop = asyncio.get_running_loop()
        key = id(loop)
        bucket = self._buckets.get(key)
        if bucket is not None:
            return bucket
        with self._lock:
            self._prune_stale_buckets_locked(key)
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = LoopBucket(loop, self._max_size)
                self._buckets[key] = bucket
            return bucket

    @property
    def dsn(self) -> str:
        return self._dsn_raw

    @property
    def redacted_dsn(self) -> str:
        return redact_dsn(self._dsn_raw)

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def prepared_statements(self) -> bool:
        return self._prepared_statements

    @property
    def search_path_sql(self) -> str | None:
        return self._search_path_sql

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._telemetry = hook

    def _record_handshake_meta(self, conn: PgConnection) -> None:
        hs = conn.handshake
        self.server_version = hs.server_version
        self.server_version_num = hs.server_version_num
        self.tls_active = hs.tls_active
        self.channel_binding = hs.channel_binding

    async def _open_raw_connection(self) -> PgConnection:
        return await open_raw_connection(
            self._parsed_dsn, self._config, prepared_statements=self._prepared_statements
        )

    async def _open_connection(self) -> PgConnection:
        conn = await self._open_raw_connection()
        self._conns_opened += 1
        try:
            if self._pool_mode is not PoolMode.TRANSACTION and self._search_path_sql is not None:
                await conn.execute_batch(
                    [
                        WireStmt(
                            sql=f"SET search_path TO {self._search_path_sql}",
                            cacheable=False,
                            silent=True,
                        )
                    ]
                )
            if self._after_connect_adapter is not None:
                await self._after_connect_adapter(conn, self)
        except BaseException:
            self._close_conn(conn)
            raise
        return conn

    def _close_conn(self, conn: PgConnection) -> None:
        conn.close()
        self._conns_closed += 1

    def _is_conn_expired(self, conn: PgConnection, now: float) -> bool:
        if conn.is_closed or conn.poisoned or conn._in_flight or conn.tx_status != b"I":
            return True
        max_life = duration_to_seconds(self._config.max_lifetime)
        if max_life is not None and (now - conn.created_at) >= max_life:
            return True
        idle_to = duration_to_seconds(self._config.idle_timeout)
        if idle_to is not None and (now - conn.last_used_at) >= idle_to:
            return True
        max_q = self._config.max_queries
        return max_q is not None and conn.queries_run >= max_q

    def _check_fork_guard(self) -> None:
        cur = os.getpid()
        if cur != self._created_pid:
            raise PgdormError(
                f"Pool created in pid {self._created_pid} cannot be reused after os.fork() "
                f"in child pid {cur}; create a new Pool in the child process."
            )

    async def acquire(self) -> PgConnection:
        self._check_fork_guard()
        if self._closed:
            raise WireTransportError("Pool is closed")
        bucket = self._get_loop_bucket()
        max_wait = self._config.max_waiting
        if max_wait is not None and bucket.sem.locked() and bucket.waiters >= max_wait:
            raise TooManyRequestsError(
                f"Pool wait queue full (max_waiting={max_wait}, max_size={self._max_size})"
            )
        bucket.waiters += 1
        try:
            timeout = duration_to_seconds(self._config.acquire_timeout)
            if timeout is not None:
                try:
                    await asyncio.wait_for(bucket.sem.acquire(), timeout=timeout)
                except TimeoutError as exc:
                    raise PoolTimeoutError(
                        f"Timed out after {timeout:.3f}s waiting for a pool connection"
                    ) from exc
            else:
                await bucket.sem.acquire()
        finally:
            bucket.waiters -= 1

        try:
            conn = await self._checkout_healthy_conn(bucket)
        except BaseException:
            bucket.sem.release()
            raise
        bucket.in_use.add(conn)
        self._conn_bucket[id(conn)] = bucket
        return conn

    async def _checkout_healthy_conn(self, bucket: LoopBucket) -> PgConnection:
        now = time.monotonic()
        while bucket.idle:
            conn = bucket.idle.popleft()
            if self._is_conn_expired(conn, now):
                self._close_conn(conn)
                continue
            if self._config.test_before_acquire and not await self._ping_conn(conn):
                self._close_conn(conn)
                continue
            return conn
        return await self._open_connection()

    async def _ping_conn(self, conn: PgConnection) -> bool:
        try:
            await conn.execute_batch([WireStmt(sql="SELECT 1", cacheable=False, silent=True)])
        except BaseException:  # noqa: BLE001 — broken idle connection is discarded cleanly
            return False
        return True

    def release(self, conn: PgConnection) -> None:
        bucket = self._conn_bucket.pop(id(conn), None)
        if bucket is not None:
            bucket.in_use.discard(conn)
        now = time.monotonic()
        if self._closed or bucket is None or self._is_conn_expired(conn, now):
            self._close_conn(conn)
        else:
            conn.touch()
            bucket.idle.append(conn)
        if bucket is not None:
            bucket.sem.release()

    def _record_stats(self, summary: BatchFlushSummary) -> WireFlushInfo:
        with self._lock:
            self._rtts_total += summary.sync_count
            self._queries_executed += len(summary.statements)
            self._bytes_sent += summary.bytes_sent
            self._bytes_recv += summary.bytes_recv
            self._wall_us_total += summary.wall_us
            hits = sum(1 for st in summary.statements if st.prepared_hit)
            self._prepared_hits += hits
            self._prepared_misses += len(summary.statements) - hits
            if summary.error_sqlstate is not None:
                self._errors_total += 1
        return WireFlushInfo(
            sync_count=summary.sync_count,
            bytes_sent=summary.bytes_sent,
            bytes_recv=summary.bytes_recv,
            wall_us=summary.wall_us,
            statements=summary.statements,
            error_sqlstate=summary.error_sqlstate,
            error_message=summary.error_message,
        )

    def record_flush(self, summary: BatchFlushSummary) -> None:
        info = self._record_stats(summary)
        emit_trace_flush(self.pool_id, info)
        if self._telemetry is not None:
            self._telemetry.on_flush(info)

    def stats(self) -> PoolStats:
        with self._lock:
            buckets = tuple(self._buckets.values())
            idle = sum(len(b.idle) for b in buckets)
            in_use = sum(len(b.in_use) for b in buckets)
            return PoolStats(
                max_size=self._max_size,
                connections_open=idle + in_use,
                connections_idle=idle,
                connections_in_use=in_use,
                connections_opened=self._conns_opened,
                connections_closed=self._conns_closed,
                queries_executed=self._queries_executed,
                rtts_total=self._rtts_total,
                prepared_hits=self._prepared_hits,
                prepared_misses=self._prepared_misses,
                errors_total=self._errors_total,
                wall_us_total=self._wall_us_total,
                bytes_sent_total=self._bytes_sent,
                bytes_recv_total=self._bytes_recv,
            )

    def drain(self) -> None:
        with self._lock:
            for b in self._buckets.values():
                while b.idle:
                    self._close_conn(b.idle.popleft())

    async def open_listener(
        self, channels: list[str], *, auto_reconnect: bool = False
    ) -> RawListener:
        self._check_fork_guard()
        if self._pool_mode is PoolMode.TRANSACTION:
            raise RuntimeError("LISTEN requires pool_mode='direct'")
        conn = await self._open_raw_connection()
        listener = RawListener(
            conn,
            channels,
            connect_fn=self._open_raw_connection,
            auto_reconnect=auto_reconnect,
            on_close=self._listeners.discard,
        )
        self._listeners.add(listener)
        try:
            await listener.subscribe_initial()
        except BaseException:
            await listener.close()
            raise
        return listener

    async def deallocate_all(self) -> None:
        conn = await self.acquire()
        try:
            await conn.execute_batch([WireStmt(sql="DEALLOCATE ALL", cacheable=False, silent=True)])
        finally:
            self.release(conn)

    async def debug_leave_conn_in_tx(self) -> None:
        conn = await self.acquire()
        try:
            await conn.execute_batch([WireStmt(sql="BEGIN", cacheable=False, silent=True)])
        finally:
            self.release(conn)

    async def execute_silent(self, stmts: list[WireStmt]) -> list[WireStmtResult]:
        conn = await self.acquire()
        try:
            silent_stmts = [
                WireStmt(
                    sql=s.sql,
                    params=s.params,
                    param_formats=s.param_formats,
                    param_oids=s.param_oids,
                    result_binary=s.result_binary,
                    op_tag=None,
                    cacheable=False,
                    silent=True,
                )
                for s in stmts
            ]
            return await conn.execute_batch(silent_stmts)
        except BaseException as exc:
            raise translate_wire_error(exc) from exc
        finally:
            self.release(conn)

    async def execute_compiled_silent(
        self, compiled: object
    ) -> tuple[list[tuple[object, ...]], int]:
        res_list = await self.execute_silent([compiled_to_silent_wire(compiled)])
        if not res_list:
            return [], 0
        r0 = res_list[0]
        return hydrate_silent_rows(r0.raw_rows, r0.columns), r0.rows_affected

    async def close(self) -> None:
        self._closed = True
        for listener in list(self._listeners):
            with contextlib.suppress(OSError):
                listener.force_close()
        self._listeners.clear()
        self.drain()
        with self._lock:
            for b in self._buckets.values():
                for conn in list(b.in_use):
                    with contextlib.suppress(OSError):
                        conn.close()
            self._buckets.clear()
            self._conn_bucket.clear()
