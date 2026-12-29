"""Unit tests for RawListener, engine helpers, and PoolEngine lifecycle invariants."""

import asyncio
import importlib
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from enum import Enum
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from psycopg import pq

import pgdorm as pgd
from pgdorm.enums import PoolMode
from tests.test_support.wire_stubs import (
    HS_18,
    StubPgConn,
    StubPoolEngine,
    StubPrepMgr,
    StubRawConn,
    make_col,
    text_res,
)

pytestmark = pytest.mark.unit

_conn_mod = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_wt_mod = importlib.import_module("pgdorm.runtime._primitives._wire_types")
_eng_mod = importlib.import_module("pgdorm.runtime._primitives._engine")
_errs = importlib.import_module("pgdorm.runtime._primitives._errors")
_opts = importlib.import_module("pgdorm.runtime._primitives._options")


async def test_raw_listener_guardrails_errors_and_reconnect() -> None:
    rl = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
    ok_conn = StubPgConn()

    async def _no_connect() -> Any:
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

    l_fail = rl.RawListener(StubPgConn(fail_batch=True), ["ch1"], connect_fn=_no_connect)
    for coro in (
        l_fail.subscribe_initial(),
        l_fail.listen("ch2"),
        l_fail.unlisten("ch1"),
        l_fail.unlisten_all(),
    ):
        with pytest.raises(_errs.WireTransportError):
            await coro

    l_closed = rl.RawListener(ok_conn, [], connect_fn=_no_connect, auto_reconnect=True)
    l_closed._closed = True
    assert await l_closed._reconnect() is False

    attempts = 0

    async def _flaky() -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("temporary")
        return StubPgConn()

    l_re = rl.RawListener(StubPgConn(closed=True), [], connect_fn=_flaky, auto_reconnect=True)
    assert await l_re._reconnect() is True
    assert attempts == 2

    holder: list[Any] = []

    async def _abort() -> Any:
        holder[0]._closed = True
        raise OSError("aborted")

    l_abort = rl.RawListener(
        StubPgConn(closed=True), ["ch"], connect_fn=_abort, auto_reconnect=True
    )
    holder.append(l_abort)
    assert await l_abort._reconnect() is False
    assert (
        await rl.RawListener(
            StubPgConn(closed=True), ["ch"], connect_fn=_no_connect, auto_reconnect=False
        ).recv()
        is None
    )


async def test_engine_helpers_silent_wire_secrets_and_search_path() -> None:
    assert _eng_mod.compiled_to_silent_wire(SimpleNamespace(sql="SELECT 1")).params == ()
    w_params = _eng_mod.compiled_to_silent_wire(
        SimpleNamespace(
            sql="SELECT $1, $2", params=(42, "hi"), param_oids=(23, 0), param_types=("int4", "text")
        )
    )
    assert w_params.params == (42, "hi")
    assert w_params.param_oids[0] == 23
    assert w_params.param_oids[1] != 0
    silent_list = _eng_mod.make_silent_wire_stmts(
        [_wt_mod.WireStmt(sql="SELECT 1", cacheable=True)]
    )
    assert silent_list[0].silent is True
    assert silent_list[0].cacheable is False
    assert _eng_mod.format_search_path(None) is None
    assert _eng_mod.format_search_path([]) is None

    async def _async_pw() -> str:
        return "async-pw"

    assert await _eng_mod.resolve_secret("pw") == "pw"
    assert await _eng_mod.resolve_secret(lambda: "sync-pw") == "sync-pw"
    assert await _eng_mod.resolve_secret(_async_pw) == "async-pw"
    assert await _eng_mod.resolve_secret(None) is None
    with pytest.raises(TypeError, match="password must be str or callable"):
        await _eng_mod.resolve_secret(123)
    with pytest.raises(TypeError, match="Credential provider must return str"):
        await _eng_mod.resolve_secret(lambda: 123)


