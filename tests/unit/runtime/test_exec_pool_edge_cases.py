"""Zero-mock edge-case tests for runtime _pool/ and _exec/ coverage."""

import importlib
import struct
from collections.abc import Callable

import pytest

import pgdorm as pg
from pgdorm import (
    DualPool,
    ExplainOptions,
    Pool,
    PostgresError,
    SchemaLintError,
)
from pgdorm.enums import CheckStatus, PoolMode
from pgdorm.runtime import ReadPool
from tests.test_support.dorm import Dormitory

_prim = importlib.import_module("pgdorm.runtime._primitives")
_exec_cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_exec_conn = importlib.import_module("pgdorm.runtime._exec._connection")
_exec_ddl = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
_exec_ext = importlib.import_module("pgdorm.runtime._exec._extensions")
_exec_hlp = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
_exec_kf = importlib.import_module("pgdorm.runtime._exec._keyed_fixpoint")
_exec_pipe = importlib.import_module("pgdorm.runtime._exec._pipeline")
_exec_pp = importlib.import_module("pgdorm.runtime._exec._probe_pipeline")
_exec_ps = importlib.import_module("pgdorm.runtime._exec._probe_schema")
_exec_pw = importlib.import_module("pgdorm.runtime._exec._probe_wire")
_exec_rbac = importlib.import_module("pgdorm.runtime._exec._rbac_bootstrap")
_exec_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
_exec_rp = importlib.import_module("pgdorm.runtime._exec._read_pipeline")
_exec_rtx = importlib.import_module("pgdorm.runtime._exec._read_tx")
_exec_sp = importlib.import_module("pgdorm.runtime._exec._savepoint")
_exec_st = importlib.import_module("pgdorm.runtime._exec._stream")
_exec_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_exec_txc = importlib.import_module("pgdorm.runtime._exec._tx_context")
_exec_txs = importlib.import_module("pgdorm.runtime._exec._tx_settings")
_exec_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_pool_doc = importlib.import_module("pgdorm.runtime._pool._doctor")
_pool_ddl = importlib.import_module("pgdorm.runtime._pool._pool_ddl")
_pool_lst = importlib.import_module("pgdorm.runtime._pool._listener")
_pool_sc = importlib.import_module("pgdorm.runtime._pool._scoped")
_pool_scr = importlib.import_module("pgdorm.runtime._pool._scoped_read")
_pool_ws = importlib.import_module("pgdorm.runtime._pool._write_shortcuts")


def _pack_row(*cells: bytes | None) -> bytes:
    buf = bytearray(struct.pack("!H", len(cells)))
    for c in cells:
        if c is None:
            buf.extend(struct.pack("!i", -1))
        else:
            buf.extend(struct.pack("!i", len(c)))
            buf.extend(c)
    return bytes(buf)


def _col(name: str, type_oid: int, format_code: int) -> object:
    return _prim.ColumnDesc(
        name=name,
        table_oid=0,
        attr_num=0,
        type_oid=type_oid,
        type_size=-1,
        type_mod=-1,
        format_code=format_code,
    )


def _res(columns: tuple[object, ...], raw_rows: list[bytes], *, rows_affected: int = 0) -> object:
    return _prim.WireStmtResult(
        columns=columns,
        raw_rows=raw_rows,
        rows_affected=rows_affected,
        command_tag="",
        prepared_hit=False,
        sql="",
        op_tag=None,
    )


def _int4_res(val: int, *, col_name: str = "x", rows_affected: int = 1) -> object:
    return _res(
        (_col(col_name, 23, 1),), [_pack_row(struct.pack("!i", val))], rows_affected=rows_affected
    )


def _text_res(val: str, *, col_name: str = "x", rows_affected: int = 1) -> object:
    return _res(
        (_col(col_name, 25, 0),), [_pack_row(val.encode("utf-8"))], rows_affected=rows_affected
    )


def _empty_res(rows_affected: int = 0) -> object:
    return _res((), [], rows_affected=rows_affected)


def _wire_err(sqlstate: str, msg: str = "boom", constraint: str | None = None) -> Exception:
    fields = _prim.PgErrorFields(
        sqlstate=sqlstate,
        message=msg,
        constraint_name=constraint,
    )
    return _prim.PgWireError(fields)


