"""Unit tests for cancellation safety, OutcomeUnknownError on COMMIT, and unwinding cleanup."""

import asyncio
import importlib
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

import pgdorm as pgd
from pgdorm.enums import PoolMode
from tests.test_support.dorm import DoorEvent, Guest, Region
from tests.test_support.external_fk_fixtures import ExternalOrderTemp, TempTreeNode

pytestmark = pytest.mark.unit

_dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_eng = importlib.import_module("pgdorm.runtime._primitives._engine")
_errs = importlib.import_module("pgdorm.runtime._primitives._errors")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
_opts = importlib.import_module("pgdorm.runtime._primitives._options")
_txs = importlib.import_module("pgdorm.runtime._exec._tx_settings")
_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_ddl = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
_ps = importlib.import_module("pgdorm.runtime._exec._probe_schema")
_sc = importlib.import_module("pgdorm.runtime._sql_cov")


def _empty_result(sql: str = "SELECT 1", rows_affected: int = 0) -> Any:
    return _wt.WireStmtResult(
        columns=(),
        rows=[],
        rows_affected=rows_affected,
        command_tag="OK",
        prepared_hit=False,
        sql=sql,
        op_tag=None,
    )


def _one_row_result(val: object = 1, sql: str = "SELECT 1") -> Any:
    return _wt.WireStmtResult(
        columns=(_wt.ColumnDesc(name="v", type_oid=23, format_code=1),),
        rows=[(val,)],
        rows_affected=1,
        command_tag="SELECT 1",
        prepared_hit=False,
        sql=sql,
        op_tag=None,
    )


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
    def __init__(self, status: int) -> None:
        self.transaction_status = status

    def finish(self) -> None:
        return None


class _StubRaw:
    def __init__(self, *, closed: bool, status: int) -> None:
        self.closed = closed
        self.broken = False
        self.pgconn = _StubPgHandle(status)
        self.adapters: object = None


class _ScriptedConn(_dc.PgConnection):
    def __init__(
        self,
        handler: Callable[[list[Any]], list[Any]],
        *,
        tx_status: bytes = b"T",
        is_closed: bool = False,
        poisoned: bool = False,
    ) -> None:
        status_int = {b"I": 0, b"T": 2, b"E": 3}.get(tx_status, 0)
        hs = _wt.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=1,
            tls_active=False,
            channel_binding=False,
        )
        super().__init__(
            _StubRaw(closed=is_closed, status=status_int),
            hs,
            prep_mgr=_StubPrepMgr(),
            prepared_statements=False,
        )
        self._closed = is_closed
        self.poisoned = poisoned
        self._handler = handler
        self.recorded_batches: list[list[str]] = []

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
        self.recorded_batches.append([s.sql for s in stmts])
        return self._handler(stmts)

    async def execute_copy_in(
        self,
        copy_sql: str,
        col_oids: tuple[int, ...],
        rows: Sequence[tuple[object, ...]],
        *,
        binary: bool = True,
        on_flush: object = None,
        column_arrays: Sequence[Sequence[object]] | None = None,
    ) -> int:
        _ = (col_oids, binary, on_flush)
        self.recorded_batches.append([copy_sql])
        out = self._handler([_wt.WireStmt(sql=copy_sql)])
        n_rows = len(column_arrays[0]) if column_arrays else len(rows)
        return n_rows if out is not None else 0


class _ScriptedEngine(_eng.PoolEngine):
    def __init__(
        self,
        conn: _ScriptedConn,
        *,
        pool_mode: PoolMode = PoolMode.DIRECT,
        search_path_sql: str | None = None,
    ) -> None:
        super().__init__(
            "postgresql://u:p@127.0.0.1:5432/db",
            max_size=2,
            search_path_sql=search_path_sql,
            pool_mode=pool_mode,
            prepared_statements=False,
            config=_opts.PoolConfig(),
        )
        self._scripted_conn = conn
        self.server_version = "19.0"
        self.server_version_num = 190_000
        self.released: list[object] = []

    async def acquire(self) -> _ScriptedConn:
        return self._scripted_conn

    def release(self, conn: Any) -> None:
        self.released.append(conn)

    def record_flush(self, summary: Any) -> None:
        _ = summary


