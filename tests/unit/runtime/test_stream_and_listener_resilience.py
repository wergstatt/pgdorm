"""Unit tests for streaming resilience, timeout restoration, and listener reconnect hygiene."""

import asyncio
import importlib
from collections.abc import AsyncGenerator, Callable
from types import SimpleNamespace, TracebackType
from typing import Any

import psycopg
import pytest

import pgdorm as pgd
from pgdorm.enums import PoolMode
from tests.test_support.dorm import Region

pytestmark = pytest.mark.unit

_dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_ds = importlib.import_module("pgdorm.runtime._primitives._driver_stream")
_dl = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
_eng = importlib.import_module("pgdorm.runtime._primitives._engine")
_errs = importlib.import_module("pgdorm.runtime._primitives._errors")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
_opts = importlib.import_module("pgdorm.runtime._primitives._options")
_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_pl = importlib.import_module("pgdorm.runtime._pool._listener")


class _StubPrepMgr:
    prepare_threshold: int | None = None
    prepared_max: int = 8
    last_hit: bool = False

    def __init__(self) -> None:
        self._names: dict[object, bytes] = {}
        self._counts: dict[object, int] = {}
        self._to_flush: list[bytes] = []

    def clear(self) -> bool:
        return False


class _StubPgHandle:
    def __init__(self, status: int = 2) -> None:
        self.transaction_status = status

    def finish(self) -> None:
        return None


class _FakeStreamCursor(psycopg.AsyncCursor[Any]):
    def __init__(
        self,
        rows: list[tuple[object, ...]],
        *,
        exc_at_index: tuple[int, BaseException] | None = None,
    ) -> None:
        self._rows = rows
        self._exc_at_index = exc_at_index
        self._desc = [SimpleNamespace(name="v", type_code=23)]
        self.pgresult: Any = SimpleNamespace(fformat=lambda _i: 1)

    @property
    def description(self) -> Any:
        return self._desc

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc_val, exc_tb)

    async def stream(
        self,
        query: Any,
        params: Any = None,
        *,
        binary: bool | None = None,
        size: int = 1,
    ) -> AsyncGenerator[tuple[object, ...]]:
        _ = (query, params, binary, size)
        for idx, row in enumerate(self._rows):
            if self._exc_at_index is not None and idx == self._exc_at_index[0]:
                raise self._exc_at_index[1]
            yield row


class _FakeStreamRawConn(psycopg.AsyncConnection[Any]):
    def __init__(
        self,
        cursors: list[_FakeStreamCursor],
        *,
        tx_status: int = 2,
    ) -> None:
        self._cursors = list(cursors)
        self._pg_handle = _StubPgHandle(tx_status)

    @property
    def closed(self) -> bool:
        return False

    @property
    def broken(self) -> bool:
        return False

    @property
    def pgconn(self) -> Any:
        return self._pg_handle

    def cursor(self, *_args: object, **_kwargs: object) -> Any:
        return self._cursors.pop(0)


class _StreamPgConn(_dc.PgConnection):
    def __init__(
        self,
        raw: _FakeStreamRawConn,
        *,
        on_batch: Callable[[list[Any]], list[Any]] | None = None,
    ) -> None:
        hs = _wt.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=1,
            tls_active=False,
            channel_binding=False,
        )
        super().__init__(raw, hs, prep_mgr=_StubPrepMgr(), prepared_statements=False)
        self._on_batch = on_batch
        self.batches: list[list[str]] = []

    async def execute_batch(
        self,
        stmts: list[Any],
        *,
        on_flush: object = None,
        stmt_offset: int = 0,
        report_stmt_index: bool = False,
        per_statement_timing: bool = False,
    ) -> list[Any]:
        _ = (on_flush, stmt_offset, report_stmt_index, per_statement_timing)
        self.batches.append([s.sql for s in stmts])
        if self._on_batch is not None:
            return self._on_batch(stmts)
        return [
            _wt.WireStmtResult(
                columns=(),
                rows=[],
                rows_affected=0,
                command_tag="OK",
                prepared_hit=False,
                sql=s.sql,
                op_tag=None,
            )
            for s in stmts
        ]


class _StreamEngine(_eng.PoolEngine):
    def __init__(self) -> None:
        super().__init__(
            "postgresql://u:p@127.0.0.1:5432/db",
            max_size=2,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=False,
            config=_opts.PoolConfig(),
        )

    def record_flush(self, summary: Any) -> None:
        _ = summary