class _FakeProto:
    def __init__(self, messages: list[tuple[int, bytes]] | None = None) -> None:
        self.tx_status = b"I"
        self.is_closed = False
        self.bytes_sent = 0
        self.bytes_recv = 0
        self.sent: list[bytes] = []
        self._msgs: list[tuple[int, bytes]] = list(messages or [])

    def send(self, data: bytes | bytearray) -> None:
        self.sent.append(bytes(data))
        self.bytes_sent += len(data)

    async def read_message(self) -> tuple[int, bytes]:
        tag, payload = self._msgs.pop(0)
        self.bytes_recv += len(payload) + 5
        return tag, payload


class _FakeConn(_prim.PgConnection):
    def __init__(
        self,
        handler: Callable[[list[object]], list[object]] | None = None,
        *,
        backend_pid: int = 1234,
        tx_status: bytes = b"I",
        is_closed: bool = False,
        proto: _FakeProto | None = None,
    ) -> None:
        self._proto = proto or _FakeProto()
        self._proto.tx_status = tx_status
        self._proto.is_closed = is_closed
        self.handshake = _prim.HandshakeResult(
            server_version="19.0",
            server_version_num=190000,
            backend_pid=backend_pid,
            backend_secret=1,
            tls_active=False,
            channel_binding=None,
            is_read_only=False,
        )
        self._prepared_enabled = True
        self._prepare_threshold = 1
        self._cache_cap = 16
        self._cache = {}
        self._seen_counts = {}
        self._next_stmt_id = 0
        self._in_flight = False
        self._queries_run = 0
        self._last_used_at = 0.0
        self.poisoned = False
        self.initialized_temps: set[str] = set()
        self._handler = handler
        self.batches: list[list[object]] = []
        self.cleared_cache = 0

    def clear_prepared_cache(self) -> None:
        self.cleared_cache += 1
        self._cache.clear()

    async def execute_batch(
        self,
        stmts: list[object],
        *,
        on_flush: Callable[[object], None] | None = None,
        stmt_offset: int = 0,
    ) -> list[object]:
        _ = stmt_offset
        self.batches.append(list(stmts))
        res = self._handler(stmts) if self._handler is not None else [_empty_res() for _ in stmts]
        if on_flush is not None:
            on_flush(
                _prim.BatchFlushSummary(
                    sync_count=1,
                    bytes_sent=10,
                    bytes_recv=10,
                    wall_us=5,
                    statements=(),
                )
            )
        return res


class _FakeEngine(_prim.PoolEngine):
    def __init__(
        self,
        conn_factory: Callable[[], _FakeConn] | None = None,
        *,
        pool_mode: PoolMode = PoolMode.DIRECT,
        search_path_sql: str | None = None,
        prepared_statements: bool = True,
    ) -> None:
        self.pool_id = id(self)
        self._dsn_raw = "postgresql://u@localhost/db"
        self._pool_mode = pool_mode
        self._search_path_sql = search_path_sql
        self._prepared_statements = prepared_statements
        self._conn_factory = conn_factory or _FakeConn
        self.flushes: list[object] = []
        self.released: list[object] = []
        self.cleared_temps: list[set[str]] = []
        self.server_version = "19.0"
        self.server_version_num = 190000
        self.tls_active = False
        self.channel_binding = None

    async def acquire(self) -> _FakeConn:
        return self._conn_factory()

    def release(self, conn: object) -> None:
        self.released.append(conn)

    def record_flush(self, summary: object) -> None:
        self.flushes.append(summary)

    def clear_temp_table_cache(self, keys: set[str]) -> None:
        self.cleared_temps.append(set(keys))


def _make_pool(engine: _FakeEngine, *, search_path: str | None = None) -> Pool:
    return Pool._from_engine(
        engine, search_path=search_path, pool_mode=engine.pool_mode, owns_pool=True
    )


def _make_dual(tx_eng: _FakeEngine, dir_eng: _FakeEngine) -> DualPool:
    tx_p = _make_pool(tx_eng)
    dir_p = _make_pool(dir_eng)
    dual = object.__new__(DualPool)
    dual._tx = tx_p
    dual._direct = dir_p
    return dual


# ---------------------------------------------------------------------------
# _pool/ edge cases
# ---------------------------------------------------------------------------


