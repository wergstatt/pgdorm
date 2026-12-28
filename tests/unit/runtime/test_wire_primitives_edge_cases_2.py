"""Unit tests for RawListener, engine helpers, and PoolEngine lifecycle invariants."""

import asyncio
import importlib
import os
from collections.abc import AsyncGenerator, Callable
from types import SimpleNamespace
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.enums import PoolMode

pytestmark = pytest.mark.unit

_conn_mod = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_wt_mod = importlib.import_module("pgdorm.runtime._primitives._wire_types")
_eng_mod = importlib.import_module("pgdorm.runtime._primitives._engine")


class _StubPrepMgr:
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


class _StubPgConnHandle:
    def __init__(self, status: int = 0) -> None:
        self.transaction_status = status

    def finish(self) -> None:
        pass


class _StubRawConn:
    def __init__(
        self,
        *,
        closed: bool = False,
        broken: bool = False,
        pgconn: _StubPgConnHandle | None = None,
    ) -> None:
        self.closed = closed
        self.broken = broken
        self.pgconn = pgconn
        self.adapters: object = None


class _StubPgConn(_conn_mod.PgConnection):
    """Lightweight PgConnection subclass for zero-mock listener and pool-engine tests."""

    def __init__(
        self,
        *,
        closed: bool = False,
        fail_batch: bool = False,
        rows: list[_wt_mod.WireStmtResult] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        hs = _wt_mod.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=1234,
            tls_active=False,
            channel_binding=False,
        )
        super().__init__(
            _StubRawConn(closed=closed, pgconn=_StubPgConnHandle(0)),
            hs,
            prep_mgr=_StubPrepMgr(),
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
        stmts: list[_wt_mod.WireStmt],
        *,
        on_flush: Callable[[_wt_mod.BatchFlushSummary], None] | None = None,
        stmt_offset: int = 0,
    ) -> list[_wt_mod.WireStmtResult]:
        _ = (on_flush, stmt_offset)
        if self.fail_batch:
            raise ConnectionError("batch failed")
        self.recorded_sqls.extend(s.sql for s in stmts)
        if self._stub_rows is not None:
            return self._stub_rows
        return []

    async def wait_notification(
        self, timeout_s: float | None = None
    ) -> _wt_mod.RawNotification | None:
        _ = timeout_s
        return None


def _one_row_result(val: object, sql: str = "SELECT 'ok'") -> _wt_mod.WireStmtResult:
    col = _wt_mod.ColumnDesc(name="v", type_oid=25, format_code=0)
    return _wt_mod.WireStmtResult(
        columns=(col,),
        rows=[(val,)],
        rows_affected=1,
        command_tag="SELECT 1",
        prepared_hit=False,
        sql=sql,
        op_tag=None,
    )


def test_raw_listener_guardrails_errors_and_reconnect() -> None:
    rl = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")

    async def _run() -> None:
        ok_conn = _StubPgConn()
        fail_conn = _StubPgConn(fail_batch=True)

        async def _no_connect() -> _conn_mod.PgConnection:
            return ok_conn

        l_empty = rl.RawListener(ok_conn, [], connect_fn=_no_connect)
        await l_empty.subscribe_initial()
        assert ok_conn.recorded_sqls == []

        await l_empty.listen("ch1")
        await l_empty.listen("ch1")
        await l_empty.unlisten("not_subscribed")
        await l_empty.close()
        assert await l_empty.recv() is None

        await l_empty.listen("ch2")
        await l_empty.unlisten("ch1")
        await l_empty.unlisten_all()

        l_fail = rl.RawListener(fail_conn, ["ch1"], connect_fn=_no_connect)
        with pytest.raises(errs.WireTransportError):
            await l_fail.subscribe_initial()
        with pytest.raises(errs.WireTransportError):
            await l_fail.listen("ch2")
        with pytest.raises(errs.WireTransportError):
            await l_fail.unlisten("ch1")
        with pytest.raises(errs.WireTransportError):
            await l_fail.unlisten_all()

        l_closed = rl.RawListener(ok_conn, [], connect_fn=_no_connect, auto_reconnect=True)
        l_closed._closed = True
        assert await l_closed._reconnect() is False

        attempts = 0

        async def _flaky_connect() -> _conn_mod.PgConnection:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary")
            return _StubPgConn()

        l_re = rl.RawListener(
            _StubPgConn(closed=True), [], connect_fn=_flaky_connect, auto_reconnect=True
        )
        assert await l_re._reconnect() is True
        assert attempts == 2

        abort_holder: list[rl.RawListener] = []

        async def _aborting_connect() -> _conn_mod.PgConnection:
            abort_holder[0]._closed = True
            raise OSError("aborted")

        l_abort = rl.RawListener(
            _StubPgConn(closed=True), ["ch"], connect_fn=_aborting_connect, auto_reconnect=True
        )
        abort_holder.append(l_abort)
        assert await l_abort._reconnect() is False

        l_no_re = rl.RawListener(
            _StubPgConn(closed=True), ["ch"], connect_fn=_no_connect, auto_reconnect=False
        )
        assert await l_no_re.recv() is None

    asyncio.run(_run())


