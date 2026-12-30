"""Shared zero-mock wire, connection, engine, and result stubs for runtime unit tests."""

import importlib
import threading
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

from pgdorm import DualPool, Pool
from pgdorm.enums import PoolMode

_prim = importlib.import_module("pgdorm.runtime._primitives")
_conn_mod = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_eng_mod = importlib.import_module("pgdorm.runtime._primitives._engine")

HS_19 = _prim.HandshakeResult(
    server_version="19.0",
    server_version_num=190_000,
    backend_pid=1234,
    tls_active=False,
    channel_binding=False,
)
HS_18 = _prim.HandshakeResult(
    server_version="18.1",
    server_version_num=180_001,
    backend_pid=1,
    tls_active=False,
    channel_binding=False,
)


def make_col(name: str, type_oid: int, format_code: int = 1) -> Any:
    return _prim.ColumnDesc(name=name, type_oid=type_oid, format_code=format_code)


def make_res(columns: tuple[Any, ...], rows: list[object], *, rows_affected: int = 0) -> Any:
    return _prim.WireStmtResult(
        columns=columns,
        rows=rows,
        rows_affected=rows_affected,
        command_tag="",
        prepared_hit=False,
        sql="",
        op_tag=None,
    )


def int4_res(val: int, *, col_name: str = "x", rows_affected: int = 1) -> Any:
    return make_res((make_col(col_name, 23, 1),), [(val,)], rows_affected=rows_affected)


def text_res(val: str, *, col_name: str = "x", rows_affected: int = 1) -> Any:
    return make_res((make_col(col_name, 25, 0),), [(val,)], rows_affected=rows_affected)


def bool_res(val: bool) -> Any:
    return make_res((make_col("ok", 16, 1),), [(val,)], rows_affected=1)


def empty_res(rows_affected: int = 0) -> Any:
    return make_res((), [], rows_affected=rows_affected)


def wire_err(sqlstate: str, msg: str = "boom", constraint: str | None = None) -> Exception:
    return _prim.PgWireError(
        _prim.PgErrorFields(sqlstate=sqlstate, message=msg, constraint_name=constraint)
    )


def raising_handler(exc: BaseException) -> Callable[[list[object]], list[Any]]:
    def _boom(_stmts: list[object]) -> list[Any]:
        raise exc

    return _boom


class FakeConn(_prim.PgConnection):
    """Minimal zero-mock PgConnection double for _exec/ and _pool/ unit tests."""

    def __init__(
        self,
        handler: Callable[[list[object]], Sequence[Any]] | None = None,
        *,
        backend_pid: int = 1234,
        tx_status: bytes = b"I",
        is_closed: bool = False,
        poisoned: bool = False,
        copy_handler: Callable[[str, tuple[int, ...], Sequence[tuple[object, ...]], bool], int]
        | None = None,
    ) -> None:
        self._conn = SimpleNamespace(closed=is_closed, broken=False, pgconn=None)
        self._closed = is_closed
        self._fake_tx_status = tx_status
        self.handshake = _prim.HandshakeResult(
            server_version="19.0",
            server_version_num=190000,
            backend_pid=backend_pid,
            tls_active=False,
            channel_binding=False,
        )
        self._prepared_enabled = True
        self._in_flight = False
        self._queries_run = 0
        self._last_used_at = 0.0
        self.poisoned = poisoned
        self.initialized_temps: set[str] = set()
        self._handler = handler
        self._copy_handler = copy_handler
        self.batches: list[list[object]] = []
        self.cleared_cache = 0

    @property
    def tx_status(self) -> bytes:
        return self._fake_tx_status

    def clear_prepared_cache(self) -> None:
        self.cleared_cache += 1

    async def execute_batch(
        self,
        stmts: Sequence[Any],
        *,
        on_flush: Callable[[Any], None] | None = None,
        stmt_offset: int = 0,
        report_stmt_index: bool = False,
        per_statement_timing: bool = False,
    ) -> list[Any]:
        _ = (stmt_offset, report_stmt_index, per_statement_timing)
        stmt_list: list[object] = list(stmts)
        self.batches.append(stmt_list)
        res = (
            list(self._handler(stmt_list))
            if self._handler is not None
            else [empty_res() for _ in stmts]
        )
        if on_flush is not None:
            on_flush(_prim.BatchFlushSummary(sync_count=1, wall_us=5, statements=()))
        return res

    async def execute_copy_in(
        self,
        copy_sql: str,
        col_oids: tuple[int, ...],
        rows: Sequence[tuple[object, ...]],
        *,
        binary: bool = True,
        on_flush: Callable[[Any], None] | None = None,
        column_arrays: Sequence[Sequence[object]] | None = None,
    ) -> int:
        _ = on_flush
        eff_rows = (
            list(zip(*column_arrays, strict=True))
            if column_arrays is not None and not rows
            else rows
        )
        if self._copy_handler is not None:
            return self._copy_handler(copy_sql, col_oids, eff_rows, binary)
        return len(eff_rows)