async def test_pool_engine_lifecycle_guards_and_silent_exec() -> None:
    dsn = "postgresql://u:p@127.0.0.1:5432/db"
    engine = StubPoolEngine(
        dsn,
        max_size=2,
        search_path_sql='"app"',
        pool_mode=PoolMode.DIRECT,
        prepared_statements=True,
        config=_opts.PoolConfig(test_before_acquire=True),
    )
    bucket = engine._get_loop_bucket()
    engine._prune_stale_buckets_locked(id(asyncio.get_running_loop()))

    fail_open = StubPgConn(fail_batch=True)
    engine.raw_conn_factory = lambda: fail_open
    with pytest.raises(ConnectionError):
        await engine._open_connection()
    assert fail_open.is_closed is True
    with pytest.raises(ConnectionError):
        await engine.acquire()
    assert not bucket.sem.locked()

    bad_idle = StubPgConn(fail_batch=True)
    good_conn = StubPgConn(rows=[text_res("ok", col_name="v")])
    engine._search_path_sql = None
    engine.raw_conn_factory = lambda: good_conn
    bucket.idle.append(bad_idle)
    acquired = await engine.acquire()
    assert acquired is good_conn
    assert bad_idle.is_closed is True
    engine.release(acquired)

    assert await engine.execute_compiled_silent(SimpleNamespace(sql="SELECT 'ok'")) == (
        [("ok",)],
        1,
    )
    good_conn._stub_rows = []
    assert await engine.execute_compiled_silent(SimpleNamespace(sql="SELECT 1")) == ([], 0)
    good_conn.fail_batch = True
    with pytest.raises(_errs.WireTransportError):
        await engine.execute_silent([_wt_mod.WireStmt(sql="SELECT 1")])
    with pytest.raises(_errs.WireTransportError):
        await engine.open_listener(["ch1"])
    assert len(engine._listeners) == 0

    tx_engine = _eng_mod.PoolEngine(
        dsn,
        max_size=1,
        search_path_sql=None,
        pool_mode=PoolMode.TRANSACTION,
        prepared_statements=True,
        config=_opts.PoolConfig(),
    )
    with pytest.raises(RuntimeError, match="pool_mode='direct'"):
        await tx_engine.open_listener(["ch1"])
    tx_engine._created_pid = os.getpid() + 1
    with pytest.raises(pgd.errors.PgdormError, match=r"os\.fork"):
        await tx_engine.acquire()
    tx_engine._created_pid, tx_engine._closed = os.getpid(), True
    with pytest.raises(_errs.WireTransportError, match="Pool is closed"):
        await tx_engine.acquire()

    assert engine.dsn == dsn
    assert "***" in engine.redacted_dsn
    life_engine = StubPoolEngine(
        dsn,
        max_size=2,
        search_path_sql=None,
        pool_mode=PoolMode.DIRECT,
        prepared_statements=True,
        config=_opts.PoolConfig(max_lifetime=0.001),
    )
    expired = StubPgConn()
    assert life_engine._is_conn_expired(expired, now=expired.created_at + 10.0)
    life_engine.release(expired)
    assert expired.is_closed is True
    idle_engine = StubPoolEngine(
        dsn,
        max_size=2,
        search_path_sql=None,
        pool_mode=PoolMode.DIRECT,
        prepared_statements=True,
        config=_opts.PoolConfig(max_lifetime=None, idle_timeout=0.001),
    )
    idle_conn = StubPgConn()
    assert idle_engine._is_conn_expired(idle_conn, now=idle_conn.last_used_at + 10.0)

    other_loop = SimpleNamespace(is_closed=lambda: False, is_running=lambda: True)
    other_bucket = _eng_mod.LoopBucket(other_loop, 2)  # ty: ignore[invalid-argument-type]
    in_use = StubPgConn()
    in_use.initialized_temps.add("tmp_t")
    other_bucket.in_use.add(in_use)
    life_engine._buckets[999_999] = other_bucket
    life_engine._prune_stale_buckets_locked(id(asyncio.get_running_loop()))
    assert 999_999 in life_engine._buckets
    life_engine.clear_temp_table_cache({"tmp_t"})
    assert "tmp_t" not in in_use.initialized_temps
    await life_engine.close()
    assert in_use.is_closed is True
    life_engine.clear_temp_table_cache({"tmp_t"})