async def test_pool_write_shortcuts_abstract_and_dual_helpers() -> None:
    mixin = _pool_ws._WriteShortcutsMixin()
    q = pg.select(Dormitory)
    for coro in (mixin.all(q), mixin.one(q), mixin.one_or_none(q), mixin.execute(q)):
        with pytest.raises(NotImplementedError):
            await coro

    with pytest.raises(TypeError, match="no arguments"):
        DualPool()  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="int"):
        DualPool(123)  # ty: ignore[invalid-argument-type]

    eng = _FakeEngine(prepared_statements=False)
    dual = _make_dual(eng, eng)
    assert dual.dsn == eng.dsn
    assert dual._compile(q).sql == dual.compile(q).sql
    ddl = _exec_cw.CompiledDdl.create_schema("s1")
    ddl_meth = "_execute_ddl"
    await getattr(dual, ddl_meth)(ddl)
    assert len(eng.flushes) == 1

    # _doctor._build_snippet for DualPool with prepared_statements=False
    snippet = _pool_doc._build_snippet(dual)
    assert "prepared_statements=False" in snippet

    assert _pool_ddl.normalize_search_path_arg([]) == (None, None)
    assert _pool_ddl.make_after_connect_adapter(None, None) is None
    seen: list[object] = []

    async def _hook(conn: object) -> None:
        seen.append(conn)

    adapter = _pool_ddl.make_after_connect_adapter(_hook, "core")
    assert adapter is not None
    await adapter(_FakeConn(), eng)
    assert len(seen) == 1


async def test_pool_validation_and_listener_aexit_none() -> None:
    eng = _FakeEngine()
    pool = _make_pool(eng)
    q = pg.select(Dormitory)
    with pytest.raises(TypeError, match="JsonMode"):
        await pool.json_one(q, mode="client")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="JsonMode"):
        await pool.json_one_or_none(q, mode="client")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="PoolMode"):
        await ReadPool.connect("postgresql://u@localhost/db", pool_mode="direct")  # ty: ignore[invalid-argument-type]

    ctx = _pool_lst._ListenContext(eng, "chan", ())
    await ctx.__aexit__(None, None, None)


async def test_doctor_warn_and_error_paths() -> None:
    # 1. _probe_pooler_mode WARN when handshake_pid != live_pid under PoolMode.DIRECT
    def _pid_handler(stmts: list[object]) -> list[object]:
        return [_int4_res(9999) for _ in stmts]

    eng_pid = _FakeEngine(
        lambda: _FakeConn(_pid_handler, backend_pid=1234),
        pool_mode=PoolMode.DIRECT,
    )
    chk = await _pool_doc._probe_pooler_mode(_make_pool(eng_pid))
    assert chk.status is CheckStatus.WARN

    # 2. doctor() exception branches (dual direct, temp staging, schema privilege)
    def _tx_handler(stmts: list[object]) -> list[object]:
        sqls = [getattr(s, "sql", "") for s in stmts]
        if any("CREATE TEMP TABLE" in s or "has_schema_privilege" in s for s in sqls):
            raise RuntimeError("write probe unavailable")
        return [_int4_res(1) if s.startswith("SELECT $1") else _empty_res() for s in sqls]

    def _dir_boom(_stmts: list[object]) -> list[object]:
        raise RuntimeError("direct unavailable")

    eng_tx = _FakeEngine(lambda: _FakeConn(_tx_handler, backend_pid=0), pool_mode=PoolMode.DIRECT)
    eng_dir = _FakeEngine(lambda: _FakeConn(_dir_boom, backend_pid=0), pool_mode=PoolMode.DIRECT)
    rep = await _pool_doc.doctor(_make_dual(eng_tx, eng_dir), write_probe=True)
    statuses = {c.name: c.status for c in rep.checks}
    assert statuses["dual_direct_pool"] is CheckStatus.FAIL
    assert statuses["temp_staging_and_returning"] is CheckStatus.FAIL
    assert statuses["schema_create_privilege"] is CheckStatus.WARN