class FakeEngine(_prim.PoolEngine):
    """Minimal zero-mock PoolEngine double recording flushes, releases, and temp resets."""

    def __init__(
        self,
        conn_factory: Callable[[], FakeConn] | None = None,
        *,
        pool_mode: PoolMode = PoolMode.DIRECT,
        search_path_sql: str | None = None,
        prepared_statements: bool = True,
    ) -> None:
        self.pool_id = id(self)
        self._lock = threading.Lock()
        self._telemetry = None
        self._per_stmt_timing = False
        self._telemetry_error_logged = False
        self._dsn_raw = "postgresql://u@localhost/db"
        self._pool_mode = pool_mode
        self._search_path_sql = search_path_sql
        self._prepared_statements = prepared_statements
        self._conn_factory = conn_factory or FakeConn
        self.flushes: list[object] = []
        self.released: list[Any] = []
        self.cleared_temps: list[set[str]] = []
        self.server_version = "19.0"
        self.server_version_num = 190000
        self.tls_active = False
        self.channel_binding = None

    async def acquire(self) -> FakeConn:
        return self._conn_factory()

    def release(self, conn: Any) -> None:
        self.released.append(conn)

    def record_flush(self, summary: object) -> None:
        self.flushes.append(summary)
        tx_meta = _prim.active_tx_meta()
        info = _prim.WireFlushInfo(
            sync_count=getattr(summary, "sync_count", 1),
            wall_us=getattr(summary, "wall_us", 0),
            statements=getattr(summary, "statements", ()),
            tx_id=tx_meta[0] if tx_meta is not None else None,
            attempt=tx_meta[1] if tx_meta is not None else None,
            error_sqlstate=getattr(summary, "error_sqlstate", None),
            error_message=getattr(summary, "error_message", None),
        )
        _prim.emit_trace_flush(self.pool_id, info)
        if self._telemetry is not None:
            self._telemetry.on_flush(info)

    def clear_temp_table_cache(self, keys: set[str]) -> None:
        self.cleared_temps.append(set(keys))


def make_pool(engine: FakeEngine, *, search_path: str | None = None) -> Pool:
    return Pool._from_engine(
        engine, search_path=search_path, pool_mode=engine.pool_mode, owns_pool=True
    )


def make_dual(tx_eng: FakeEngine, dir_eng: FakeEngine) -> DualPool:
    dual = object.__new__(DualPool)
    dual._tx = make_pool(tx_eng)
    dual._direct = make_pool(dir_eng)
    return dual


class StubPrepMgr:
    prepare_threshold: int | None = 0
    prepared_max: int = 16
    last_hit: bool = False

    def __init__(self) -> None:
        self._names: dict[object, bytes] = {}
        self._counts: dict[object, int] = {}
        self._to_flush: list[bytes] = []

    def clear(self) -> bool:
        self._names.clear()
        self._counts.clear()
        self._to_flush.clear()
        return True


class StubPgConnHandle:
    def __init__(self, status: int = 0) -> None:
        self.transaction_status = status

    def finish(self) -> None:
        pass


class StubRawConn:
    def __init__(
        self,
        *,
        closed: bool = False,
        broken: bool = False,
        pgconn: StubPgConnHandle | None = None,
    ) -> None:
        self.closed = closed
        self.broken = broken
        self.pgconn = pgconn
        self.adapters: object = None


class StubPgConn(_conn_mod.PgConnection):
    """PgConnection subclass with real super().__init__ for listener & PoolEngine tests."""

    def __init__(
        self,
        *,
        closed: bool = False,
        fail_batch: bool = False,
        rows: list[Any] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            StubRawConn(closed=closed, pgconn=StubPgConnHandle(0)),
            HS_19,
            prep_mgr=StubPrepMgr(),
        )
        self._closed = closed
        self.fail_batch = fail_batch
        self._stub_rows = rows
        self._on_close = on_close
        self.recorded_sqls: list[str] = []

    def close(self) -> None:
        self._closed = True
        if self._on_close is not None:
            self._on_close()

    async def execute_batch(
        self,
        stmts: list[Any],
        *,
        on_flush: Callable[[Any], None] | None = None,
        stmt_offset: int = 0,
        report_stmt_index: bool = False,
        per_statement_timing: bool = False,
    ) -> list[Any]:
        _ = (on_flush, stmt_offset, report_stmt_index, per_statement_timing)
        if self.fail_batch:
            raise ConnectionError("batch failed")
        self.recorded_sqls.extend(s.sql for s in stmts)
        return self._stub_rows if self._stub_rows is not None else []

    async def wait_notification(self, timeout_s: float | None = None) -> Any:
        _ = timeout_s
        return None


class StubPoolEngine(_eng_mod.PoolEngine):
    raw_conn_factory: Callable[[], Any] | None = None

    async def _open_raw_connection(self) -> Any:
        assert self.raw_conn_factory is not None
        return self.raw_conn_factory()
