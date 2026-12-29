"""psycopg 3.3+ AsyncConnection wrapper with 1-RTT pipelines, Cython COPY, and chunked streams."""

import asyncio
import contextlib
import struct
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from pgdorm.runtime._primitives import _codecs_oids as oids
from pgdorm.runtime._primitives._errors import (
    WireTransportError,
    pg_error_from_fields,
    translate_wire_error,
)
from pgdorm.runtime._primitives._pg_codecs import (
    normalize_params,
    prepare_copy_columns,
    prepare_copy_rows,
)
from pgdorm.runtime._primitives._pg_dumpers import register_pgdorm_dumpers
from pgdorm.runtime._primitives._pg_loaders import (
    format_pg_date_days_iso,
    format_pg_time_us_iso,
    register_pgdorm_loaders,
)
from pgdorm.runtime._primitives._wire_types import (
    BatchFlushSummary,
    ColumnDesc,
    ExecutedStmtInfo,
    HandshakeResult,
    PgErrorFields,
    PgWireError,
    RawNotification,
    RowFactoryBuilder,
    WireStmt,
    WireStmtResult,
    _DiagnosticProto,
    parse_command_tag_rows,
    pg_error_fields_from_diagnostic,
)

_I32 = struct.Struct("!i")
_I64 = struct.Struct("!q")
_MIN_PG_VERSION_NUM = 180_000
_CLIENT_JSON_SPECIAL_OIDS = frozenset(
    {oids.OID_DATE, oids.OID_TIME, oids.OID_TID, oids.OID_TID_ARRAY}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PgConnOptions:
    password: str | None = None
    application_name: str | None = None
    prepared_statements: bool = True
    prepare_threshold: int = 1
    stmt_cache_capacity: int = 256
    startup_timeout_options: str | None = None


class _PrepMapProto(Protocol):
    def clear(self) -> None: ...
    def __contains__(self, key: object, /) -> bool: ...
    def __len__(self) -> int: ...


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


class _PgConnProto(Protocol):
    @property
    def transaction_status(self) -> int: ...
    def finish(self) -> None: ...


class _AsyncConnProto(Protocol):
    @property
    def closed(self) -> bool: ...
    @property
    def broken(self) -> bool: ...
    @property
    def pgconn(self) -> _PgConnProto | None: ...
    @property
    def adapters(self) -> object: ...


class _ColumnMetaProto(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def type_code(self) -> int: ...


class _PgResultProto(Protocol):
    @property
    def ntuples(self) -> int: ...
    @property
    def status(self) -> int: ...
    def fformat(self, column: int, /) -> int: ...
    def get_value(self, row: int, column: int, /) -> bytes | None: ...


class _DescCursorProto(Protocol):
    @property
    def description(self) -> Sequence[_ColumnMetaProto] | None: ...
    @property
    def pgresult(self) -> _PgResultProto | None: ...


class _PsyErrorProto(Protocol):
    @property
    def sqlstate(self) -> str | None: ...
    @property
    def diag(self) -> _DiagnosticProto: ...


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


def merge_startup_options(dsn_options: str | None, extra_options: str | None) -> str | None:
    """Concatenate DSN `?options=` with optional startup GUC flags (`-c ...`)."""
    if not extra_options or not dsn_options:
        return dsn_options or extra_options
    return f"{dsn_options} {extra_options}"


def build_connect_conninfo(
    dsn: str,
    *,
    password: str | None = None,
    application_name: str | None = None,
    extra_options: str | None = None,
) -> tuple[str, str]:
    """Validate/normalize a PostgreSQL DSN with libpq conninfo and return `(conninfo, cb_mode)`."""
    from psycopg import conninfo  # noqa: PLC0415 — lazy driver import

    try:
        params = conninfo.conninfo_to_dict(dsn)
    except Exception as exc:
        raise WireTransportError(str(exc)) from exc
    if password is not None:
        params.update(password=password)
    if application_name is not None and "application_name" not in params:
        params.update(application_name=application_name)
    raw_opts = params.get("options")
    merged_opts = merge_startup_options(
        str(raw_opts) if raw_opts is not None else None,
        extra_options,
    )
    if merged_opts is not None:
        params.update(options=merged_opts)
    cb_opt = str(params.get("channel_binding", "prefer")).lower()
    return conninfo.make_conninfo("", **params), cb_opt


@lru_cache(maxsize=1)
def _template_adapters() -> object:
    import psycopg  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap  # noqa: PLC0415

    amap = AdaptersMap(psycopg.adapters)
    register_pgdorm_loaders(amap)
    register_pgdorm_dumpers(amap)
    return amap


def _make_tracking_prepare_manager(*, threshold: int | None, cap: int) -> _PrepManagerProto:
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


def _is_stmt_prepared(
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


def _extract_columns(cur: _DescCursorProto) -> tuple[ColumnDesc, ...]:
    desc = cur.description
    if not desc:
        return ()
    pgres = cur.pgresult
    return tuple(
        ColumnDesc(
            name=str(col.name),
            type_oid=int(col.type_code),
            format_code=int(pgres.fformat(idx)) if pgres is not None else 1,
        )
        for idx, col in enumerate(desc)
    )


def _extract_raw_json_rows(cur: _DescCursorProto, cols: tuple[ColumnDesc, ...]) -> list[object]:
    pgres = cur.pgresult
    if pgres is None or pgres.ntuples == 0:
        return []
    get_val = pgres.get_value
    is_bin_jsonb = bool(cols and cols[0].type_oid == oids.OID_JSONB and cols[0].format_code == 1)
    return [
        None if (raw := get_val(r, 0)) is None else bytes(raw[1:] if is_bin_jsonb else raw)
        for r in range(pgres.ntuples)
    ]


def _format_tid_val(val: object) -> object:
    if isinstance(val, tuple) and len(val) == 2:
        return f"({val[0]},{val[1]})"
    return val  # pragma: no cover  # non-(block,offset) tid unreachable from psycopg tid loader


def _format_tid_arr(val: object) -> object:
    if isinstance(val, list):
        return [_format_tid_val(x) for x in val]
    return val  # pragma: no cover  # non-list tid[] unreachable from psycopg tid[] loader


class _LoaderProto(Protocol):
    def load(self, data: bytes) -> object: ...


def _decode_client_json_cell(raw: bytes | None, col: ColumnDesc, loader: _LoaderProto) -> object:
    if raw is None:
        return None
    if col.format_code == 1 and col.type_oid == oids.OID_DATE:
        return format_pg_date_days_iso(_I32.unpack_from(raw, 0)[0])
    if col.format_code == 1 and col.type_oid == oids.OID_TIME:
        return format_pg_time_us_iso(_I64.unpack_from(raw, 0)[0])
    val = loader.load(raw)
    if col.type_oid == oids.OID_TID:
        return _format_tid_val(val)
    if col.type_oid == oids.OID_TID_ARRAY:
        return _format_tid_arr(val)
    return val


def _extract_client_json_rows(
    cur: _DescCursorProto,
    cols: tuple[ColumnDesc, ...],
    conn_adapters: object,
) -> list[object]:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, Transformer  # noqa: PLC0415

    pgres = cur.pgresult
    if pgres is None or pgres.ntuples == 0:
        return []
    get_val = pgres.get_value
    assert isinstance(conn_adapters, AdaptersMap)
    tx = Transformer(conn_adapters)
    bin_fmt, txt_fmt = pq.Format.BINARY, pq.Format.TEXT
    loaders = [tx.get_loader(c.type_oid, bin_fmt if c.format_code == 1 else txt_fmt) for c in cols]
    return [
        {
            col.name: _decode_client_json_cell(get_val(r, i), col, loaders[i])
            for i, col in enumerate(cols)
        }
        for r in range(pgres.ntuples)
    ]


def _make_psycopg_row_factory(
    builder: RowFactoryBuilder,
) -> Callable[[_DescCursorProto], Callable[[Sequence[object]], object]]:
    return lambda cursor: builder(_extract_columns(cursor))


def _unwrap_pipeline_aborted(exc: _PsyErrorProto) -> _PsyErrorProto:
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


def _build_stmt_wire_error(
    stmts: list[WireStmt],
    err_idx: int,
    exc: _PsyErrorProto,
    *,
    stmt_offset: int,
) -> PgWireError:
    fields = pg_error_fields_from_diagnostic(exc.diag, fallback_message=str(exc))
    clamped = err_idx if err_idx < len(stmts) else max(0, len(stmts) - 1)
    err_stmt = stmts[clamped]
    if err_stmt.silent or err_stmt.sql.strip().upper() == "COMMIT":
        adj_idx: int | None = None
    else:
        non_silent_idx = sum(1 for s in stmts[:clamped] if not s.silent)
        adj_idx = max(0, non_silent_idx - stmt_offset)
    return PgWireError(fields, stmt_index=adj_idx, sql=err_stmt.sql, op_tag=err_stmt.op_tag)


def _find_failed_cursor_index(cursors: Sequence[_DescCursorProto]) -> int:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import

    for idx, cur in enumerate(cursors):
        pgres = cur.pgresult
        if pgres is None or pgres.status == pq.ExecStatus.FATAL_ERROR:
            return idx
    return max(0, len(cursors) - 1)


def _build_exec_infos(
    stmts: list[WireStmt],
    hits: list[bool],
    results: list[WireStmtResult],
) -> tuple[ExecutedStmtInfo, ...]:
    return tuple(
        ExecutedStmtInfo(
            sql=s.sql,
            op_tag=s.op_tag,
            shape_hash=s.shape_hash or 0,
            prepared_hit=hits[i] if i < len(hits) else False,
            rows=len(results[i].rows) if i < len(results) else 0,
            rows_affected=results[i].rows_affected if i < len(results) else 0,
        )
        for i, s in enumerate(stmts)
        if not s.silent
    )


_TX_STATUS_BYTES: dict[int, bytes] = {0: b"I", 2: b"T", 3: b"E"}


def _build_tx_status_bytes(status: int) -> bytes:
    return _TX_STATUS_BYTES.get(status, b"?")


def _emit_flush(
    on_flush: Callable[[BatchFlushSummary], None] | None,
    statements: tuple[ExecutedStmtInfo, ...],
    wall_us: int,
    err_info: PgWireError | None,
) -> None:
    if on_flush is None:
        return
    on_flush(
        BatchFlushSummary(
            sync_count=1,
            wall_us=wall_us,
            statements=statements,
            error_sqlstate=err_info.fields.sqlstate if err_info is not None else None,
            error_message=err_info.fields.message if err_info is not None else None,
        )
    )


class PgConnection:
    """Single psycopg 3.3+ AsyncConnection with 1-RTT pipelining, Cython COPY, and PG 18+ codecs."""

    __slots__ = (
        "_bypass_sqls",
        "_closed",
        "_conn",
        "_created_at",
        "_dirty_stream_mode",
        "_in_flight",
        "_last_used_at",
        "_notify_buf",
        "_prep_mgr",
        "_prepared_enabled",
        "_queries_run",
        "_wire_lock",
        "handshake",
        "initialized_temps",
        "poisoned",
    )

    def __init__(
        self,
        conn: _AsyncConnProto,
        handshake: HandshakeResult,
        *,
        prep_mgr: _PrepManagerProto,
        prepared_statements: bool = True,
    ) -> None:
        self._conn = conn
        self.handshake = handshake
        self._prep_mgr = prep_mgr
        self._prepared_enabled = prepared_statements
        self._bypass_sqls: set[str] = set()
        self._notify_buf: deque[RawNotification] = deque()
        self._created_at = self._last_used_at = time.monotonic()
        self._queries_run = 0
        self._closed = self._dirty_stream_mode = self._in_flight = self.poisoned = False
        self._wire_lock = asyncio.Lock()
        self.initialized_temps: set[str] = set()

    @classmethod
    async def connect(cls, dsn: str, options: PgConnOptions) -> PgConnection:
        from psycopg import AsyncConnection, AsyncRawCursor  # noqa: PLC0415 — lazy driver import
        from psycopg._preparing import PrepareManager  # noqa: PLC0415
        from psycopg.adapt import AdaptersMap  # noqa: PLC0415

        conninfo_str, cb_opt = build_connect_conninfo(
            dsn,
            password=options.password,
            application_name=options.application_name,
            extra_options=options.startup_timeout_options,
        )
        eff_threshold = (options.prepare_threshold - 1) if options.prepared_statements else None
        tmpl = _template_adapters()
        assert isinstance(tmpl, AdaptersMap)
        try:
            raw_conn = await AsyncConnection.connect(
                conninfo_str,
                autocommit=True,
                cursor_factory=AsyncRawCursor,
                prepare_threshold=eff_threshold,
                context=AdaptersMap(tmpl),
            )
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

        pgconn = raw_conn.pgconn
        ver_num = raw_conn.info.server_version
        raw_ver = pgconn.parameter_status(b"server_version")
        ver_str = raw_ver.decode("utf-8", errors="replace") if raw_ver else str(ver_num)
        if 0 < ver_num < _MIN_PG_VERSION_NUM:
            pgconn.finish()
            msg = (
                f"pgdorm requires PostgreSQL 18+, connected server reports "
                f"PostgreSQL {ver_str} (upgrade to e.g. postgres:19-alpine)"
            )
            raise pg_error_from_fields(PgErrorFields(sqlstate="0A000", message=msg))
        tls_active = bool(pgconn.ssl_in_use)
        cb = bool(
            tls_active and cb_opt != "disable" and (cb_opt == "require" or pgconn.used_password)
        )
        prep_mgr = _make_tracking_prepare_manager(
            threshold=eff_threshold, cap=options.stmt_cache_capacity
        )
        assert isinstance(prep_mgr, PrepareManager)
        raw_conn._prepared = prep_mgr
        handshake = HandshakeResult(
            server_version=ver_str,
            server_version_num=ver_num,
            backend_pid=int(pgconn.backend_pid),
            tls_active=tls_active,
            channel_binding=cb,
        )
        return cls(
            raw_conn, handshake, prep_mgr=prep_mgr, prepared_statements=options.prepared_statements
        )

    @property
    def is_closed(self) -> bool:
        return bool(self._closed or self._conn.closed or self._conn.broken)

    @property
    def tx_status(self) -> bytes:
        pgconn = self._conn.pgconn
        if pgconn is None:
            return b"?"  # pragma: no cover  # open psycopg AsyncConnection always holds pgconn
        return _build_tx_status_bytes(int(pgconn.transaction_status))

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
        self._closed = True
        pgconn = self._conn.pgconn
        if pgconn is not None:
            pgconn.finish()

    def clear_prepared_cache(self) -> None:
        self._prep_mgr._names.clear()
        self._prep_mgr._counts.clear()
        self._prep_mgr._to_flush.clear()

    def _handle_batch_err_cache(self, sqlstate: str, err_sql: str | None) -> None:
        if sqlstate in oids.STALE_PLAN_SQLSTATES:
            self.clear_prepared_cache()
            if sqlstate == "0A000" and err_sql:
                self._bypass_sqls.add(err_sql)

    async def _collect_stmt_result(
        self, stmt: WireStmt, cur: _CursorProto, *, hit: bool
    ) -> WireStmtResult:
        cols = _extract_columns(cur)
        cmd_tag = cur.statusmessage or ""
        rows_affected = cur.rowcount if cur.rowcount >= 0 else parse_command_tag_rows(cmd_tag)
        if stmt.raw_json:
            rows = _extract_raw_json_rows(cur, cols)
        elif stmt.client_json and any(
            c.type_oid in _CLIENT_JSON_SPECIAL_OIDS and c.format_code == 1 for c in cols
        ):
            rows = _extract_client_json_rows(cur, cols, self._conn.adapters)
        elif cur.description is not None:
            if stmt.row_factory_builder is not None:
                cur.row_factory = _make_psycopg_row_factory(stmt.row_factory_builder)
            rows = await cur.fetchall()
        else:
            rows = []
        return WireStmtResult(
            columns=cols,
            rows=rows,
            rows_affected=rows_affected,
            command_tag=cmd_tag,
            prepared_hit=hit,
            sql=stmt.sql,
            op_tag=stmt.op_tag,
        )

    def _use_prepared(self, stmt: WireStmt) -> bool:
        return (
            self._prepared_enabled
            and stmt.cacheable
            and not stmt.silent
            and stmt.sql not in self._bypass_sqls
        )

    def _direct_prepared_sql(
        self, stmt: WireStmt, norm_p: tuple[object, ...] | None
    ) -> bytes | None:
        if (
            self._dirty_stream_mode
            or not (stmt.result_binary and 0 not in stmt.result_formats)
            or not self._use_prepared(stmt)
        ):
            return None
        sql_bytes = stmt.sql.encode("utf-8")
        if _is_stmt_prepared(self._prep_mgr, sql_bytes, stmt.param_oids, norm_p):
            return sql_bytes
        return None

    async def _send_pipeline_burst(
        self,
        stmts: list[WireStmt],
        prepared_params: list[tuple[object, ...] | None],
        cursors: list[_CursorProto],
        hits: list[bool],
    ) -> None:
        from psycopg import AsyncConnection  # noqa: PLC0415 — lazy driver import

        conn = self._conn
        assert isinstance(conn, AsyncConnection)
        try:
            if (
                len(stmts) == 1
                and (sql_bytes := self._direct_prepared_sql(stmts[0], prepared_params[0]))
                is not None
            ):
                cur = conn.cursor(binary=True)
                cursors.append(cur)
                self._prep_mgr.last_hit = False
                try:
                    await cur.execute(sql_bytes, prepared_params[0], prepare=None, binary=True)
                finally:
                    hits.append(self._prep_mgr.last_hit)
                return
            async with conn.pipeline():
                if self._dirty_stream_mode:
                    self._dirty_stream_mode = False
                    if self.tx_status != b"E":
                        await conn.cursor().execute(b"", prepare=False)
                for stmt, norm_p in zip(stmts, prepared_params, strict=True):
                    use_bin = stmt.result_binary and (0 not in stmt.result_formats)
                    use_prep = self._use_prepared(stmt)
                    cur = conn.cursor(binary=use_bin)
                    cursors.append(cur)
                    self._prep_mgr.last_hit = False
                    await cur.execute(
                        stmt.sql.encode("utf-8"),
                        norm_p,
                        prepare=None if use_prep else False,
                        binary=use_bin,
                    )
                    hits.append(self._prep_mgr.last_hit if use_prep else False)
        except asyncio.CancelledError:
            self.poisoned = True
            with contextlib.suppress(Exception):
                await conn.cancel_safe(timeout=0.5)
            raise

    async def execute_batch(
        self,
        stmts: list[WireStmt],
        *,
        on_flush: Callable[[BatchFlushSummary], None] | None = None,
        stmt_offset: int = 0,
    ) -> list[WireStmtResult]:
        """Execute 1..N statements in a single 1-RTT psycopg pipeline burst."""
        if not stmts:
            return []
        if 0 < self.handshake.server_version_num < 190_000 and any(s.requires_pg19 for s in stmts):
            raise RuntimeError(
                f"Statement requires PostgreSQL 19+ (connected server is "
                f"{self.handshake.server_version})"
            )
        from psycopg import Error as PsyError  # noqa: PLC0415

        t0 = time.perf_counter_ns()
        prepared_params = [normalize_params(s.params, s.param_oids) for s in stmts]
        cursors: list[_CursorProto] = []
        hits: list[bool] = []
        err_info: PgWireError | None = None

        async with self._wire_lock:
            self._in_flight = True
            try:
                await self._send_pipeline_burst(stmts, prepared_params, cursors, hits)
            except PsyError as exc:
                root_exc = _unwrap_pipeline_aborted(exc)
                err_idx = _find_failed_cursor_index(cursors)
                err_info = _build_stmt_wire_error(stmts, err_idx, root_exc, stmt_offset=stmt_offset)
                self._handle_batch_err_cache(err_info.fields.sqlstate, err_info.sql)
                if not err_info.fields.sqlstate:
                    self.poisoned = True
                    raise translate_wire_error(exc) from exc
                if root_exc is not exc and "exit pipeline mode" in str(exc):
                    self.poisoned = True
            except asyncio.CancelledError:
                raise
            except BaseException:
                self.poisoned = True
                raise
            finally:
                self._in_flight = False

            results: list[WireStmtResult] = (
                [
                    await self._collect_stmt_result(stmt, cur, hit=hit)
                    for stmt, cur, hit in zip(stmts, cursors, hits, strict=True)
                ]
                if err_info is None
                else []
            )
        wall_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        non_silent_count = sum(1 for s in stmts if not s.silent)
        self._queries_run += non_silent_count
        self.touch()

        if non_silent_count > 0:
            _emit_flush(on_flush, _build_exec_infos(stmts, hits, results), wall_us, err_info)
        if err_info is not None:
            raise err_info
        return results

    async def execute_copy_in(
        self,
        copy_sql: str,
        col_oids: tuple[int, ...],
        rows: Sequence[tuple[object, ...]],
        *,
        binary: bool = True,
        on_flush: Callable[[BatchFlushSummary], None] | None = None,
        column_arrays: Sequence[Sequence[object]] | None = None,
    ) -> int:
        """Execute COPY ... FROM STDIN via psycopg Cython AsyncCopy.write_row."""
        from psycopg import AsyncConnection  # noqa: PLC0415
        from psycopg import Error as PsyError  # noqa: PLC0415

        conn = self._conn
        assert isinstance(conn, AsyncConnection)
        t0 = time.perf_counter_ns()
        _ = binary
        norm_rows = (
            prepare_copy_columns(column_arrays, col_oids)
            if column_arrays is not None
            else prepare_copy_rows(rows, col_oids)
        )
        rows_copied, err_info = 0, None
        async with self._wire_lock:
            self._in_flight = True
            try:
                async with conn.cursor() as cur:
                    async with cur.copy(copy_sql.encode("utf-8")) as copy:
                        for row in norm_rows:
                            await copy.write_row(row)
                    rows_copied = cur.rowcount if cur.rowcount >= 0 else len(norm_rows)
            except PsyError as exc:
                if exc.sqlstate:
                    fields = pg_error_fields_from_diagnostic(exc.diag, fallback_message=str(exc))
                    err_info = PgWireError(fields, sql=copy_sql)
                else:
                    self.poisoned = True
                    raise translate_wire_error(exc) from exc
            except asyncio.CancelledError:
                self.poisoned = True
                with contextlib.suppress(Exception):
                    await conn.cancel_safe(timeout=0.5)
                raise
            except BaseException:
                self.poisoned = True
                raise
            finally:
                self._in_flight = False
                self._queries_run += 1
                self.touch()
                if on_flush is not None:
                    info = ExecutedStmtInfo(
                        sql=copy_sql, op_tag=None, prepared_hit=False, rows_affected=rows_copied
                    )
                    _emit_flush(
                        on_flush, (info,), max(1, (time.perf_counter_ns() - t0) // 1000), err_info
                    )
        if err_info is not None:
            raise err_info
        return rows_copied

    async def wait_notification(self, timeout_s: float | None = None) -> RawNotification | None:
        """Wait for a single LISTEN notification via psycopg conn.notifies()."""
        if self._notify_buf:
            return self._notify_buf.popleft()
        from psycopg import AsyncConnection  # noqa: PLC0415

        conn = self._conn
        assert isinstance(conn, AsyncConnection)
        async for note in conn.notifies(timeout=timeout_s, stop_after=1):
            self._notify_buf.append(
                RawNotification(pid=note.pid, channel=note.channel, payload=note.payload)
            )
        return self._notify_buf.popleft() if self._notify_buf else None