async def test_stream_query_batches_poisons_on_transport_and_cancel_even_when_keep_alive() -> None:
    stmt = _wt.WireStmt(sql="SELECT 1")

    # 1. PsyError without sqlstate poisons conn even when keep_conn_alive=True.
    cur_err = _FakeStreamCursor([(1,)], exc_at_index=(0, psycopg.OperationalError("socket died")))
    conn_err = _StreamPgConn(_FakeStreamRawConn([cur_err]))
    gen_err = _ds.stream_query_batches(conn_err, stmt, batch_size=1, keep_conn_alive=True)
    with pytest.raises(_errs.WireTransportError, match="socket died"):
        await anext(gen_err)
    assert conn_err.poisoned is True

    # 2. asyncio.CancelledError poisons conn even when keep_conn_alive=True.
    cur_can = _FakeStreamCursor([(1,)], exc_at_index=(0, asyncio.CancelledError()))
    conn_can = _StreamPgConn(_FakeStreamRawConn([cur_can]))
    gen_can = _ds.stream_query_batches(conn_can, stmt, batch_size=1, keep_conn_alive=True)
    with pytest.raises(asyncio.CancelledError):
        await anext(gen_can)
    assert conn_can.poisoned is True

    # 3. Early GeneratorExit with keep_conn_alive=False poisons conn.
    cur_early = _FakeStreamCursor([(1,), (2,)])
    conn_early = _StreamPgConn(_FakeStreamRawConn([cur_early]))
    gen_early = _ds.stream_query_batches(conn_early, stmt, batch_size=1, keep_conn_alive=False)
    assert (await anext(gen_early))[1] == [(1,)]
    await gen_early.aclose()
    assert conn_early.poisoned is True

    # 4. Early GeneratorExit with keep_conn_alive=True executes suffix_stmts (timeout restore).
    cur_suf = _FakeStreamCursor([(1,), (2,)])
    conn_suf = _StreamPgConn(_FakeStreamRawConn([cur_suf]))
    suf = [_wt.WireStmt(sql="SELECT set_config('statement_timeout', '0', true)", silent=True)]
    gen_suf = _ds.stream_query_batches(
        conn_suf, stmt, batch_size=1, suffix_stmts=suf, keep_conn_alive=True
    )
    assert (await anext(gen_suf))[1] == [(1,)]
    await gen_suf.aclose()
    assert conn_suf.poisoned is False
    assert conn_suf.batches == [[suf[0].sql]]

    # 5. Early GeneratorExit suffix failure poisons conn cleanly.
    cur_suf_fail = _FakeStreamCursor([(1,), (2,)])
    conn_suf_fail = _StreamPgConn(
        _FakeStreamRawConn([cur_suf_fail]),
        on_batch=lambda _s: (_ for _ in ()).throw(ConnectionResetError("restore failed")),
    )
    gen_suf_fail = _ds.stream_query_batches(
        conn_suf_fail, stmt, batch_size=1, suffix_stmts=suf, keep_conn_alive=True
    )
    assert (await anext(gen_suf_fail))[1] == [(1,)]
    await gen_suf_fail.aclose()
    assert conn_suf_fail.poisoned is True


async def test_tx_stream_drains_prior_stream_and_marks_aborted_on_cancel() -> None:
    cur1 = _FakeStreamCursor([(1,), (2,)])
    cur2 = _FakeStreamCursor([(10,)])
    conn = _StreamPgConn(_FakeStreamRawConn([cur1, cur2]))
    tx = _tx.Transaction(_StreamEngine(), conn)

    q = pgd.select_expr(pgd.lit(1))
    s1 = tx.stream(q, batch_size=1)
    assert await anext(s1) == [(1,)]

    # Opening s2 while s1 is still active drains s1 cleanly without clobbering s2's tracking.
    s2 = tx.stream(q, batch_size=1)
    assert tx._active_stream is s2
    assert await anext(s2) == [(10,)]
    assert tx._active_stream is s2
    with pytest.raises(StopAsyncIteration):
        await anext(s2)
    assert tx._active_stream is None
    # Continuing the preempted outer stream fails loudly with StreamInterruptedError.
    with pytest.raises(pgd.errors.StreamInterruptedError, match="ended early"):
        await anext(s1)

    # CancelledError inside tx.stream() marks tx aborted & poisons conn.
    cur_cancel = _FakeStreamCursor([(1,)], exc_at_index=(0, asyncio.CancelledError()))
    conn_c = _StreamPgConn(_FakeStreamRawConn([cur_cancel]))
    tx_c = _tx.Transaction(_StreamEngine(), conn_c)
    s_cancel = tx_c.stream(pgd.select(Region), batch_size=1)
    with pytest.raises(asyncio.CancelledError):
        await anext(s_cancel)
    assert tx_c._aborted is True
    assert conn_c.poisoned is True