def test_outcome_unknown_and_wire_timeout_hierarchy() -> None:
    assert issubclass(pgd.errors.OutcomeUnknownError, _errs.WireTransportError)
    assert issubclass(pgd.errors.WireTimeoutError, _errs.WireTransportError)
    assert issubclass(pgd.errors.WireTimeoutError, TimeoutError)

    existing = pgd.errors.OutcomeUnknownError("already unknown")
    assert _errs.outcome_unknown_on_commit(existing) is existing

    from_transport = _errs.outcome_unknown_on_commit(ConnectionResetError("eof"))
    assert isinstance(from_transport, pgd.errors.OutcomeUnknownError)
    assert "mid-COMMIT" in str(from_transport)

    from_timeout = _errs.outcome_unknown_on_commit(pgd.errors.WireTimeoutError("timed out"))
    assert isinstance(from_timeout, pgd.errors.OutcomeUnknownError)

    ser_err = _errs.pg_error_from_fields(_wt.PgErrorFields(sqlstate="40001", message="serialize"))
    assert _errs.outcome_unknown_on_commit(ser_err) is ser_err

    cancel = asyncio.CancelledError()
    assert _errs.outcome_unknown_on_commit(cancel) is cancel


async def test_send_pipeline_burst_suppresses_cancel_safe_error() -> None:
    cancel_calls = 0

    class _CancelBoomConn(psycopg.AsyncConnection):
        @asynccontextmanager
        async def pipeline(self) -> AsyncGenerator[object]:
            yield self

        def cursor(self, *_args: object, **_kwargs: object) -> Any:
            class _Cur:
                async def execute(self, *_a: object, **_k: object) -> None:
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
            raise psycopg.errors.CancellationTimeout("cancel timed out")

    hs = _wt.HandshakeResult(
        server_version="19.0",
        server_version_num=190_000,
        backend_pid=1,
        tls_active=False,
        channel_binding=False,
    )
    raw = _CancelBoomConn.__new__(_CancelBoomConn)
    object.__setattr__(raw, "pgconn", SimpleNamespace(status=psycopg.pq.ConnStatus.BAD, socket=-1))
    conn = _dc.PgConnection(raw, hs, prep_mgr=_StubPrepMgr(), prepared_statements=False)
    with pytest.raises(asyncio.CancelledError):
        await conn._send_pipeline_burst([_wt.WireStmt(sql="SELECT 1")], [None], [], [])
    assert conn.poisoned is True
    assert cancel_calls == 1