async def test_driver_conn_stream_errors_hydrate_and_trace_edge_cases() -> None:
    ds = importlib.import_module("pgdorm.runtime._primitives._driver_stream")
    hyd = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    re_mod = importlib.import_module("pgdorm.runtime._exec._read_executor")
    tr = importlib.import_module("pgdorm.runtime._primitives._trace")
    loaders_mod = importlib.import_module("pgdorm.runtime._primitives._pg_loaders")

    assert _conn_mod.merge_startup_options("-c a=1", "-c b=2") == "-c a=1 -c b=2"
    assert [_conn_mod._build_tx_status_bytes(s) for s in (0, 2, 3)] == [b"I", b"T", b"E"]
    assert (
        _wt_mod.parse_command_tag_rows("CREATE TABLE"),
        _wt_mod.parse_command_tag_rows("INSERT 0 3"),
    ) == (0, 3)
    with pytest.raises(TypeError, match="must be a str or callable"):
        _eng_mod.validate_secret_provider(123, "password")

    assert loaders_mod._decode_multirange_text("{}", 23) == []
    mr = loaders_mod._decode_multirange_text("{[1,5),[10,20]}", 23)
    assert len(mr) == 2
    assert (mr[0].lower, mr[0].upper, mr[0].upper_inc) == (1, 5, False)

    pm: Any = _conn_mod._make_tracking_prepare_manager(threshold=0, cap=8)
    assert pm.clear() is False
    pm._names[("q", ())] = b"_pg3_0"
    assert pm.clear() is True

    class _StubPgRes:
        def __init__(
            self, ntuples: int, fmt: int, getter: Callable[[int, int], bytes | None]
        ) -> None:
            self.ntuples, self.status, self._fmt, self._getter = (
                ntuples,
                int(pq.ExecStatus.TUPLES_OK),
                fmt,
                getter,
            )

        def fformat(self, _col: int, /) -> int:
            return self._fmt

        def get_value(self, row: int, col: int, /) -> bytes | None:
            return self._getter(row, col)

    class _StubCur:
        description, rowcount, statusmessage = (), 0, ""

        def __init__(self, pgresult: _StubPgRes | None) -> None:
            self.pgresult = pgresult

    class _StubLoader:
        def load(self, data: bytes) -> object:
            return data

    txt_col = (make_col("j", 114, 0),)
    bin_col = (make_col("j", 3802, 1),)
    raw_res = _StubPgRes(2, 0, lambda r, _c: None if r == 0 else b'{"ok":1}')
    assert _conn_mod._extract_raw_json_rows(_StubCur(raw_res), txt_col) == [None, b'{"ok":1}']
    assert _conn_mod._extract_raw_json_rows(
        _StubCur(_StubPgRes(1, 1, lambda _r, _c: b'\x01{"ok":1}')), bin_col
    ) == [b'{"ok":1}']
    assert _conn_mod._extract_raw_json_rows(_StubCur(None), txt_col) == []
    assert _conn_mod._format_tid_arr([(1, 2)]) == ["(1,2)"]
    assert _conn_mod._decode_client_json_cell(None, txt_col[0], _StubLoader()) is None
    assert (
        _conn_mod._extract_client_json_rows(_StubCur(None), txt_col, _conn_mod._template_adapters())
        == []
    )
    ok_cur = _StubCur(_StubPgRes(0, 0, lambda _r, _c: None))
    assert _conn_mod._find_failed_cursor_index([ok_cur, _StubCur(None)]) == 1

    bare = _conn_mod.PgConnection(
        StubRawConn(closed=False, pgconn=None), HS_18, prep_mgr=StubPrepMgr()
    )
    bare.close()
    assert bare.is_closed is True
    bare.clear_prepared_cache()
    bare._handle_batch_err_cache("0A000", None)
    bare._handle_batch_err_cache("0A000", "SELECT 1")
    bare._handle_batch_err_cache("26000", "SELECT 2")
    assert "SELECT 1" in bare._bypass_sqls

    flushes: list[Any] = []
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
    with pytest.raises(_errs.WireTransportError):
        ds._handle_stream_psy_error(
            bare,
            _wt_mod.WireStmt(sql="SELECT 1"),
            psycopg.OperationalError("link lost"),
            stmt_index=0,
            err_holder=[],
        )
    assert bare.poisoned is True

    assert _errs._startup_fatal_sqlstate('FATAL: role "bob" does not exist') == "28000"
    assert _errs._startup_fatal_sqlstate('FATAL: database "x" does not exist') == "3D000"
    assert _errs._startup_fatal_sqlstate("FATAL: unknown startup crash") == "08006"
    assert (
        _errs._is_tls_handshake_error("server does not support SSL"),
        _errs._is_tls_handshake_error("SSL error: bad cert"),
    ) == (False, True)
    for exc_in, exp_cls in (
        (psycopg.errors.ConnectionTimeout("timed out"), _errs.WireTimeoutError),
        (psycopg.errors.UniqueViolation("dup"), _errs.PostgresError),
        (psycopg.OperationalError("SSL error: verify failed"), _errs.WireTransportError),
        (psycopg.OperationalError('FATAL: database "x" does not exist'), _errs.PostgresError),
        (psycopg.OperationalError("plain transport drop"), _errs.WireTransportError),
    ):
        assert isinstance(_errs.translate_wire_error(exc_in), exp_cls)

    class _NonPsyError(Exception):
        pass

    _NonPsyError.__module__ = "psycopg.custom"
    non_psy = _NonPsyError("keep")
    assert _errs.translate_wire_error(non_psy) is non_psy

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
    assert (
        re_mod.require_cardinality(
            0,
            allow_none=True,
            ctx=re_mod.resolve_query_error_context(
                compiled=pgd.compile(pgd.select_expr(pgd.lit(1)))
            ),
        )
        is False
    )

    trace = tr.Trace()
    trace._events.append(
        _opts.WireFlushInfo(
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
    trace_h = tr.Trace()
    trace_h._events.append(
        _opts.WireFlushInfo(
            statements=(
                _wt_mod.ExecutedStmtInfo(
                    sql="SELECT 1", op_tag="t1", shape_hash=12345, prepared_hit=True
                ),
            ),
            sync_count=1,
            wall_us=5,
        )
    )
    assert trace_h.all_prepared_cache_hits is True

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

    with pytest.raises(_errs.WireTransportError, match="Invalid PostgreSQL DSN"):
        await _eng_mod.PoolEngine.create(
            "   ",
            max_size=1,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=_opts.PoolConfig(),
        )
    assert await bare.execute_batch([]) == []
    with pytest.raises(RuntimeError, match="PostgreSQL 19"):
        await bare.execute_batch([_wt_mod.WireStmt(sql="SELECT 1", requires_pg19=True)])

    ok_copy = _conn_mod.PgConnection(_FakeCopyConn(None), HS_18, prep_mgr=StubPrepMgr())
    assert await ok_copy.execute_copy_in("COPY t FROM STDIN", (23,), [(1,)]) == 1
    assert await ok_copy.execute_copy_in("COPY t FROM STDIN", (23,), (), column_arrays=[[1]]) == 1
    for exc_c, exp_c in (
        (psycopg.OperationalError("dropped"), _errs.WireTransportError),
        (asyncio.CancelledError(), asyncio.CancelledError),
        (RuntimeError("copy boom"), RuntimeError),
    ):
        cc = _conn_mod.PgConnection(_FakeCopyConn(exc_c), HS_18, prep_mgr=StubPrepMgr())
        with pytest.raises(exp_c):
            await cc.execute_copy_in("COPY t FROM STDIN", (23,), [(1,)])
        assert cc.poisoned is True

    cur_calls: list[dict[str, object]] = []

    class _FakeStreamConn(psycopg.AsyncConnection):
        def cursor(self, *_args: object, **kwargs: object) -> Any:
            cur_calls.append(kwargs)
            return kwargs

    sc = _FakeStreamConn.__new__(_FakeStreamConn)
    ds._open_stream_cursor(sc, _wt_mod.WireStmt(sql="SELECT 1"), use_bin=True)
    ds._open_stream_cursor(
        sc,
        _wt_mod.WireStmt(sql="SELECT 1", row_factory_builder=lambda _c: lambda r: r),
        use_bin=False,
    )
    assert cur_calls[0] == {"binary": True}
    assert cur_calls[1]["binary"] is False
    assert "row_factory" in cur_calls[1]

    class _BoomConn(_conn_mod.PgConnection):
        async def _send_pipeline_burst(
            self,
            stmts: list[Any],
            prepared_params: list[tuple[object, ...] | None],
            cursors: list[Any],
            hits: list[bool],
        ) -> None:
            raise RuntimeError("boom")

    boom_conn = _BoomConn(StubRawConn(closed=False, pgconn=None), HS_18, prep_mgr=StubPrepMgr())
    with pytest.raises(RuntimeError, match="boom"):
        await boom_conn.execute_batch([_wt_mod.WireStmt(sql="SELECT 1")])
    assert boom_conn.poisoned is True

    doc_m = importlib.import_module("pgdorm.runtime._pool._doctor")

    class _FakeDocConn:
        handshake = _wt_mod.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=101,
            tls_active=False,
            channel_binding=False,
        )

        async def execute_batch(self, _stmts: list[Any]) -> list[Any]:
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

    chk = await doc_m._probe_pooler_mode(
        cast(Any, SimpleNamespace(pool_mode=PoolMode.TRANSACTION, _engine=_FakeDocEng()))
    )
    assert chk.status.value == "pass"
    assert "transaction pooler verified" in chk.detail
    assert (
        importlib.import_module("pgdorm.runtime._primitives._hydrate_targets").hydrate_nested_into(
            (), []
        )
        == []
    )


async def test_direct_prepared_single_statement_guardrails() -> None:
    pm = StubPrepMgr()
    sql_b = b"SELECT $1::int4"
    assert _conn_mod._is_stmt_prepared(pm, sql_b, (23,), (1,)) is False
    pm._names[(sql_b, (23,))] = b"_pg3_0"
    assert _conn_mod._is_stmt_prepared(pm, sql_b, (23,), (1,)) is True
    assert _conn_mod._is_stmt_prepared(pm, sql_b, (), (1,)) is False
    assert _conn_mod._is_stmt_prepared(pm, sql_b, (23,), (None,)) is False
    pm._names[(b"SELECT $1", (0,))] = b"_pg3_1"
    assert _conn_mod._is_stmt_prepared(pm, b"SELECT $1", (0,), ("ok",)) is True
    assert _conn_mod._is_stmt_prepared(pm, b"SELECT $1", (0,), (None,)) is True
    assert _conn_mod._is_stmt_prepared(pm, b"SELECT $1", (0,), (42,)) is False
    pm._names[(b"SELECT 1", ())] = b"_pg3_2"
    assert _conn_mod._is_stmt_prepared(pm, b"SELECT 1", (), None) is True
    pm._to_flush.append(b"_pg3_old")
    assert _conn_mod._is_stmt_prepared(pm, sql_b, (23,), (1,)) is False
    pm._to_flush.clear()

    pipeline_calls = 0
    direct_calls = 0
    cancel_calls = 0
    fail_mode: str | None = None

    class _CountingConn(psycopg.AsyncConnection):
        pgconn = cast(Any, SimpleNamespace(transaction_status=0, status=pq.ConnStatus.BAD))

        @asynccontextmanager
        async def pipeline(self) -> AsyncGenerator[object]:
            nonlocal pipeline_calls
            pipeline_calls += 1
            yield self

        def cursor(self, *_args: object, **_kwargs: object) -> Any:
            in_pipe = pipeline_calls

            class _Cur:
                async def execute(self, *_a: object, **_k: object) -> None:
                    nonlocal direct_calls
                    if in_pipe == pipeline_calls:
                        direct_calls += 1
                    pm.last_hit = True
                    if fail_mode == "psy":
                        raise psycopg.errors.UniqueViolation("dup")
                    if fail_mode == "cancel":
                        raise asyncio.CancelledError

            return _Cur()

        async def cancel_safe(
            self,
            *,
            timeout: float = 30.0,  # noqa: ASYNC109 — mirrors psycopg AsyncConnection.cancel_safe
        ) -> None:
            nonlocal cancel_calls
            _ = timeout
            cancel_calls += 1

    raw = _CountingConn.__new__(_CountingConn)
    conn = _conn_mod.PgConnection(raw, HS_18, prep_mgr=pm, prepared_statements=True)

    # Prepared single binary statement bypasses pipeline().
    stmt = _wt_mod.WireStmt(sql="SELECT 1", cacheable=True, result_binary=True)
    hits: list[bool] = []
    await conn._send_pipeline_burst([stmt], [None], [], hits)
    assert pipeline_calls == 0
    assert hits == [True]

    # Direct path records prepared_hit=True even when cur.execute() raises a PG error.
    fail_mode = "psy"
    err_hits: list[bool] = []
    with pytest.raises(psycopg.errors.UniqueViolation):
        await conn._send_pipeline_burst([stmt], [None], [], err_hits)
    assert pipeline_calls == 0
    assert err_hits == [True]

    # Direct path cancellation poisons the connection and invokes cancel_safe().
    fail_mode = "cancel"
    with pytest.raises(asyncio.CancelledError):
        await conn._send_pipeline_burst([stmt], [None], [], [])
    assert conn.poisoned is True
    assert cancel_calls == 1
    conn.poisoned = False
    fail_mode = None

    # Guardrails fall back to pipeline(): dirty stream mode, text result format, uncached, batch.
    conn._dirty_stream_mode = True
    await conn._send_pipeline_burst([stmt], [None], [], [])
    assert pipeline_calls == 1
    assert conn._dirty_stream_mode is False

    txt_stmt = _wt_mod.WireStmt(sql="SELECT 1", cacheable=True, result_formats=(0,))
    await conn._send_pipeline_burst([txt_stmt], [None], [], [])
    assert pipeline_calls == 2

    uncached = _wt_mod.WireStmt(sql="SELECT 1", cacheable=False)
    await conn._send_pipeline_burst([uncached], [None], [], [])
    assert pipeline_calls == 3

    await conn._send_pipeline_burst([stmt, stmt], [None, None], [], [])
    assert pipeline_calls == 4
    assert direct_calls >= 3