def test_engine_helpers_silent_wire_secrets_and_search_path() -> None:
    eh = importlib.import_module("pgdorm.runtime._primitives._engine")

    w_empty = eh.compiled_to_silent_wire(SimpleNamespace(sql="SELECT 1"))
    assert w_empty.params == ()

    w_params = eh.compiled_to_silent_wire(
        SimpleNamespace(
            sql="SELECT $1, $2",
            params=(42, "hi"),
            param_oids=(23, 0),
            param_types=("int4", "text"),
        )
    )
    assert w_params.params == (42, "hi")
    assert w_params.param_oids[0] == 23
    assert w_params.param_oids[1] != 0

    silent_list = eh.make_silent_wire_stmts([_wt_mod.WireStmt(sql="SELECT 1", cacheable=True)])
    assert silent_list[0].silent is True
    assert silent_list[0].cacheable is False

    assert eh.format_search_path(None) is None
    assert eh.format_search_path([]) is None

    async def _run() -> None:
        assert await eh.resolve_secret("pw") == "pw"
        assert await eh.resolve_secret(lambda: "sync-pw") == "sync-pw"

        async def _async_pw() -> str:
            return "async-pw"

        assert await eh.resolve_secret(_async_pw) == "async-pw"
        assert await eh.resolve_secret(None) is None
        with pytest.raises(TypeError, match="password must be str or callable"):
            await eh.resolve_secret(123)
        with pytest.raises(TypeError, match="Credential provider must return str"):
            await eh.resolve_secret(lambda: 123)

    asyncio.run(_run())


class _TestPoolEngine(_eng_mod.PoolEngine):
    raw_conn_factory: Callable[[], _conn_mod.PgConnection] | None = None

    async def _open_raw_connection(self) -> _conn_mod.PgConnection:
        assert self.raw_conn_factory is not None
        return self.raw_conn_factory()