async def test_tx_context_unwinding_cleanup_and_commit_outcome_unknown() -> None:
    def _fail_rollback(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "ROLLBACK":
            raise ConnectionResetError("rollback broken")
        return [_empty_result(s.sql) for s in stmts]

    class _BadStream:
        async def aclose(self) -> None:
            raise RuntimeError("drain boom")

    async def _run_tx_case(
        eng: _ScriptedEngine,
        *,
        setup: Callable[[Any], object],
        exc: BaseException | None = None,
    ) -> None:
        async with _tx._TxContext(
            eng,
            search_path=None,
            pool_mode=PoolMode.DIRECT,
            options=_opts.TxOptions(),
            tx_cls=_tx.Transaction,
        ) as tx:
            setup(tx)
            if exc is not None:
                raise exc

    # 1. Unwinding exception preserved even when stream drain and ROLLBACK both fail.
    conn1 = _ScriptedConn(_fail_rollback, tx_status=b"T")
    eng1 = _ScriptedEngine(conn1)
    with pytest.raises(KeyError, match="original"):
        await _run_tx_case(
            eng1,
            setup=lambda tx: setattr(tx, "_active_stream", _BadStream()),
            exc=KeyError("original"),
        )
    assert conn1.poisoned is True

    # 2. Unwinding when tx._begun and ROLLBACK fails directly (no broken stream).
    conn2 = _ScriptedConn(_fail_rollback, tx_status=b"T")
    eng2 = _ScriptedEngine(conn2)
    with pytest.raises(ValueError, match="user boom"):
        await _run_tx_case(
            eng2,
            setup=lambda _tx: None,
            exc=ValueError("user boom"),
        )
    assert conn2.poisoned is True

    # 3. Unwinding when tx was already committed skips rollback.
    conn3 = _ScriptedConn(_fail_rollback, tx_status=b"T")
    eng3 = _ScriptedEngine(conn3)
    with pytest.raises(ValueError, match="post-commit boom"):
        await _run_tx_case(
            eng3,
            setup=lambda tx: setattr(tx, "_committed", True),
            exc=ValueError("post-commit boom"),
        )
    assert conn3.recorded_batches == []

    # 4. Normal exit on aborted tx where ROLLBACK fails propagates WireTransportError.
    conn4 = _ScriptedConn(_fail_rollback, tx_status=b"E")
    eng4 = _ScriptedEngine(conn4)
    with pytest.raises(_errs.WireTransportError):
        await _run_tx_case(
            eng4,
            setup=lambda tx: setattr(tx, "_aborted", True),
        )
    assert conn4.poisoned is True

    # 5. Normal exit where COMMIT drops transport raises OutcomeUnknownError.
    def _drop_commit(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "COMMIT":
            raise ConnectionResetError("eof mid-commit")
        return [_empty_result(s.sql) for s in stmts]

    conn5 = _ScriptedConn(_drop_commit, tx_status=b"T")
    eng5 = _ScriptedEngine(conn5)
    with pytest.raises(pgd.errors.OutcomeUnknownError, match="mid-COMMIT"):
        await _run_tx_case(eng5, setup=lambda _tx: None)

    # 6. Normal exit where COMMIT hits SQLSTATE 40001 raises SerializationFailureError.
    def _ser_commit(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "COMMIT":
            raise _wt.PgWireError(_wt.PgErrorFields(sqlstate="40001", message="serialize"))
        return [_empty_result(s.sql) for s in stmts]

    conn6 = _ScriptedConn(_ser_commit, tx_status=b"T")
    eng6 = _ScriptedEngine(conn6)
    with pytest.raises(_errs.SerializationFailureError):
        await _run_tx_case(eng6, setup=lambda _tx: None)


async def test_savepoint_unwinding_preserves_original_exception() -> None:
    def _handler(stmts: list[Any]) -> list[Any]:
        if any(s.sql.startswith("ROLLBACK TO SAVEPOINT") for s in stmts):
            raise ConnectionResetError("sp rollback failed")
        return [_empty_result(s.sql) for s in stmts]

    class _BadStream:
        async def aclose(self) -> None:
            raise RuntimeError("drain boom")

    # 1. Drain fails on unwind -> poisons conn, skips ROLLBACK TO SAVEPOINT, preserves error.
    conn1 = _ScriptedConn(_handler)
    tx1 = _tx.Transaction(_ScriptedEngine(conn1), conn1)

    async def _raise_with_bad_stream() -> None:
        async with tx1.savepoint():
            tx1._active_stream = _BadStream()  # ty: ignore[invalid-assignment]
            raise KeyError("inner")

    with pytest.raises(KeyError, match="inner"):
        await _raise_with_bad_stream()
    assert conn1.poisoned is True

    # 2. ROLLBACK TO SAVEPOINT itself fails -> marks tx aborted & poisons conn, preserves error.
    conn2 = _ScriptedConn(_handler)
    tx2 = _tx.Transaction(_ScriptedEngine(conn2), conn2)

    async def _raise_sp_rb_fail() -> None:
        async with tx2.savepoint():
            raise ValueError("inner2")

    with pytest.raises(ValueError, match="inner2"):
        await _raise_sp_rb_fail()
    assert tx2._aborted is True
    assert conn2.poisoned is True

    # 3. Normal exit when tx._aborted is True restores state without RELEASE SAVEPOINT.
    conn3 = _ScriptedConn(_handler)
    tx3 = _tx.Transaction(_ScriptedEngine(conn3), conn3)
    async with tx3.savepoint():
        tx3._aborted = True
    assert not any(
        any(s.startswith("RELEASE SAVEPOINT") for s in batch) for batch in conn3.recorded_batches
    )


async def test_pipeline_cancel_outcome_unknown_and_deferred_stage_temps() -> None:
    # 1. Aborted tx.pipeline() with stage() must not pollute tx._tx_temp_tables.
    conn1 = _ScriptedConn(lambda stmts: [_empty_result(s.sql) for s in stmts])
    eng1 = _ScriptedEngine(conn1)
    tx1 = _tx.Transaction(eng1, conn1)

    async def _abort_stage_pipe() -> None:
        async with tx1.pipeline() as pipe:
            pipe.stage(ExternalOrderTemp, [ExternalOrderTemp(user_id=1)])
            raise RuntimeError("abort before flush")

    with pytest.raises(RuntimeError, match="abort before flush"):
        await _abort_stage_pipe()
    assert tx1._tx_temp_tables == set()
    assert tx1._pending_temp_tables == set()

    # 2. Successful flush registers temp tables (both DROP and DELETE_ROWS).
    async with tx1.pipeline() as pipe:
        pipe.stage(TempTreeNode, [TempTreeNode(node_id=1, parent_id=0)])
        pipe.stage(ExternalOrderTemp, [ExternalOrderTemp(user_id=1)])
    assert "pg_temp.temp_tree_node" in tx1._tx_temp_tables
    assert "pg_temp.external_order_temp" in tx1._pending_temp_tables

    # 3. CancelledError during _flush_in_tx marks tx aborted & poisons conn.
    def _cancel_all(_stmts: list[Any]) -> list[Any]:
        raise asyncio.CancelledError

    conn2 = _ScriptedConn(_cancel_all)
    tx2 = _tx.Transaction(_ScriptedEngine(conn2), conn2)
    with pytest.raises(asyncio.CancelledError):
        async with tx2.pipeline() as pipe:
            pipe.add(pgd.select_expr(pgd.lit(1)))
    assert tx2._aborted is True
    assert conn2.poisoned is True

    # 4. Fused pipeline(commit=True) transport drop raises OutcomeUnknownError.
    def _drop_all(_stmts: list[Any]) -> list[Any]:
        raise ConnectionResetError("lost commit")

    conn3 = _ScriptedConn(_drop_all)
    tx3 = _tx.Transaction(_ScriptedEngine(conn3), conn3)
    with pytest.raises(pgd.errors.OutcomeUnknownError, match="mid-COMMIT"):
        async with tx3.pipeline(commit=True) as pipe:
            pipe.add(pgd.select_expr(pgd.lit(1)))
    assert tx3._aborted is True

    # 5. Probed _flush_in_tx_probed: CancelledError and commit=True transport drop.
    rec = _sc.SqlCoverageRecorder(_sc.SqlCoverageConfig())
    with rec:
        conn4 = _ScriptedConn(_cancel_all)
        tx4 = _tx.Transaction(_ScriptedEngine(conn4), conn4)
        with pytest.raises(asyncio.CancelledError):
            async with tx4.pipeline() as pipe:
                pipe.add(pgd.select_expr(pgd.lit(1)))
        assert tx4._aborted is True
        assert conn4.poisoned is True

        conn5 = _ScriptedConn(_drop_all)
        tx5 = _tx.Transaction(_ScriptedEngine(conn5), conn5)
        with pytest.raises(pgd.errors.OutcomeUnknownError, match="mid-COMMIT"):
            async with tx5.pipeline(commit=True) as pipe:
                pipe.add(pgd.select_expr(pgd.lit(1)))
        assert tx5._aborted is True

        conn6 = _ScriptedConn(_drop_all)
        tx6 = _tx.Transaction(_ScriptedEngine(conn6), conn6)
        with pytest.raises(_errs.WireTransportError):
            async with tx6.pipeline(commit=False) as pipe:
                pipe.add(pgd.select_expr(pgd.lit(1)))


async def test_tx_explain_copy_in_cancel_and_cleanup_failed_explain() -> None:
    def _cancel(_stmts: list[Any]) -> list[Any]:
        raise asyncio.CancelledError

    conn1 = _ScriptedConn(_cancel)
    tx1 = _tx.Transaction(_ScriptedEngine(conn1), conn1)
    with pytest.raises(asyncio.CancelledError):
        await tx1.explain(pgd.select(Region))
    assert tx1._aborted is True
    assert conn1.poisoned is True

    def _begin_then_cancel(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "BEGIN":
            return [_empty_result(s.sql) for s in stmts]
        raise asyncio.CancelledError

    conn2 = _ScriptedConn(_begin_then_cancel)
    tx2 = _tx.Transaction(_ScriptedEngine(conn2), conn2)
    with pytest.raises(asyncio.CancelledError):
        await tx2.copy_in(Region, [Region(code="EU", name="Europe")])
    assert tx2._aborted is True
    assert conn2.poisoned is True

    # _cleanup_failed_explain: poisoned conn returns immediately; savepoint rollback error poisons.
    c_poison = _ScriptedConn(lambda _s: [], poisoned=True)
    await _re._cleanup_failed_explain(c_poison, in_tx=True)
    assert c_poison.recorded_batches == []

    def _boom(_stmts: list[Any]) -> list[Any]:
        raise ConnectionResetError("sp fail")

    c_err = _ScriptedConn(_boom, tx_status=b"E")
    await _re._cleanup_failed_explain(c_err, in_tx=True)
    assert c_err.poisoned is True

    c_ok = _ScriptedConn(lambda stmts: [_empty_result(s.sql) for s in stmts], tx_status=b"T")
    await _re._cleanup_failed_explain(c_ok, in_tx=False)
    assert c_ok.recorded_batches == [["ROLLBACK"]]

    c_idle = _ScriptedConn(lambda stmts: [_empty_result(s.sql) for s in stmts], tx_status=b"I")
    await _re._cleanup_failed_explain(c_idle, in_tx=True)
    assert c_idle.recorded_batches == []


async def test_write_executor_atomic_dml_and_copy_in_commit_guard() -> None:
    upd = (
        pgd.update(Guest)
        .set(first_name="X")
        .where(Guest.first_name == "A")
        .returning(Guest.guest_id)
        .timeout(0.25)
    )
    compiled = pgd.compile(upd)

    # 1. timeout_ms included + custom error raised cleanly on 0 rows after COMMIT.
    class _NotFoundError(Exception):
        pass

    conn1 = _ScriptedConn(lambda stmts: [_empty_result(s.sql) for s in stmts])
    eng1 = _ScriptedEngine(conn1)
    with pytest.raises(_NotFoundError):
        await _we.run_atomic_single_dml(eng1, upd, compiled, allow_none=False, error=_NotFoundError)
    assert any("unnest" in sql for sql in conn1.recorded_batches[0])
    assert conn1.recorded_batches[-1] == ["COMMIT"]

    # 2. Transport error mid-COMMIT raises OutcomeUnknownError (even when error= is supplied!).
    def _drop_commit(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "COMMIT":
            raise ConnectionResetError("lost commit")
        return [_one_row_result(1, s.sql) for s in stmts]

    conn2 = _ScriptedConn(_drop_commit)
    eng2 = _ScriptedEngine(conn2)
    with pytest.raises(pgd.errors.OutcomeUnknownError, match="mid-COMMIT") as dml_ou:
        await _we.run_atomic_single_dml(eng2, upd, compiled, allow_none=False, error=_NotFoundError)
    assert dml_ou.value.__cause__ is not dml_ou.value
    assert isinstance(dml_ou.value.__cause__, ConnectionResetError)

    # 3. PG SQLSTATE 40001 on COMMIT raises SerializationFailureError (not OutcomeUnknownError).
    def _ser_commit(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "COMMIT":
            raise _wt.PgWireError(_wt.PgErrorFields(sqlstate="40001", message="serialize"))
        return [_one_row_result(1, s.sql) for s in stmts]

    conn3 = _ScriptedConn(_ser_commit)
    eng3 = _ScriptedEngine(conn3)
    with pytest.raises(_errs.SerializationFailureError):
        await _we.run_atomic_single_dml(eng3, upd, compiled, allow_none=False)

    # 4. run_copy_in_standalone COMMIT transport drop raises OutcomeUnknownError preserving cause.
    conn4 = _ScriptedConn(_drop_commit)
    eng4 = _ScriptedEngine(conn4, pool_mode=PoolMode.TRANSACTION, search_path_sql='"app"')
    with pytest.raises(pgd.errors.OutcomeUnknownError, match="mid-COMMIT") as copy_ou:
        await _we.run_copy_in_standalone(eng4, Region, [Region(code="EU", name="Europe")])
    assert copy_ou.value.__cause__ is not copy_ou.value
    assert isinstance(copy_ou.value.__cause__, ConnectionResetError)


async def test_ddl_ops_partition_error_translation_and_probe_schema_guard() -> None:
    def _pg_err(_stmts: list[Any]) -> list[Any]:
        raise _wt.PgWireError(_wt.PgErrorFields(sqlstate="42P07", message="duplicate table"))

    conn_err = _ScriptedConn(_pg_err)
    eng_err = _ScriptedEngine(conn_err)
    bounds = pgd.PartitionBounds.default()

    with pytest.raises(pgd.errors.PostgresError, match="duplicate table"):
        await _ddl.execute_attach_partition(
            eng_err, DoorEvent, "door_event_def", bounds=bounds, conn=conn_err
        )
    with pytest.raises(pgd.errors.PostgresError, match="duplicate table"):
        await _ddl.execute_create_partitions(
            eng_err, DoorEvent, [("door_event_def", bounds)], if_not_exists=False, conn=conn_err
        )
    with pytest.raises(pgd.errors.PostgresError, match="duplicate table"):
        await _ddl.execute_create_partitions(
            eng_err, DoorEvent, [("door_event_def", bounds)], if_not_exists=True, conn=conn_err
        )

    # execute_create_partitions under PoolMode.TRANSACTION locks parent & wraps in BEGIN..COMMIT.
    conn_sp = _ScriptedConn(lambda stmts: [_empty_result(s.sql) for s in stmts])
    eng_sp = _ScriptedEngine(conn_sp, pool_mode=PoolMode.TRANSACTION, search_path_sql='"sec"')
    created_sp = await _ddl.execute_create_partitions(
        eng_sp, DoorEvent, [("door_event_def", bounds)], if_not_exists=True, conn=None
    )
    assert len(created_sp) == 1
    assert "CREATE TABLE IF NOT EXISTS security.door_event_def" in created_sp[0]
    assert conn_sp.recorded_batches[0][0] == "BEGIN"
    assert any("LOCK TABLE" in sql for sql in conn_sp.recorded_batches[0])
    assert conn_sp.recorded_batches[-1][-1] == "COMMIT"

    conn_sp_err = _ScriptedConn(_pg_err)
    eng_sp_err = _ScriptedEngine(
        conn_sp_err, pool_mode=PoolMode.TRANSACTION, search_path_sql='"sec"'
    )
    with pytest.raises(pgd.errors.PostgresError, match="duplicate table"):
        await _ddl.execute_create_partitions(
            eng_sp_err, DoorEvent, [("door_event_def", bounds)], if_not_exists=False, conn=None
        )

    # _ConnSilentExecutor: poisoned conn skips savepoint rollback; failing rollback poisons conn.
    def _fail_all(_stmts: list[Any]) -> list[Any]:
        raise RuntimeError("meta fail")

    c_p = _ScriptedConn(_fail_all, tx_status=b"E", poisoned=True)
    ex_p = _ps._ConnSilentExecutor(c_p, 1, in_tx=True, override_sql="SELECT 1")
    assert await ex_p.execute_compiled_silent(object()) == ((), 0)
    assert len(c_p.recorded_batches) == 1

    c_rb_fail = _ScriptedConn(_fail_all, tx_status=b"E")
    ex_rb = _ps._ConnSilentExecutor(c_rb_fail, 1, in_tx=True, override_sql="SELECT 1")
    assert await ex_rb.execute_compiled_silent(object()) == ((), 0)
    assert c_rb_fail.poisoned is True


async def test_unwrap_pipeline_aborted_recovers_root_sqlstate_without_poisoning() -> None:
    import psycopg.errors as psy_errors

    class _Diag:
        sqlstate: str | None = "42P01"
        message_primary: str | None = 'relation "_pgdm.ledger_layout" does not exist'
        message_detail: str | None = None
        message_hint: str | None = None
        schema_name: str | None = "_pgdm"
        table_name: str | None = "ledger_layout"
        column_name: str | None = None
        constraint_name: str | None = None
        datatype_name: str | None = None
        severity: str | None = "ERROR"
        severity_nonlocalized: str | None = "ERROR"
        statement_position: str | None = None
        internal_position: str | None = None
        internal_query: str | None = None
        context: str | None = None
        source_file: str | None = None
        source_line: str | None = None
        source_function: str | None = None

    class _FakeUndefTable(psy_errors.UndefinedTable):
        sqlstate = "42P01"
        diag = _Diag()

    # 1. Direct SQLSTATE error returns unchanged; non-PipelineAborted no-sqlstate returns unchanged.
    root = _FakeUndefTable('relation "_pgdm.ledger_layout" does not exist')
    assert _dc._unwrap_pipeline_aborted(root) is root
    op_err = psy_errors.OperationalError("socket closed")
    assert _dc._unwrap_pipeline_aborted(op_err) is op_err

    # 2. PipelineAborted wrapping a root SQLSTATE error via __context__ or __cause__ recovers it.
    aborted_direct = psy_errors.PipelineAborted("pipeline aborted")
    aborted_direct.__context__ = root
    assert _dc._unwrap_pipeline_aborted(aborted_direct) is root

    aborted_cause = psy_errors.PipelineAborted("pipeline aborted")
    aborted_cause.__cause__ = root
    assert _dc._unwrap_pipeline_aborted(aborted_cause) is root

    mid_err = RuntimeError("intermediate")
    mid_err.__context__ = root
    aborted_nested = psy_errors.PipelineAborted("pipeline aborted")
    aborted_nested.__context__ = mid_err
    assert _dc._unwrap_pipeline_aborted(aborted_nested) is root

    # 3. Orphaned PipelineAborted with no SQLSTATE context returns itself so execute_batch poisons.
    aborted_orphan = psy_errors.PipelineAborted("pipeline aborted")
    assert _dc._unwrap_pipeline_aborted(aborted_orphan) is aborted_orphan

    # 4. End-to-end PgConnection.execute_batch recovers PgWireError(42P01) and keeps conn healthy.
    class _AbortedBurstConn(_dc.PgConnection):
        async def _send_pipeline_burst(
            self,
            stmts: list[Any],
            prepared_params: list[Any],
            cursors: list[Any],
            hits: list[bool],
        ) -> None:
            _ = stmts, prepared_params, cursors, hits
            raise aborted_direct

    pg_conn = _AbortedBurstConn(
        _StubRaw(closed=False, status=0),
        _wt.HandshakeResult(
            server_version="19.0",
            server_version_num=190000,
            backend_pid=1,
            tls_active=False,
            channel_binding=False,
        ),
        prep_mgr=_StubPrepMgr(),
    )
    with pytest.raises(_wt.PgWireError) as exc_info:
        await pg_conn.execute_batch([_wt.WireStmt(sql="SELECT 1 FROM _pgdm.ledger_layout")])
    assert exc_info.value.fields.sqlstate == "42P01"
    assert pg_conn.poisoned is False

    # 5. OperationalError('cannot exit pipeline mode while busy') wrapping root SQLSTATE
    #    recovers the root PgWireError AND marks the stuck pipeline connection poisoned.
    exit_busy = psy_errors.OperationalError("cannot exit pipeline mode while busy")
    exit_busy.__context__ = root
    assert _dc._unwrap_pipeline_aborted(exit_busy) is root
    exit_busy_orphan = psy_errors.OperationalError("cannot exit pipeline mode while busy")
    assert _dc._unwrap_pipeline_aborted(exit_busy_orphan) is exit_busy_orphan

    class _ExitBusyBurstConn(_dc.PgConnection):
        async def _send_pipeline_burst(self, *args: Any, **kwargs: Any) -> None:
            _ = args, kwargs
            raise exit_busy

    busy_conn = _ExitBusyBurstConn(
        _StubRaw(closed=False, status=0), pg_conn.handshake, prep_mgr=_StubPrepMgr()
    )
    with pytest.raises(_wt.PgWireError) as exc_info2:
        await busy_conn.execute_batch([_wt.WireStmt(sql="DROP INDEX CONCURRENTLY idx")])
    assert exc_info2.value.fields.sqlstate == "42P01"
    assert busy_conn.poisoned is True


async def test_tx_aborted_normal_exit_and_probed_warm_tx_fused_commit() -> None:
    # 1. Normal exit from transaction block while tx._aborted is True rolls back and raises 25P02.
    conn_ab = _ScriptedConn(lambda stmts: [_empty_result(s.sql) for s in stmts], tx_status=b"E")
    eng_ab = _ScriptedEngine(conn_ab)
    ctx_ab = _tx._TxContext(
        eng_ab,
        tx_cls=_tx.Transaction,
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        options=_opts.TxOptions(),
    )

    async def _exit_aborted() -> None:
        async with ctx_ab as tx_ab:
            tx_ab._aborted = True

    with pytest.raises(pgd.errors.PostgresError) as exc_25p02:
        await _exit_aborted()
    assert exc_25p02.value.sqlstate == "25P02"
    assert any("ROLLBACK" in b for b in conn_ab.recorded_batches)

    # 2. Warm tx under SQL-cov + fused commit pipeline hits _read_tx warm branch & _read_pipeline.
    q = pgd.select_expr(pgd.lit(1))
    conn_ok = _ScriptedConn(
        lambda stmts: [
            _empty_result(s.sql)
            if any(k in s.sql for k in ("BEGIN", "COMMIT", "pg_proc"))
            else _one_row_result(1, s.sql)
            for s in stmts
        ]
    )
    eng_ok = _ScriptedEngine(conn_ok)
    with _sc.SqlCoverageRecorder():
        tx_ok = _tx.Transaction(
            eng_ok,
            conn_ok,
            search_path=None,
            pool_mode=PoolMode.DIRECT,
            options=_opts.TxOptions(),
        )
        assert await tx_ok.all(q) == [(1,)]
        assert await tx_ok.all(q) == [(1,)]
        async with tx_ok.pipeline(commit=True) as pipe:
            h = pipe.add(q)
        assert h.one() == (1,)
        assert tx_ok._committed is True

        # 3. run_atomic_single_dml under SQL-cov covers _exec_compiled_in_tx probed branch,
        #    and CancelledError during COMMIT covers _commit_with_outcome_guard re-raise branch.
        upd = pgd.update(Region).set(name="X").where(Region.code == "EU").returning(Region.code)
        compiled_upd = pgd.compile(upd)
        conn_upd = _ScriptedConn(
            lambda stmts: [
                _empty_result(s.sql)
                if any(k in s.sql for k in ("BEGIN", "COMMIT", "SAVEPOINT", "RELEASE", "pg_proc"))
                else _one_row_result("EU", s.sql)
                for s in stmts
            ]
        )
        eng_upd = _ScriptedEngine(conn_upd)
        res_upd = await _we.run_atomic_single_dml(eng_upd, upd, compiled_upd, allow_none=False)
        assert res_upd == ("EU",)

        # 4. Standalone ReadPipeline under SQL-cov retries once on stale prepared 0A000.
        rp_mod = importlib.import_module("pgdorm.runtime._exec._read_pipeline")
        pipe_attempts = 0

        def _retry_0a000(stmts: list[Any]) -> list[Any]:
            nonlocal pipe_attempts
            if any(k in s.sql for s in stmts for k in ("ROLLBACK", "pg_proc")):
                return [_empty_result(s.sql) for s in stmts]
            pipe_attempts += 1
            if pipe_attempts == 1:
                raise _wt.PgWireError(_wt.PgErrorFields(sqlstate="0A000", message="plan changed"))
            return [
                _empty_result(s.sql) if s.sql in ("BEGIN", "COMMIT") else _one_row_result(1, s.sql)
                for s in stmts
            ]

        eng_rp = _ScriptedEngine(_ScriptedConn(_retry_0a000))
        async with rp_mod.ReadPipeline(eng_rp, search_path=None, pool_mode=PoolMode.DIRECT) as rp:
            h_rp = rp.add(q)
        assert h_rp.one() == (1,)
        assert pipe_attempts >= 2

    def _cancel_commit(stmts: list[Any]) -> list[Any]:
        if stmts[0].sql == "COMMIT":
            raise asyncio.CancelledError
        return [_one_row_result("EU", s.sql) for s in stmts]

    conn_cc = _ScriptedConn(_cancel_commit)
    with pytest.raises(asyncio.CancelledError) as cc_info:
        await _we._commit_with_outcome_guard(conn_cc, _ScriptedEngine(conn_cc))
    assert cc_info.value.__cause__ is None