async def test_raw_listener_reconnect_closes_failed_conn_and_handles_silent_eof() -> None:
    closed_conns: list[object] = []

    class _ListenerConn(_dc.PgConnection):
        def __init__(
            self,
            *,
            fail_listen: bool = False,
            closed_after_wait: bool = False,
            note: Any = None,
        ) -> None:
            hs = _wt.HandshakeResult(
                server_version="19.0",
                server_version_num=190_000,
                backend_pid=1,
                tls_active=False,
                channel_binding=False,
            )
            raw = SimpleNamespace(closed=False, broken=False, pgconn=None, adapters=None)
            super().__init__(raw, hs, prep_mgr=_StubPrepMgr())
            self._fail_listen = fail_listen
            self._closed_after_wait = closed_after_wait
            self._note = note

        def close(self) -> None:
            self._closed = True
            closed_conns.append(self)

        async def execute_batch(
            self,
            stmts: list[Any],
            *,
            on_flush: object = None,
            stmt_offset: int = 0,
            report_stmt_index: bool = False,
            per_statement_timing: bool = False,
        ) -> list[Any]:
            _ = (stmts, on_flush, stmt_offset, report_stmt_index, per_statement_timing)
            if self._fail_listen:
                raise ConnectionResetError("subscribe failed")
            return []

        async def wait_notification(self, timeout_s: float | None = None) -> Any:
            _ = timeout_s
            if self._closed_after_wait:
                self._closed = True
                return None
            return self._note

    # 1. Failed subscribe in _reconnect() closes the new conn instead of leaking it in self._conn.
    bad_new = _ListenerConn(fail_listen=True)
    good_new = _ListenerConn(
        note=_wt.RawNotification(pid=9, channel="ev", payload="hi", reconnected=False)
    )
    connect_queue: list[_ListenerConn] = [bad_new, good_new]

    async def _connect() -> _dc.PgConnection:
        return connect_queue.pop(0)

    initial = _ListenerConn(closed_after_wait=True)
    raw_listener = _dl.RawListener(initial, ["ev"], connect_fn=_connect, auto_reconnect=True)
    got_gap = await raw_listener.recv()
    assert isinstance(got_gap, pgd.ListenGap)
    got = await raw_listener.recv()
    assert isinstance(got, _wt.RawNotification)
    assert got.payload == "hi"
    assert got.reconnected is True
    assert bad_new in closed_conns
    assert raw_listener._conn is good_new

    # 2. Dynamic Listener.listen() / unlisten() require typed pgd.Channel handles.
    ch = pgd.Channel("valid_ch")
    listener = _pl.Listener(raw_listener, decoders={"ev": lambda s: s})
    with pytest.raises(TypeError, match=r"requires a typed pgd\.Channel"):
        await listener.listen("")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"requires a typed pgd\.Channel"):
        await listener.unlisten("bad\x00ch")  # ty: ignore[invalid-argument-type]
    await listener.listen(ch)
    await listener.unlisten(ch)


async def test_stream_flush_preserves_shape_hash_and_savepoint_rollback_not_cacheable() -> None:
    # 1. _emit_stream_flush preserves non-zero shape_hash in BatchFlushSummary
    flushes: list[Any] = []
    _ds._emit_stream_flush(
        flushes.append,
        stmt=_wt.WireStmt(sql="SELECT 1", op_tag="stream.q", shape_hash=0x12345678),
        pre_infos=[],
        suf=[],
        metrics=(1, 3, 0),
        err_info=None,
    )
    assert len(flushes) == 1
    assert flushes[0].statements[0].shape_hash == 0x12345678

    # 2. Savepoint exception unwind emits cacheable=False for both ROLLBACK TO and RELEASE
    sp_mod = importlib.import_module("pgdorm.runtime._exec._savepoint")
    recorded_stmts: list[list[Any]] = []

    class _RecordingSpConn:
        is_closed = False
        poisoned = False
        tx_status = b"T"

        async def execute_batch(self, stmts: list[Any], **_kw: object) -> list[Any]:
            recorded_stmts.append(list(stmts))
            return [
                _wt.WireStmtResult(
                    columns=(),
                    rows=[],
                    rows_affected=0,
                    command_tag="",
                    prepared_hit=False,
                    sql=s.sql,
                    op_tag=None,
                )
                for s in stmts
            ]

    sp_conn: Any = _RecordingSpConn()
    tx_sp = _tx.Transaction(_StreamEngine(), sp_conn)
    with pytest.raises(RuntimeError, match="sp-boom"):
        async with sp_mod.Savepoint(tx_sp, "sp_1"):
            raise RuntimeError("sp-boom")
    unwind_batch = [
        s
        for batch in recorded_stmts
        for s in batch
        if "ROLLBACK TO SAVEPOINT" in s.sql or "RELEASE SAVEPOINT" in s.sql
    ]
    assert len(unwind_batch) == 2
    assert all(s.cacheable is False for s in unwind_batch)