def test_pool_engine_lifecycle_guards_and_silent_exec() -> None:
    eh = importlib.import_module("pgdorm.runtime._primitives._engine")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    dsn = "postgresql://u:p@127.0.0.1:5432/db"

    async def _run() -> None:
        engine = _TestPoolEngine(
            dsn,
            max_size=2,
            search_path_sql='"app"',
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=opts.PoolConfig(test_before_acquire=True),
        )
        bucket = engine._get_loop_bucket()
        engine._prune_stale_buckets_locked(id(asyncio.get_running_loop()))

        fail_open = _StubPgConn(fail_batch=True)
        engine.raw_conn_factory = lambda: fail_open
        with pytest.raises(ConnectionError):
            await engine._open_connection()
        assert fail_open.is_closed is True

        with pytest.raises(ConnectionError):
            await engine.acquire()
        assert not bucket.sem.locked()

        bad_idle = _StubPgConn(fail_batch=True)
        good_conn = _StubPgConn(rows=[_one_row_result("ok")])
        engine._search_path_sql = None
        engine.raw_conn_factory = lambda: good_conn
        bucket.idle.append(bad_idle)
        acquired = await engine.acquire()
        assert acquired is good_conn
        assert bad_idle.is_closed is True
        engine.release(acquired)

        rows, affected = await engine.execute_compiled_silent(SimpleNamespace(sql="SELECT 'ok'"))
        assert rows == [("ok",)]
        assert affected == 1

        good_conn._stub_rows = []
        rows_empty, affected_empty = await engine.execute_compiled_silent(
            SimpleNamespace(sql="SELECT 1")
        )
        assert rows_empty == []
        assert affected_empty == 0

        good_conn.fail_batch = True
        with pytest.raises(errs.WireTransportError):
            await engine.execute_silent([_wt_mod.WireStmt(sql="SELECT 1")])

        with pytest.raises(errs.WireTransportError):
            await engine.open_listener(["ch1"])
        assert len(engine._listeners) == 0

        tx_engine = _eng_mod.PoolEngine(
            dsn,
            max_size=1,
            search_path_sql=None,
            pool_mode=PoolMode.TRANSACTION,
            prepared_statements=True,
            config=opts.PoolConfig(),
        )
        with pytest.raises(RuntimeError, match="pool_mode='direct'"):
            await tx_engine.open_listener(["ch1"])

        tx_engine._created_pid = os.getpid() + 1
        with pytest.raises(pgd.PgdormError, match=r"os\.fork"):
            await tx_engine.acquire()
        tx_engine._created_pid = os.getpid()
        tx_engine._closed = True
        with pytest.raises(errs.WireTransportError, match="Pool is closed"):
            await tx_engine.acquire()

        assert engine.dsn == dsn
        assert "***" in engine.redacted_dsn
        life_engine = _TestPoolEngine(
            dsn,
            max_size=2,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=opts.PoolConfig(max_lifetime=0.001),
        )
        expired_conn = _StubPgConn()
        assert life_engine._is_conn_expired(expired_conn, now=expired_conn.created_at + 10.0)
        life_engine.release(expired_conn)
        assert expired_conn.is_closed is True

        idle_engine = _TestPoolEngine(
            dsn,
            max_size=2,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=opts.PoolConfig(max_lifetime=None, idle_timeout=0.001),
        )
        idle_conn = _StubPgConn()
        assert idle_engine._is_conn_expired(idle_conn, now=idle_conn.last_used_at + 10.0)

        other_loop = SimpleNamespace(is_closed=lambda: False, is_running=lambda: True)
        other_bucket = eh.LoopBucket(
            other_loop,  # ty: ignore[invalid-argument-type]
            2,
        )
        in_use_conn = _StubPgConn()
        in_use_conn.initialized_temps.add("tmp_t")
        other_bucket.in_use.add(in_use_conn)
        life_engine._buckets[999_999] = other_bucket
        life_engine._prune_stale_buckets_locked(id(asyncio.get_running_loop()))
        assert 999_999 in life_engine._buckets
        life_engine.clear_temp_table_cache({"tmp_t"})
        assert "tmp_t" not in in_use_conn.initialized_temps
        await life_engine.close()
        assert in_use_conn.is_closed is True
        life_engine.clear_temp_table_cache({"tmp_t"})

    asyncio.run(_run())


