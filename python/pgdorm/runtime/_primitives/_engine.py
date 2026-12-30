"""Async PostgreSQL connection pool engine over psycopg 3.3+ with lifecycle & stats."""

import asyncio
import contextlib
import inspect
import itertools
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.enums import PoolMode
from pgdorm.model import PgdormError, quote_ident
from pgdorm.runtime._primitives._codecs_oids import resolve_param_oids
from pgdorm.runtime._primitives._driver_conn import PgConnection, PgConnOptions
from pgdorm.runtime._primitives._driver_listener import RawListener
from pgdorm.runtime._primitives._errors import (
    PoolTimeoutError,
    TooManyRequestsError,
    WireTransportError,
    reraise_wire_error,
)
from pgdorm.runtime._primitives._ext_types import ExtensionTypeRegistry
from pgdorm.runtime._primitives._options import (
    DurationArg,
    PoolConfig,
    PoolStats,
    TelemetryHook,
    WireFlushInfo,
    duration_to_seconds,
    validate_duration,
)
from pgdorm.runtime._primitives._trace import (
    active_tx_meta,
    emit_trace_flush,
    trace_wants_per_stmt_timing,
)
from pgdorm.runtime._primitives._wire_types import (
    BatchFlushSummary,
    WireStmt,
    WireStmtResult,
    redact_dsn,
)

_LOG = logging.getLogger(__name__)


class LoopBucket:
    """Event-loop-bound semaphore and connection queues for multi-loop & free-threaded safety."""

    __slots__ = ("idle", "in_use", "loop", "sem", "waiters")

    def __init__(self, loop: asyncio.AbstractEventLoop, max_size: int) -> None:
        self.loop = loop
        self.sem = asyncio.Semaphore(max_size)
        self.idle: deque[PgConnection] = deque()
        self.in_use: set[PgConnection] = set()
        self.waiters = 0


def _wake_closed_bucket(bucket: LoopBucket, waiters: int) -> None:
    if waiters <= 0 or bucket.loop.is_closed():
        return
    for _ in range(waiters):
        with contextlib.suppress(RuntimeError):
            bucket.loop.call_soon_threadsafe(bucket.sem.release)


@runtime_checkable
class _CompiledSqlProto(Protocol):
    sql: str


@runtime_checkable
class _HasParamsProto(Protocol):
    params: Sequence[object]


@runtime_checkable
class _HasParamTypesProto(Protocol):
    param_types: Sequence[str]


@runtime_checkable
class _HasParamOidsProto(Protocol):
    param_oids: Sequence[int]


def compiled_to_silent_wire(compiled: object) -> WireStmt:
    sql = compiled.sql if isinstance(compiled, _CompiledSqlProto) else ""
    params_in = compiled.params if isinstance(compiled, _HasParamsProto) else ()
    param_types = compiled.param_types if isinstance(compiled, _HasParamTypesProto) else ()
    param_oids_raw = compiled.param_oids if isinstance(compiled, _HasParamOidsProto) else ()
    return WireStmt(
        sql=sql,
        params=tuple(params_in),
        param_oids=resolve_param_oids(len(params_in), param_oids_raw, param_types),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


def make_silent_wire_stmts(stmts: list[WireStmt]) -> list[WireStmt]:
    return [
        WireStmt(
            sql=s.sql,
            params=s.params,
            param_oids=s.param_oids,
            result_binary=s.result_binary,
            cacheable=False,
            silent=True,
        )
        for s in stmts
    ]


def format_search_path(search_path: str | list[str] | tuple[str, ...] | None) -> str | None:
    if search_path is None:
        return None
    if isinstance(search_path, str):
        return f"{quote_ident(search_path)}, public"
    if not search_path:
        return None
    return ", ".join(quote_ident(s) for s in search_path)


async def resolve_secret(provider: object) -> str | None:
    if provider is None:
        return None
    if isinstance(provider, str):
        return provider
    if callable(provider):
        res = provider()
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, str):
            return res
        raise TypeError(f"Credential provider must return str, got {type(res).__name__}")
    raise TypeError(
        f"password must be str or callable returning str, got {type(provider).__name__}"
    )


def validate_secret_provider(provider: object, name: str) -> None:
    if provider is not None and not isinstance(provider, str) and not callable(provider):
        raise TypeError(f"{name} must be a str or callable, got {type(provider).__name__}")