async def test_scoped_pool_and_scoped_read_pool_edge_cases() -> None:
    def _one_row_handler(stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = getattr(s, "sql", "")
            if sql.startswith(("BEGIN", "COMMIT", "ROLLBACK", "SELECT set_config")):
                out.append(_empty_res())
            elif "EXPLAIN" in sql:
                out.append(_text_res('[{"Plan": {"Node Type": "Result"}}]'))
            elif "json_agg" in sql:
                out.append(_text_res('[{"x":42}]'))
            elif "row_to_json" in sql:
                out.append(_text_res('{"x":42}'))
            else:
                out.append(_int4_res(42))
        return out

    eng = _FakeEngine(lambda: _FakeConn(_one_row_handler))
    pool = _make_pool(eng, search_path="core")
    role = pg.Role("app_user")
    scoped = pool.as_role(role, local_settings={"app.tenant": "t1"})
    q = pg.select_expr(pg.lit(42))
    upd_multi = (
        pg.update(Dormitory)
        .set(name="X")
        .where(Dormitory.name == "A")
        .returning(Dormitory.dormitory_id)
    )

    assert await scoped.one_or_none(q) == (42,)
    assert await scoped.one_or_none(upd_multi) == (42,)
    assert await scoped.scalar(upd_multi) == 42
    assert await scoped.scalar_or_none(q) == 42
    assert await scoped.scalar_or_none(upd_multi) == 42
    assert await scoped.scalars(q) == [42]
    assert await scoped.json(q) == b'[{"x":42}]'
    assert await scoped.json_one(q) == b'{"x":42}'
    assert await scoped.json_one(upd_multi) == b'{"x":42}'
    assert await scoped.json_one(upd_multi, mode=pg.enums.JsonMode.CLIENT) == b'{"x":42}'
    assert await scoped.json_one_or_none(upd_multi) == b'{"x":42}'
    with pytest.raises(TypeError, match="JsonMode"):
        await scoped.json_one(q, mode="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="JsonMode"):
        await scoped.json_one_or_none(q, mode="bad")  # ty: ignore[invalid-argument-type]

    rs = scoped.stream(q, batch_size=10)
    await rs.aclose()

    # ScopedReadPool gaps
    rpool = ReadPool._from_engine(
        eng, search_path="core", pool_mode=PoolMode.DIRECT, owns_pool=True
    )
    sr = rpool.as_role(role, local_settings={"app.tenant": "t1"})
    assert sr.search_path == "core"
    assert sr._compile(q).sql == sr.compile(q).sql
    assert await sr.scalar(q) == 42
    assert await sr.scalar_or_none(q) == 42
    assert await sr.json_one(q) == b'{"x":42}'
    plan = await sr.explain(q)
    assert plan is not None

    # ScopedReadPool.explain PgWireError -> translate_wire_error
    def _explain_err(stmts: list[object]) -> list[object]:
        if any("EXPLAIN" in getattr(s, "sql", "") for s in stmts):
            raise _wire_err("42501", "permission denied")
        return [_empty_res() for _ in stmts]

    eng_err = _FakeEngine(lambda: _FakeConn(_explain_err))
    sr_err = ReadPool._from_engine(
        eng_err, search_path="core", pool_mode=PoolMode.DIRECT, owns_pool=True
    ).as_role(role, local_settings={"app.tenant": "t1"})
    with pytest.raises(PostgresError):
        await sr_err.explain(q)


# ---------------------------------------------------------------------------
# _exec/_compile_wire, _connection, _extensions, _exec_helpers, _tx_context, _tx_settings
# ---------------------------------------------------------------------------


async def test_compile_wire_and_connection_and_extensions_edge_cases() -> None:
    q = pg.select(Dormitory)
    compiled = _exec_we.compile_for_write(q, None)

    # compiled_to_wire server-json multi-column result_formats reset
    class _FakeCompiled:
        sql = "SELECT row_to_json(_pgdorm_j) FROM (SELECT 1) _pgdorm_j"
        params = ()
        param_types = ()
        param_oids = ()
        result_formats = (1, 1)
        op_tag = None
        shape_hash = 1
        cacheable = True

    w = _exec_cw.compiled_to_wire(_FakeCompiled())
    assert w.result_formats == ()

    # _is_non_tx_ddl edge cases
    assert _exec_cw._is_non_tx_ddl("") is False
    assert _exec_cw._is_non_tx_ddl("VACUUM foo") is True
    assert _exec_cw._is_non_tx_ddl("CREATE INDEX CONCURRENTLY i ON t (a)") is True
    assert _exec_cw._is_non_tx_ddl("CREATE DATABASE db1") is True

    # execute_standalone_ddl non-tx DDL under TRANSACTION pooler + search_path + reset failure
    calls = 0

    def _ddl_handler(stmts: list[object]) -> list[object]:
        nonlocal calls
        calls += 1
        sqls = [getattr(s, "sql", "") for s in stmts]
        if any("RESET search_path" in s for s in sqls):
            raise RuntimeError("reset fail")
        if any("FAIL_ME" in s for s in sqls):
            raise _wire_err("42000", "syntax")
        return [_empty_res() for _ in stmts]

    eng_tx = _FakeEngine(
        lambda: _FakeConn(_ddl_handler, tx_status=b"T"),
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql="core",
    )
    ddl_non_tx = (
        _exec_cw.CompiledDdl.raw_for_test("VACUUM core.dormitory")
        if hasattr(_exec_cw.CompiledDdl, "raw_for_test")
        else _exec_cw.CompiledDdl.create_database("db_test")
    )
    await _exec_cw.execute_standalone_ddl(eng_tx, ddl_non_tx, allow_tx_search_path=True)
    assert eng_tx.released[-1].poisoned is True

    # Non-tx DDL error branch + standalone DDL error branch
    class _BadDdl:
        sql = "VACUUM FAIL_ME"

    with pytest.raises(PostgresError):
        await _exec_cw.execute_standalone_ddl(eng_tx, _BadDdl(), allow_tx_search_path=True)  # ty: ignore[invalid-argument-type]

    class _BadTxDdl:
        sql = "CREATE TABLE FAIL_ME (id int)"

    with pytest.raises(PostgresError):
        await _exec_cw.execute_standalone_ddl(eng_tx, _BadTxDdl(), allow_tx_search_path=True)  # ty: ignore[invalid-argument-type]

    # _run_with_stale_retry: 0A000 retry then non-PgWireError + rollback failure
    attempts = 0

    def _retry_handler(stmts: list[object]) -> list[object]:
        nonlocal attempts
        sqls = [getattr(s, "sql", "") for s in stmts]
        if sqls == ["ROLLBACK"]:
            raise RuntimeError("rb fail")
        attempts += 1
        if attempts == 1:
            raise _wire_err("0A000", "cached plan")
        raise RuntimeError("other fail")

    eng_r = _FakeEngine(lambda: _FakeConn(_retry_handler, tx_status=b"E"))
    with pytest.raises(RuntimeError, match="other fail"):
        await _exec_cw.execute_standalone_compiled(eng_r, compiled)
    assert attempts == 2

    # execute_create_schema / drop_schema / create_database / drop_database
    eng_ok = _FakeEngine()
    assert "CREATE SCHEMA" in await _exec_cw.execute_create_schema(eng_ok, "s_edge")
    assert "DROP SCHEMA" in await _exec_cw.execute_drop_schema(eng_ok, "s_edge")
    assert "CREATE DATABASE" in await _exec_cw.execute_create_database(eng_ok, "d_edge")
    assert "DROP DATABASE" in await _exec_cw.execute_drop_database(eng_ok, "d_edge")

    # Connection error paths (all, execute, execute_raw)
    def _err_conn(_stmts: list[object]) -> list[object]:
        raise _wire_err("22012", "div zero")

    c = _exec_conn.Connection(_FakeConn(_err_conn), engine=eng_ok, search_path=None)
    with pytest.raises(PostgresError):
        await c.all(q)
    with pytest.raises(PostgresError):
        await c.execute(q)
    with pytest.raises(PostgresError):
        await c.set_config("app.tenant", "t1")

    # _extensions edge cases
    with pytest.raises(TypeError, match="expects Table"):
        _exec_ext.unpack_schema_targets([123], method_name="create_all")
    assert _exec_ext.unpack_schema_targets([Dormitory, Dormitory], method_name="create_all") == (
        Dormitory,
    )
    e1 = pg.Extension("citext", schema="public")
    e2 = pg.Extension("citext", schema="ext")
    with pytest.raises(SchemaLintError, match="Conflicting"):
        _exec_ext.merge_extension_specs([e1], [e2])

    # _exec_helpers: deep unwrap, empty ctx, mixed timeouts, explain opts, close stream
    class _Wrap:
        def __init__(self, inner: object) -> None:
            self.stmt = inner

    w_chain: object = object()
    for _ in range(7):
        w_chain = _Wrap(w_chain)
    ctx = _exec_hlp.extract_query_error_context(w_chain)
    assert ctx.table is None
    assert ctx.tag is None
    assert _exec_hlp._format_lookup_msg("1 row", 0, ctx) == "Expected 1 row, got 0"

    class _Op:
        def __init__(self, t_ms: int | None) -> None:
            self.wire = _prim.WireStmt(sql="SELECT 1")
            self.compiled = type("_C", (), {"timeout_ms": t_ms})()

    wires, idxs, has_t = _exec_hlp.expand_pipeline_ops([_Op(None), _Op(50)])
    assert has_t is True
    assert len(idxs) == 2
    assert len(wires) == 5

    _exec_hlp.validate_tx_explain_options(None)
    _exec_hlp.validate_tx_explain_options(ExplainOptions())
    with pytest.raises(TypeError, match="ExplainOptions"):
        _exec_hlp.validate_tx_explain_options("bad")

    closed: list[bool] = []

    class _FakeStream:
        async def aclose(self) -> None:
            closed.append(True)

    await _exec_hlp.close_active_stream(None)
    await _exec_hlp.close_active_stream(object())
    await _exec_hlp.close_active_stream(_FakeStream())
    assert closed == [True]

    # _tx_context.__aexit__ when self._tx is None + _tx_settings bad options
    tx_ctx = object.__new__(_exec_txc._TxContext)
    tx_ctx._tx = None
    await tx_ctx.__aexit__(None, None, None)
    with pytest.raises(TypeError, match="TxOptions"):
        _exec_txs.prepare_scoped_tx_options((), "bad")  # ty: ignore[invalid-argument-type]

    # _read_tx.explain & run_tx_explain_on_conn (unbegun BEGIN fusion, already-begun, PgWireError)
    exp_res = _text_res('[{"Plan": {"Node Type": "Result"}}]')
    tx_e = _exec_tx.Transaction(
        eng_ok,
        _FakeConn(lambda stmts: [exp_res for _ in stmts]),
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    q_e = pg.select_expr(pg.lit(1))
    assert (await tx_e.explain(q_e)).raw_json
    assert tx_e._begun is True
    assert (await tx_e.explain(q_e)).raw_json
    tx_ee = _exec_tx.Transaction(
        eng_ok,
        _FakeConn(lambda _s: (_ for _ in ()).throw(_wire_err("42000", "exp err"))),
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        await tx_ee.explain(q_e)

    # _probe_wire PG 18 capability gating (pre-wire RuntimeError before BEGIN/probe)
    eng18 = _FakeEngine()
    eng18.server_version = "18.1"
    eng18.server_version_num = 180001
    conn18 = _FakeConn(lambda stmts: [exp_res for _ in stmts])
    q_pg19 = pg.select_expr(pg.lit(1))
    c_pg19 = _FakeCompiled()
    c_pg19.requires_pg19 = True
    with pytest.raises(RuntimeError, match="requires PostgreSQL 19"):
        await _exec_pw._run_probed_impl(
            conn18,
            eng18,
            q_pg19,
            c_pg19,
            _exec_pw._ProbeContext(in_tx=False, local_settings=()),
        )

    # _probe_pipeline._append_unexecuted_ops (commit=True/False + silent filtering)
    flushes_a: list[object] = []
    op_vis = _exec_kf._KeyedOp(
        stmt=None,
        compiled=None,
        wire=_prim.WireStmt(sql="SELECT 1", op_tag="t1", shape_hash=7),
    )
    op_sil = _exec_kf._KeyedOp(
        stmt=None,
        compiled=None,
        wire=_prim.WireStmt(sql="BEGIN", silent=True),
    )
    _exec_pp._append_unexecuted_ops(flushes_a, [op_vis, op_sil], commit=True)
    assert len(flushes_a) == 1
    assert len(flushes_a[0].statements) == 2
    flushes_b: list[object] = []
    _exec_pp._append_unexecuted_ops(flushes_b, [op_sil], commit=False)
    assert flushes_b == []

    # _keyed_fixpoint._exec_probed_fixpoint_round (both _begun=False and _begun=True)
    tx_kf = _exec_tx.Transaction(
        eng_ok,
        _FakeConn(lambda stmts: [_empty_res() for _ in stmts]),
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    assert tx_kf._begun is False
    res_kf1 = await _exec_kf._exec_probed_fixpoint_round(tx_kf, [op_vis])
    assert tx_kf._begun is True
    assert len(res_kf1) == 1
    res_kf2 = await _exec_kf._exec_probed_fixpoint_round(tx_kf, [op_vis])
    assert len(res_kf2) == 1