def test_driver_conn_stream_errors_hydrate_and_trace_edge_cases() -> None:
    from contextlib import asynccontextmanager
    from enum import Enum

    import psycopg
    from psycopg import pq

    dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
    ds = importlib.import_module("pgdorm.runtime._primitives._driver_stream")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    eh = importlib.import_module("pgdorm.runtime._primitives._engine")
    hyd = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    re_mod = importlib.import_module("pgdorm.runtime._exec._read_executor")
    tr = importlib.import_module("pgdorm.runtime._primitives._trace")

    # merge_startup_options, tx status, parse_command_tag_rows, validate_secret_provider
    assert dc.merge_startup_options("-c a=1", "-c b=2") == "-c a=1 -c b=2"
    assert dc._build_tx_status_bytes(0) == b"I"
    assert dc._build_tx_status_bytes(2) == b"T"
    assert dc._build_tx_status_bytes(3) == b"E"
    assert dc._build_tx_status_bytes(99) == b"?"
    assert _wt_mod.parse_command_tag_rows("CREATE TABLE") == 0
    assert _wt_mod.parse_command_tag_rows("INSERT 0 3") == 3
    with pytest.raises(TypeError, match="must be a str or callable"):
        eh.validate_secret_provider(123, "password")

    # _TrackingPrepareManager.clear() when empty vs populated + multirange text decoder
    loaders_mod = importlib.import_module("pgdorm.runtime._primitives._pg_loaders")
    assert loaders_mod._decode_multirange_text("{}", 23) == []
    mr_ranges = loaders_mod._decode_multirange_text("{[1,5),[10,20]}", 23)
    assert len(mr_ranges) == 2
    assert (mr_ranges[0].lower, mr_ranges[0].upper, mr_ranges[0].upper_inc) == (1, 5, False)
    pm: Any = dc._make_tracking_prepare_manager(threshold=0, cap=8)
    assert pm.clear() is False
    pm._names[("q", ())] = b"_pg3_0"
    assert pm.clear() is True

    class _StubPgRes:
        def __init__(
            self,
            *,
            ntuples: int,
            status: int,
            fmt: int,
            getter: Callable[[int, int], bytes | None],
        ) -> None:
            self.ntuples = ntuples
            self.status = status
            self._fmt = fmt
            self._getter = getter

        def fformat(self, column: int, /) -> int:
            _ = column
            return self._fmt

        def get_value(self, row: int, column: int, /) -> bytes | None:
            return self._getter(row, column)

    class _StubCur:
        def __init__(self, pgresult: _StubPgRes | None) -> None:
            self.description = ()
            self.pgresult = pgresult
            self.rowcount = 0
            self.statusmessage = ""

        async def fetchall(self) -> list[object]:
            return []

    class _StubLoader:
        def load(self, data: bytes) -> object:
            return data

    # _extract_raw_json_rows (None, text JSON, binary JSONB)
    raw_pgres = _StubPgRes(
        ntuples=2,
        status=int(pq.ExecStatus.TUPLES_OK),
        fmt=0,
        getter=lambda r, _c: None if r == 0 else b'{"ok":1}',
    )
    txt_col = (_wt_mod.ColumnDesc(name="j", type_oid=114, format_code=0),)
    assert dc._extract_raw_json_rows(_StubCur(raw_pgres), txt_col) == [None, b'{"ok":1}']
    bin_jsonb_pgres = _StubPgRes(
        ntuples=1,
        status=int(pq.ExecStatus.TUPLES_OK),
        fmt=1,
        getter=lambda _r, _c: b'\x01{"ok":1}',
    )
    bin_jsonb_col = (_wt_mod.ColumnDesc(name="j", type_oid=3802, format_code=1),)
    assert dc._extract_raw_json_rows(_StubCur(bin_jsonb_pgres), bin_jsonb_col) == [b'{"ok":1}']
    assert dc._extract_raw_json_rows(_StubCur(None), txt_col) == []

    # _format_tid_val / _format_tid_arr / _decode_client_json_cell / _extract_client_json_rows
    assert dc._format_tid_val("raw") == "raw"
    assert dc._format_tid_arr("raw") == "raw"
    assert dc._format_tid_arr([(1, 2)]) == ["(1,2)"]
    assert dc._decode_client_json_cell(None, txt_col[0], _StubLoader()) is None
    assert dc._extract_client_json_rows(_StubCur(None), txt_col, dc._template_adapters()) == []

    # _find_failed_cursor_index fallback when all cursors look ok
    ok_cur = _StubCur(
        _StubPgRes(
            ntuples=0,
            status=int(pq.ExecStatus.TUPLES_OK),
            fmt=0,
            getter=lambda _r, _c: None,
        )
    )
    assert dc._find_failed_cursor_index([ok_cur, ok_cur]) == 1

    # PgConnection lifecycle edges: close w/ pgconn=None, clear_prepared_cache,
    # _handle_batch_err_cache, execute_batch([]) & PG 19 guard
    hs18 = _wt_mod.HandshakeResult(
        server_version="18.1",
        server_version_num=180_001,
        backend_pid=1,
        tls_active=False,
        channel_binding=False,
    )
    bare_conn = dc.PgConnection(
        _StubRawConn(closed=False, pgconn=None),
        hs18,
        prep_mgr=_StubPrepMgr(),
    )
    assert bare_conn.tx_status == b"?"
    bare_conn.close()
    assert bare_conn.is_closed is True
    bare_conn.clear_prepared_cache()
    bare_conn._handle_batch_err_cache("0A000", None)
    bare_conn._handle_batch_err_cache("0A000", "SELECT 1")
    bare_conn._handle_batch_err_cache("26000", "SELECT 2")
    assert "SELECT 1" in bare_conn._bypass_sqls

    # _driver_stream helper edges
    flushes: list[_wt_mod.BatchFlushSummary] = []
    ds._emit_stream_flush(
        None,
        stmt=_wt_mod.WireStmt(sql="SELECT 1"),
        pre_infos=[],
        suf=[],
        metrics=(1, 0, 0),
        err_info=None,
    )
    ds._emit_stream_flush(
        flushes.append,
        stmt=_wt_mod.WireStmt(sql="SELECT 1", silent=True),
        pre_infos=[],
        suf=[],
        metrics=(1, 0, 0),
        err_info=None,
    )
    assert flushes
    assert flushes[0].statements == ()

    with pytest.raises(errs.WireTransportError):
        ds._handle_stream_psy_error(
            bare_conn,
            _wt_mod.WireStmt(sql="SELECT 1"),
            psycopg.OperationalError("link lost"),
            stmt_index=0,
            err_holder=[],
        )
    assert bare_conn.poisoned is True

    # _errors.py startup fatal & psycopg translation paths
    assert errs._startup_fatal_sqlstate('FATAL: role "bob" does not exist') == "28000"
    assert errs._startup_fatal_sqlstate('FATAL: database "x" does not exist') == "3D000"
    assert errs._startup_fatal_sqlstate("FATAL: unknown startup crash") == "08006"
    assert errs._is_tls_handshake_error("server does not support SSL") is False
    assert errs._is_tls_handshake_error("SSL error: bad cert") is True
    assert isinstance(
        errs.translate_wire_error(psycopg.errors.ConnectionTimeout("timed out")),
        errs.WireTimeoutError,
    )
    diag_err = psycopg.errors.UniqueViolation("dup")
    assert isinstance(errs.translate_wire_error(diag_err), errs.PostgresError)
    assert isinstance(
        errs.translate_wire_error(psycopg.OperationalError("SSL error: verify failed")),
        errs.WireTransportError,
    )
    assert isinstance(
        errs.translate_wire_error(psycopg.OperationalError('FATAL: database "x" does not exist')),
        errs.PostgresError,
    )
    assert isinstance(
        errs.translate_wire_error(psycopg.OperationalError("plain transport drop")),
        errs.WireTransportError,
    )

    class _NonPsyError(Exception):
        pass

    _NonPsyError.__module__ = "psycopg.custom"
    non_psy = _NonPsyError("keep")
    assert errs.translate_wire_error(non_psy) is non_psy

    # _hydrate.py edges: _compose_value_post(proc+enum), _merge_slot_decorators(extra+post), empty
    class _Role(Enum):
        ADMIN = "admin"

    both_fn = hyd._compose_value_post(lambda s: str(s).lower(), _Role)
    assert both_fn is not None
    assert both_fn("ADMIN") is _Role.ADMIN
    assert both_fn(_Role.ADMIN) is _Role.ADMIN
    merged = hyd._merge_slot_decorators(
        ((lambda _o, _v: None, lambda x: (x if isinstance(x, int) else 0) + 1),),
        (lambda x: (x if isinstance(x, int) else 0) * 2,),
    )
    assert merged[0][1] is not None
    assert merged[0][1](3) == 8
    assert hyd.hydrate_table_from_tuples(object, [], ()) == []

    # _read_executor _check_single_raw_rows(0, allow_none=True)
    compiled_one = pgd.compile(pgd.select_expr(pgd.lit(1)))
    assert re_mod._check_single_raw_rows(0, allow_none=True, compiled=compiled_one) is False

    # _trace.py: wall_us, format_report, all_prepared_cache_hits with shape_hash == 0
    trace = tr.Trace()
    trace._events.append(
        opts.WireFlushInfo(
            statements=(
                _wt_mod.ExecutedStmtInfo(
                    sql="SELECT 1", op_tag="t1", shape_hash=0, prepared_hit=True
                ),
                _wt_mod.ExecutedStmtInfo(
                    sql="SELECT 2", op_tag=None, shape_hash=0, prepared_hit=False
                ),
            ),
            sync_count=1,
            wall_us=42,
        )
    )
    assert trace.wall_us == 42
    assert trace.all_prepared_cache_hits is False
    rep = trace.format_report()
    assert "42us" in rep
    assert "(HIT) [t1]" in rep
    assert "(MISS) SELECT 2" in rep

    trace_hashed = tr.Trace()
    trace_hashed._events.append(
        opts.WireFlushInfo(
            statements=(
                _wt_mod.ExecutedStmtInfo(
                    sql="SELECT 1", op_tag="t1", shape_hash=12345, prepared_hit=True
                ),
            ),
            sync_count=1,
            wall_us=5,
        )
    )
    assert trace_hashed.all_prepared_cache_hits is True

    # Async edges: PoolEngine.create(""), execute_batch([]) & PG19 check, copy errors
    class _FakeCopyConn(psycopg.AsyncConnection):
        def __init__(self, exc: BaseException | None) -> None:
            self._exc = exc

        @asynccontextmanager
        async def cursor(self) -> AsyncGenerator[object]:
            exc = self._exc

            class _Cur:
                rowcount = 1

                @asynccontextmanager
                async def copy(self, _sql: bytes) -> AsyncGenerator[object]:
                    if exc is not None:
                        raise exc

                    class _Copy:
                        async def write_row(self, _row: object) -> None:
                            pass

                    yield _Copy()

            yield _Cur()

    async def _run_async() -> None:
        with pytest.raises(errs.WireTransportError, match="Invalid PostgreSQL DSN"):
            await _eng_mod.PoolEngine.create(
                "   ",
                max_size=1,
                search_path_sql=None,
                pool_mode=PoolMode.DIRECT,
                prepared_statements=True,
                config=opts.PoolConfig(),
            )
        assert await bare_conn.execute_batch([]) == []
        with pytest.raises(RuntimeError, match="PostgreSQL 19"):
            await bare_conn.execute_batch([_wt_mod.WireStmt(sql="SELECT 1", requires_pg19=True)])

        # execute_copy_in: on_flush=None success, column_arrays path, PsyError, BaseException
        ok_copy_conn = dc.PgConnection(_FakeCopyConn(None), hs18, prep_mgr=_StubPrepMgr())
        assert await ok_copy_conn.execute_copy_in("COPY t FROM STDIN", (23,), [(1,)]) == 1
        assert (
            await ok_copy_conn.execute_copy_in("COPY t FROM STDIN", (23,), (), column_arrays=[[1]])
            == 1
        )

        err_copy_conn = dc.PgConnection(
            _FakeCopyConn(psycopg.OperationalError("dropped")), hs18, prep_mgr=_StubPrepMgr()
        )
        with pytest.raises(errs.WireTransportError):
            await err_copy_conn.execute_copy_in("COPY t FROM STDIN", (23,), [(1,)])
        assert err_copy_conn.poisoned is True

        base_copy_conn = dc.PgConnection(
            _FakeCopyConn(asyncio.CancelledError()), hs18, prep_mgr=_StubPrepMgr()
        )
        with pytest.raises(asyncio.CancelledError):
            await base_copy_conn.execute_copy_in("COPY t FROM STDIN", (23,), [(1,)])
        assert base_copy_conn.poisoned is True

        rt_copy_conn = dc.PgConnection(
            _FakeCopyConn(RuntimeError("copy boom")), hs18, prep_mgr=_StubPrepMgr()
        )
        with pytest.raises(RuntimeError, match="copy boom"):
            await rt_copy_conn.execute_copy_in("COPY t FROM STDIN", (23,), [(1,)])
        assert rt_copy_conn.poisoned is True

        # _open_stream_cursor passes row_factory iff stmt.row_factory_builder is not None
        ds = importlib.import_module("pgdorm.runtime._primitives._driver_stream")
        cur_calls: list[dict[str, object]] = []

        class _FakeStreamConn(psycopg.AsyncConnection):
            def cursor(self, *_args: object, **kwargs: object) -> Any:
                cur_calls.append(kwargs)
                return kwargs

        sc = _FakeStreamConn.__new__(_FakeStreamConn)
        ds._open_stream_cursor(sc, _wt_mod.WireStmt(sql="SELECT 1"), use_bin=True)
        ds._open_stream_cursor(
            sc,
            _wt_mod.WireStmt(sql="SELECT 1", row_factory_builder=lambda _cols: lambda r: r),
            use_bin=False,
        )
        assert cur_calls[0] == {"binary": True}
        assert cur_calls[1]["binary"] is False
        assert "row_factory" in cur_calls[1]

        # execute_batch BaseException path poisons connection
        class _BoomConn(dc.PgConnection):
            async def _send_pipeline_burst(
                self,
                stmts: list[_wt_mod.WireStmt],
                prepared_params: list[tuple[object, ...] | None],
                cursors: list[Any],
                hits: list[bool],
            ) -> None:
                raise RuntimeError("boom")

        boom_conn = _BoomConn(
            _StubRawConn(closed=False, pgconn=None), hs18, prep_mgr=_StubPrepMgr()
        )
        with pytest.raises(RuntimeError, match="boom"):
            await boom_conn.execute_batch([_wt_mod.WireStmt(sql="SELECT 1")])
        assert boom_conn.poisoned is True

        # _doctor._check_pooler_mode PASS under PoolMode.TRANSACTION with different backend pids
        doc_m = importlib.import_module("pgdorm.runtime._pool._doctor")

        class _FakeDocConn:
            handshake = _wt_mod.HandshakeResult(
                server_version="19.0",
                server_version_num=190_000,
                backend_pid=101,
                tls_active=False,
                channel_binding=False,
            )

            async def execute_batch(
                self, _stmts: list[_wt_mod.WireStmt]
            ) -> list[_wt_mod.WireStmtResult]:
                return [
                    _wt_mod.WireStmtResult(
                        columns=(),
                        rows=[(202,)],
                        rows_affected=1,
                        command_tag="SELECT 1",
                        prepared_hit=False,
                        sql="",
                        op_tag=None,
                    )
                ]

        class _FakeDocEng:
            async def acquire(self) -> _FakeDocConn:
                return _FakeDocConn()

            def release(self, _c: object) -> None:
                pass

        class _FakeDocPool:
            pool_mode = PoolMode.TRANSACTION
            _engine = _FakeDocEng()

        fake_doc_pool: Any = _FakeDocPool()
        chk = await doc_m._probe_pooler_mode(fake_doc_pool)
        assert chk.status.value == "pass"
        assert "transaction pooler verified" in chk.detail

        # hydrate_nested_into empty rows fast-return
        ht_m = importlib.import_module("pgdorm.runtime._primitives._hydrate_targets")
        assert ht_m.hydrate_nested_into((), []) == []

    asyncio.run(_run_async())
