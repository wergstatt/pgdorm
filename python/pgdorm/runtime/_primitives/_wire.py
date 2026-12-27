"""High-level PG v3 binary Extended-Query connection (1-RTT pipelines & prepared LRU)."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable

from pgdorm.runtime._primitives import _wire_proto as wp
from pgdorm.runtime._primitives._auth import (
    HandshakeConfig,
    open_pg_transport,
    run_startup_handshake,
)
from pgdorm.runtime._primitives._dsn import ParsedDsn, ParsedHost
from pgdorm.runtime._primitives._wire_batch import (
    BatchFlushSummary,
    PgConnOptions,
    PgWireError,
    PreparedEntry,
    build_exec_infos,
    build_stmt_error,
    finish_stmt_result,
    step_batch_msg,
)
from pgdorm.runtime._primitives._wire_types import (
    ColumnDesc,
    HandshakeResult,
    RawNotification,
    WireStmt,
    WireStmtResult,
)

type _CacheKey = tuple[str, tuple[int, ...]]

_CANCEL_TASKS: set[asyncio.Task[None]] = set()


class PgConnection:
    """Single PostgreSQL v3 binary wire connection with LRU prepared cache & 1-RTT pipelining."""

    __slots__ = (
        "_cache",
        "_cache_cap",
        "_created_at",
        "_host_entry",
        "_in_flight",
        "_last_used_at",
        "_next_stmt_id",
        "_prepare_threshold",
        "_prepared_enabled",
        "_proto",
        "_queries_run",
        "_seen_counts",
        "handshake",
        "initialized_temps",
        "poisoned",
    )

    def __init__(
        self,
        proto: wp.PgWireProtocol,
        handshake: HandshakeResult,
        *,
        host_entry: ParsedHost | None = None,
        prepared_statements: bool = True,
        prepare_threshold: int = 1,
        stmt_cache_capacity: int = 256,
    ) -> None:
        self._proto = proto
        self.handshake = handshake
        self._host_entry = host_entry
        self._prepared_enabled = prepared_statements
        self._prepare_threshold = prepare_threshold
        self._cache_cap = stmt_cache_capacity
        self._cache: OrderedDict[_CacheKey, PreparedEntry] = OrderedDict()
        self._seen_counts: dict[_CacheKey, int] = {}
        self._next_stmt_id = 0
        now = time.monotonic()
        self._created_at = now
        self._last_used_at = now
        self._queries_run = 0
        self._in_flight = False
        self.poisoned = False
        self.initialized_temps: set[str] = set()

    @classmethod
    async def connect(
        cls,
        host_entry: ParsedHost,
        dsn: ParsedDsn,
        options: PgConnOptions,
    ) -> PgConnection:
        transport, proto, tls_active, cert_der = await open_pg_transport(
            host_entry,
            dsn,
            wp.PgWireProtocol,
            read_one_byte=lambda p: p.read_one_byte(),
        )
        proto.set_transport(transport)
        cfg = HandshakeConfig(
            dsn=dsn,
            password=options.password,
            oauth_token=options.oauth_token,
            application_name=options.application_name,
            search_path_option=options.search_path_option,
            tls_active=tls_active,
            cert_der=cert_der,
        )
        try:
            handshake = await run_startup_handshake(cfg, proto.send, proto.read_message)
        except BaseException:
            proto.close()
            raise
        return cls(
            proto,
            handshake,
            host_entry=host_entry,
            prepared_statements=options.prepared_statements,
            prepare_threshold=options.prepare_threshold,
            stmt_cache_capacity=options.stmt_cache_capacity,
        )

    @property
    def is_closed(self) -> bool:
        return self._proto.is_closed

    @property
    def tx_status(self) -> bytes:
        return self._proto.tx_status

    @property
    def created_at(self) -> float:
        return self._created_at

    @property
    def last_used_at(self) -> float:
        return self._last_used_at

    @property
    def queries_run(self) -> int:
        return self._queries_run

    def touch(self) -> None:
        self._last_used_at = time.monotonic()

    def close(self) -> None:
        self._proto.close()

    def clear_prepared_cache(self) -> None:
        self._cache.clear()
        self._seen_counts.clear()

    def _fire_cancel_request(self) -> None:
        he = self._host_entry
        if he is None or self.handshake.backend_pid == 0:
            return
        try:
            task = asyncio.get_running_loop().create_task(
                wp.send_cancel_request(
                    he.host, he.port, self.handshake.backend_pid, self.handshake.backend_secret
                )
            )
            _CANCEL_TASKS.add(task)
            task.add_done_callback(_CANCEL_TASKS.discard)
        except RuntimeError:
            return

    def plan_batch_frames(
        self, stmts: list[WireStmt]
    ) -> tuple[bytearray, list[tuple[PreparedEntry | None, bool, bool]], list[_CacheKey]]:
        out = bytearray()
        in_batch_keys: set[_CacheKey] = set()
        batch_new: dict[_CacheKey, PreparedEntry] = {}
        planned = [self._plan_stmt_frames(s, out, in_batch_keys, batch_new) for s in stmts]
        out.extend(wp.SYNC_FRAME)
        return out, planned, list(batch_new)

    def _plan_stmt_frames(
        self,
        stmt: WireStmt,
        out: bytearray,
        in_batch_keys: set[_CacheKey],
        batch_new_entries: dict[_CacheKey, PreparedEntry],
    ) -> tuple[PreparedEntry | None, bool, bool]:
        key: _CacheKey = (stmt.sql, stmt.param_oids)
        use_named = self._prepared_enabled and stmt.cacheable and not stmt.silent
        if use_named:
            count = self._seen_counts.get(key, 0) + 1
            self._seen_counts[key] = count
            if count < self._prepare_threshold:
                use_named = False

        rf = stmt.result_formats or None
        if not use_named:
            out.extend(wp.pack_parse("", stmt.sql, stmt.param_oids))
            out.extend(
                wp.pack_bind(
                    "",
                    stmt.params,
                    stmt.param_formats,
                    result_binary=stmt.result_binary,
                    result_formats=rf,
                )
            )
            out.extend(wp.pack_describe_portal(""))
            out.extend(wp.pack_execute(0))
            return None, False, True

        in_batch_keys.add(key)
        entry = self._cache.get(key)
        if entry is not None:
            self._cache.move_to_end(key)
            out.extend(
                wp.pack_bind(
                    entry.name,
                    stmt.params,
                    stmt.param_formats,
                    result_binary=stmt.result_binary,
                    result_formats=rf,
                )
            )
            out.extend(wp.pack_execute(0))
            return entry, True, False

        pending = batch_new_entries.get(key)
        if pending is not None:
            out.extend(
                wp.pack_bind(
                    pending.name,
                    stmt.params,
                    stmt.param_formats,
                    result_binary=stmt.result_binary,
                    result_formats=rf,
                )
            )
            out.extend(wp.pack_execute(0))
            return pending, True, False

        self._evict_lru_if_needed(out, in_batch_keys)
        self._next_stmt_id += 1
        name = f"p{self._next_stmt_id}"
        entry = PreparedEntry(name=name)
        self._cache[key] = entry
        batch_new_entries[key] = entry
        out.extend(wp.pack_parse(name, stmt.sql, stmt.param_oids))
        out.extend(
            wp.pack_bind(
                name,
                stmt.params,
                stmt.param_formats,
                result_binary=stmt.result_binary,
                result_formats=rf,
            )
        )
        out.extend(wp.pack_describe_portal(""))
        out.extend(wp.pack_execute(0))
        return entry, False, True

    def _evict_lru_if_needed(self, out: bytearray, protected_keys: set[_CacheKey]) -> None:
        while len(self._cache) >= self._cache_cap:
            evict_key: _CacheKey | None = None
            for candidate in self._cache:
                if candidate not in protected_keys:
                    evict_key = candidate
                    break
            if evict_key is None:
                return
            evicted = self._cache.pop(evict_key)
            out.extend(wp.pack_close_stmt(evicted.name))

    def _handle_batch_err_cache(self, new_keys: list[_CacheKey], sqlstate: str) -> None:
        for k in new_keys:
            self._cache.pop(k, None)
        if sqlstate in ("0A000", "26000"):
            self.clear_prepared_cache()

    async def execute_batch(
        self,
        stmts: list[WireStmt],
        *,
        on_flush: Callable[[BatchFlushSummary], None] | None = None,
        stmt_offset: int = 0,
    ) -> list[WireStmtResult]:
        """Execute 1..N statements in a single pipelined TCP write + Sync (1 RTT)."""
        if not stmts:
            return []
        t0 = time.perf_counter_ns()
        tx0, rx0 = self._proto.bytes_sent, self._proto.bytes_recv
        out, planned, new_keys = self.plan_batch_frames(stmts)

        self._in_flight = True
        try:
            self._proto.send(out)
            results, err_info = await self._read_batch_responses(
                stmts, planned, stmt_offset=stmt_offset
            )
        except asyncio.CancelledError:
            self.poisoned = True
            self._fire_cancel_request()
            raise
        except BaseException:
            self.poisoned = True
            raise
        finally:
            self._in_flight = False

        if err_info is not None:
            self._handle_batch_err_cache(new_keys, err_info.fields.sqlstate)

        wall_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        non_silent_count = sum(1 for s in stmts if not s.silent)
        self._queries_run += non_silent_count
        self.touch()

        if on_flush is not None and non_silent_count > 0:
            on_flush(
                BatchFlushSummary(
                    sync_count=1,
                    bytes_sent=self._proto.bytes_sent - tx0,
                    bytes_recv=self._proto.bytes_recv - rx0,
                    wall_us=wall_us,
                    statements=build_exec_infos(stmts, planned, results),
                    error_sqlstate=err_info.fields.sqlstate if err_info is not None else None,
                    error_message=err_info.fields.message if err_info is not None else None,
                )
            )
        if err_info is not None:
            if err_info.fields.sqlstate in ("0A000", "26000"):
                self.clear_prepared_cache()
            raise err_info
        return results

    async def _read_batch_responses(
        self,
        stmts: list[WireStmt],
        planned: list[tuple[PreparedEntry | None, bool, bool]],
        *,
        stmt_offset: int = 0,
    ) -> tuple[list[WireStmtResult], PgWireError | None]:
        results: list[WireStmtResult] = []
        idx = 0
        cur_cols: tuple[ColumnDesc, ...] = ()
        cur_rows: list[bytes] = []
        first_err: PgWireError | None = None

        while True:
            tag, payload = await self._proto.read_message()
            if tag == wp.TAG_READY_FOR_QUERY:
                return results, first_err
            if tag == wp.TAG_ERROR:
                if first_err is None:
                    first_err = build_stmt_error(stmts, idx, payload, stmt_offset=stmt_offset)
                continue
            if first_err is not None or idx >= len(stmts):
                continue
            cur_cols, done = step_batch_msg(tag, payload, planned[idx][0], cur_cols, cur_rows)
            if done:
                res = finish_stmt_result(stmts[idx], planned[idx], cur_cols, cur_rows, tag, payload)
                results.append(res)
                idx += 1
                cur_cols = ()
                cur_rows = []

    async def drain_to_ready(self) -> None:
        """Drain remaining backend messages until ReadyForQuery so the connection stays synced."""
        try:
            while True:
                tag, _ = await self._proto.read_message()
                if tag == wp.TAG_READY_FOR_QUERY:
                    return
        except OSError, ConnectionError, asyncio.CancelledError:
            self.poisoned = True

    async def wait_notification(self, timeout_s: float | None = None) -> RawNotification | None:
        return await self._proto.wait_notification(timeout_s=timeout_s)