async def open_raw_connection(
    dsn: str,
    config: PoolConfig,
    *,
    prepared_statements: bool,
    ext_types: ExtensionTypeRegistry | None = None,
) -> PgConnection:
    pw = await resolve_secret(config.password)
    opts = PgConnOptions(
        password=pw,
        application_name=config.application_name,
        startup_timeout_options=config.startup_timeout_options(),
        prepared_statements=prepared_statements,
        prepare_threshold=config.prepare_threshold,
        stmt_cache_capacity=config.stmt_cache_capacity,
        ext_types=ext_types,
    )
    return await PgConnection.connect(dsn, opts)


@runtime_checkable
class _PerStmtTimingHook(Protocol):
    per_statement_timing: bool


class PoolEngine:
    """Async connection pool engine backing Pool, ReadPool, ScopedPool, and DualPool."""

    __slots__ = (
        "_after_connect_adapter",
        "_buckets",
        "_close_waiters",
        "_closed",
        "_config",
        "_conn_bucket",
        "_conns_closed",
        "_conns_opened",
        "_created_pid",
        "_dsn_raw",
        "_errors_total",
        "_ext_types",
        "_listeners",
        "_lock",
        "_max_size",
        "_per_stmt_timing",
        "_pool_mode",
        "_prepared_hits",
        "_prepared_misses",
        "_prepared_statements",
        "_queries_executed",
        "_rtts_total",
        "_search_path_sql",
        "_telemetry",
        "_telemetry_error_logged",
        "_wall_us_total",
        "channel_binding",
        "pool_id",
        "server_version",
        "server_version_num",
        "tls_active",
    )

    _id_seq = itertools.count(1)

    def __init__(
        self,
        dsn: str,
        *,
        max_size: int,
        search_path_sql: str | None,
        pool_mode: PoolMode,
        prepared_statements: bool,
        config: PoolConfig,
    ) -> None:
        self.pool_id = next(self._id_seq)
        self._created_pid = os.getpid()
        self._dsn_raw = dsn
        self._max_size, self._search_path_sql = max_size, search_path_sql
        self._pool_mode, self._prepared_statements, self._config = (
            pool_mode,
            prepared_statements,
            config,
        )
        self._lock = threading.Lock()
        self._ext_types = ExtensionTypeRegistry()
        self._buckets: dict[int, LoopBucket] = {}
        self._conn_bucket: dict[int, LoopBucket] = {}
        self._listeners: set[RawListener] = set()
        self._close_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._closed = False
        self._telemetry: TelemetryHook | None = None
        self._per_stmt_timing = False
        self._telemetry_error_logged = False
        self._after_connect_adapter: (
            Callable[[PgConnection, PoolEngine], Awaitable[None]] | None
        ) = None
        self._conns_opened = self._conns_closed = self._queries_executed = 0
        self._rtts_total = self._prepared_hits = self._prepared_misses = 0
        self._errors_total = self._wall_us_total = 0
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
        if not isinstance(dsn, str) or not dsn.strip():
            raise WireTransportError(f"Invalid PostgreSQL DSN: {dsn!r}")
        engine = cls(
            dsn,
            max_size=max_size,
            search_path_sql=search_path_sql,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
            config=config,
        )
        engine._after_connect_adapter = after_connect_adapter
        conn = await engine._open_connection()
        engine._record_handshake_meta(conn)
        bucket = engine._get_loop_bucket()
        with engine._lock:
            bucket.idle.append(conn)
        return engine

    def _prune_stale_buckets_locked(self, active_key: int) -> None:
        for k, b in list(self._buckets.items()):
            if k == active_key:
                continue
            if b.loop.is_closed() or (not b.loop.is_running() and not b.in_use):
                while b.idle:
                    self._close_conn_locked(b.idle.popleft())
                if b.loop.is_closed():
                    self._buckets.pop(k, None)

    def _get_loop_bucket_locked(self, loop: asyncio.AbstractEventLoop) -> LoopBucket:
        key = id(loop)
        bucket = self._buckets.get(key)
        if bucket is None:
            self._prune_stale_buckets_locked(key)
            bucket = LoopBucket(loop, self._max_size)
            self._buckets[key] = bucket
        return bucket

    def _get_loop_bucket(self) -> LoopBucket:
        loop = asyncio.get_running_loop()
        with self._lock:
            return self._get_loop_bucket_locked(loop)

    def _enter_acquire_wait(self) -> tuple[LoopBucket, float | None]:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._closed:
                raise WireTransportError("Pool is closed")
            bucket = self._get_loop_bucket_locked(loop)
            max_wait = self._config.max_waiting
            if max_wait is not None and bucket.sem.locked() and bucket.waiters >= max_wait:
                raise TooManyRequestsError(
                    f"Pool wait queue full (max_waiting={max_wait}, max_size={self._max_size})"
                )
            bucket.waiters += 1
        return bucket, duration_to_seconds(self._config.acquire_timeout)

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
        with self._lock:
            self._telemetry = hook
            self._per_stmt_timing = isinstance(hook, _PerStmtTimingHook) and bool(
                hook.per_statement_timing
            )
            self._telemetry_error_logged = False

    def wants_per_stmt_timing(self) -> bool:
        return self._per_stmt_timing or trace_wants_per_stmt_timing(self.pool_id)

    def _record_handshake_meta(self, conn: PgConnection) -> None:
        hs = conn.handshake
        self.server_version = hs.server_version
        self.server_version_num = hs.server_version_num
        self.tls_active = hs.tls_active
        self.channel_binding = hs.channel_binding

    async def _open_raw_connection(self) -> PgConnection:
        return await open_raw_connection(
            self._dsn_raw,
            self._config,
            prepared_statements=self._prepared_statements,
            ext_types=self._ext_types,
        )

    async def _open_connection(self) -> PgConnection:
        conn = await self._open_raw_connection()
        with self._lock:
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

    def _close_conn_locked(self, conn: PgConnection) -> None:
        if conn._closed:
            return
        conn.close()
        self._conns_closed += 1

    def _close_conn(self, conn: PgConnection) -> None:
        with self._lock:
            self._close_conn_locked(conn)

    def _is_conn_expired(self, conn: PgConnection, now: float, *, check_idle: bool = True) -> bool:
        if conn.is_closed or conn.poisoned or conn._in_flight or conn.tx_status != b"I":
            return True
        max_life = duration_to_seconds(self._config.max_lifetime)
        if max_life is not None and (now - conn.created_at) >= max_life:
            return True
        if check_idle:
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
        bucket, timeout = self._enter_acquire_wait()
        try:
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
            with self._lock:
                bucket.waiters -= 1

        if self._closed:
            bucket.sem.release()
            raise WireTransportError("Pool is closed")

        try:
            conn = await self._checkout_healthy_conn(bucket)
        except BaseException:
            bucket.sem.release()
            raise
        with self._lock:
            if self._closed:
                self._close_conn_locked(conn)
                bucket.sem.release()
                raise WireTransportError("Pool is closed")
            bucket.in_use.add(conn)
            self._conn_bucket[id(conn)] = bucket
        return conn

    def _pop_idle_conn(self, bucket: LoopBucket) -> PgConnection | None:
        with self._lock:
            return bucket.idle.popleft() if bucket.idle else None

    async def _checkout_healthy_conn(self, bucket: LoopBucket) -> PgConnection:
        now = time.monotonic()
        while (conn := self._pop_idle_conn(bucket)) is not None:
            if self._is_conn_expired(conn, now) or not conn.is_socket_alive():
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
        except Exception:  # noqa: BLE001 — broken idle connection is discarded cleanly
            return False
        except BaseException:
            self._close_conn(conn)
            raise
        return True

    def _notify_close_waiters(
        self, waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]
    ) -> None:
        for ev_loop, ev in waiters:
            if not ev_loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    ev_loop.call_soon_threadsafe(ev.set)

    def release(self, conn: PgConnection) -> None:
        now = time.monotonic()
        notify_closed: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        with self._lock:
            bucket = self._conn_bucket.pop(id(conn), None)
            if bucket is not None:
                bucket.in_use.discard(conn)
            if self._closed or bucket is None or self._is_conn_expired(conn, now, check_idle=False):
                self._close_conn_locked(conn)
            else:
                conn.touch()
                bucket.idle.append(conn)
            if (
                self._closed
                and self._close_waiters
                and not any(b.in_use for b in self._buckets.values())
            ):
                notify_closed = list(self._close_waiters)
                self._close_waiters.clear()
        if bucket is not None:
            bucket.sem.release()
        self._notify_close_waiters(notify_closed)

    def _record_stats(self, summary: BatchFlushSummary) -> WireFlushInfo:
        with self._lock:
            self._rtts_total += summary.sync_count
            self._queries_executed += len(summary.statements)
            self._wall_us_total += summary.wall_us
            hits = sum(1 for st in summary.statements if st.prepared_hit)
            self._prepared_hits += hits
            self._prepared_misses += len(summary.statements) - hits
            if summary.error_sqlstate is not None:
                self._errors_total += 1
        tx_meta = active_tx_meta()
        return WireFlushInfo(
            sync_count=summary.sync_count,
            wall_us=summary.wall_us,
            statements=summary.statements,
            tx_id=tx_meta[0] if tx_meta is not None else None,
            attempt=tx_meta[1] if tx_meta is not None else None,
            error_sqlstate=summary.error_sqlstate,
            error_message=summary.error_message,
        )

    def _log_telemetry_error(self, hook: TelemetryHook) -> None:
        with self._lock:
            if self._telemetry_error_logged:
                return
            self._telemetry_error_logged = True
        _LOG.exception("Telemetry hook %r failed during on_flush()", hook)

    def record_flush(self, summary: BatchFlushSummary) -> None:
        info = self._record_stats(summary)
        emit_trace_flush(self.pool_id, info)
        hook = self._telemetry
        if hook is not None:
            try:
                hook.on_flush(info)
            except Exception:  # noqa: BLE001 — telemetry hooks observe and must never alter results
                self._log_telemetry_error(hook)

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
            )

    def _drain_locked(self) -> None:
        for b in self._buckets.values():
            while b.idle:
                self._close_conn_locked(b.idle.popleft())

    def drain(self) -> None:
        """Close currently idle (unused) connections without affecting in-use connections."""
        with self._lock:
            self._drain_locked()

    def _discard_listener(self, listener: RawListener) -> None:
        with self._lock:
            self._listeners.discard(listener)

    async def open_listener(
        self, channels: list[str], *, auto_reconnect: bool = False
    ) -> RawListener:
        self._check_fork_guard()
        if self._pool_mode is PoolMode.TRANSACTION:
            raise RuntimeError(
                "LISTEN requires pool_mode='direct'; "
                "use DualPool(tx_dsn, direct_dsn) to route LISTEN onto a direct connection."
            )
        conn = await self._open_raw_connection()
        listener = RawListener(
            conn,
            channels,
            connect_fn=self._open_raw_connection,
            auto_reconnect=auto_reconnect,
            on_close=self._discard_listener,
        )
        with self._lock:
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

    def clear_temp_table_cache(self, keys: set[str]) -> None:
        with self._lock:
            for b in self._buckets.values():
                for conn in (*b.idle, *b.in_use):
                    conn.initialized_temps.difference_update(keys)

    async def execute_silent(self, stmts: list[WireStmt]) -> list[WireStmtResult]:
        conn = await self.acquire()
        try:
            return await conn.execute_batch(make_silent_wire_stmts(stmts))
        except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
            reraise_wire_error(exc)
        finally:
            self.release(conn)

    async def execute_compiled_silent(
        self, compiled: object
    ) -> tuple[list[tuple[object, ...]], int]:
        res_list = await self.execute_silent([compiled_to_silent_wire(compiled)])
        if not res_list:
            return [], 0
        rows: list[tuple[object, ...]] = [
            r if isinstance(r, tuple) else (r,) for r in res_list[0].rows
        ]
        return rows, res_list[0].rows_affected

    def _force_close_remaining(self) -> None:
        with self._lock:
            notify_closed = list(self._close_waiters)
            self._close_waiters.clear()
            self._drain_locked()
            for b in self._buckets.values():
                for conn in list(b.in_use):
                    with contextlib.suppress(OSError):
                        self._close_conn_locked(conn)
            self._buckets.clear()
            self._conn_bucket.clear()
        self._notify_close_waiters(notify_closed)

    async def close(self, *, grace: DurationArg = 10.0) -> None:
        """Refuse new work, wait up to `grace` for in-flight work, then disconnect."""
        grace_s = validate_duration(grace, "grace", allow_zero=True)
        assert grace_s is not None
        loop = asyncio.get_running_loop()
        drained_event = asyncio.Event()
        wait_entry: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None
        with self._lock:
            self._closed = True
            listeners = list(self._listeners)
            self._listeners.clear()
            self._drain_locked()
            buckets = [(b, b.waiters) for b in self._buckets.values()]
            if grace_s > 0.0 and any(b.in_use for b, _ in buckets):
                wait_entry = (loop, drained_event)
                self._close_waiters.append(wait_entry)
        for listener in listeners:
            with contextlib.suppress(OSError):
                listener.force_close()
        for b, waiters in buckets:
            _wake_closed_bucket(b, waiters)
        try:
            if wait_entry is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(drained_event.wait(), timeout=grace_s)
        finally:
            self._force_close_remaining()
