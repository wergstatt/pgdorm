"""Zero-mock edge-case tests for runtime _pool/ and _exec/ coverage."""

import importlib
from typing import Any, cast

import pytest

import pgdorm as pg
from pgdorm import DualPool, ExplainOptions
from pgdorm.enums import CheckStatus, JsonMode, PoolMode
from pgdorm.errors import PostgresError, SchemaLintError
from pgdorm.runtime import ReadPool
from tests.test_support.dorm import Dormitory
from tests.test_support.wire_stubs import (
    FakeConn,
    FakeEngine,
    empty_res,
    int4_res,
    make_dual,
    make_pool,
    raising_handler,
    text_res,
    wire_err,
)

_prim = importlib.import_module("pgdorm.runtime._primitives")
_exec_cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_exec_conn = importlib.import_module("pgdorm.runtime._exec._connection")
_exec_ext = importlib.import_module("pgdorm.runtime._exec._extensions")
_exec_hlp = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
_exec_kf = importlib.import_module("pgdorm.runtime._exec._keyed_fixpoint")
_exec_pipe = importlib.import_module("pgdorm.runtime._exec._pipeline")
_exec_pp = importlib.import_module("pgdorm.runtime._exec._probe_pipeline")
_exec_pw = importlib.import_module("pgdorm.runtime._exec._probe_wire")
_exec_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_exec_txs = importlib.import_module("pgdorm.runtime._exec._tx_settings")
_exec_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_pool_doc = importlib.import_module("pgdorm.runtime._pool._doctor")
_pool_ddl = importlib.import_module("pgdorm.runtime._pool._read_pool")
_pool_lst = importlib.import_module("pgdorm.runtime._pool._listener")


async def test_pool_dual_helpers_validation_and_listener_aexit() -> None:
    q = pg.select(Dormitory)
    with pytest.raises(TypeError, match="no arguments"):
        DualPool()
    with pytest.raises(TypeError, match="int"):
        DualPool(123)

    eng = FakeEngine(prepared_statements=False)
    dual = make_dual(eng, eng)
    assert dual.dsn == eng.dsn
    assert dual._compile(q).sql == dual.compile(q).sql
    ddl_meth = "_execute_ddl"
    await getattr(dual, ddl_meth)(_exec_cw.CompiledDdl.create_schema("s1"))
    assert len(eng.flushes) == 1
    assert "prepared_statements=False" in _pool_doc._build_snippet(dual)

    assert _pool_ddl.normalize_search_path_arg([]) == (None, None)
    assert _pool_ddl.make_after_connect_adapter(None, None) is None
    seen: list[object] = []

    async def _hook(conn: object) -> None:
        seen.append(conn)

    adapter = _pool_ddl.make_after_connect_adapter(_hook, "core")
    assert adapter is not None
    await adapter(FakeConn(), eng)
    assert len(seen) == 1

    pool = make_pool(eng)
    for bad_call in (
        lambda: pool.json_one(q, mode="client"),  # ty: ignore[invalid-argument-type]
        lambda: pool.json_one_or_none(q, mode="client"),  # ty: ignore[invalid-argument-type]
    ):
        with pytest.raises(TypeError, match="JsonMode"):
            await bad_call()
    with pytest.raises(TypeError, match="PoolMode"):
        await ReadPool.connect("postgresql://u@localhost/db", pool_mode="direct")  # ty: ignore[invalid-argument-type]

    ctx = _pool_lst._ListenContext(eng, pg.Channel("chan"), ())
    await ctx.__aexit__(None, None, None)


async def test_doctor_warn_and_error_paths() -> None:
    eng_pid = FakeEngine(
        lambda: FakeConn(lambda stmts: [int4_res(9999) for _ in stmts], backend_pid=1234),
        pool_mode=PoolMode.DIRECT,
    )
    assert (await _pool_doc._probe_pooler_mode(make_pool(eng_pid))).status is CheckStatus.WARN

    def _tx_handler(stmts: list[object]) -> list[object]:
        sqls = [getattr(s, "sql", "") for s in stmts]
        if any("CREATE TEMP TABLE" in s or "has_schema_privilege" in s for s in sqls):
            raise RuntimeError("write probe unavailable")
        return [int4_res(1) if s.startswith("SELECT $1") else empty_res() for s in sqls]

    eng_tx = FakeEngine(lambda: FakeConn(_tx_handler, backend_pid=0), pool_mode=PoolMode.DIRECT)
    eng_dir = FakeEngine(
        lambda: FakeConn(raising_handler(RuntimeError("direct unavailable")), backend_pid=0),
        pool_mode=PoolMode.DIRECT,
    )
    statuses = {
        c.name: c.status
        for c in (await _pool_doc.doctor(make_dual(eng_tx, eng_dir), write_probe=True)).checks
    }
    assert statuses["dual_direct_pool"] is CheckStatus.FAIL
    assert statuses["temp_staging_and_returning"] is CheckStatus.FAIL
    assert statuses["schema_create_privilege"] is CheckStatus.WARN


async def test_scoped_pool_and_scoped_read_pool_edge_cases() -> None:
    def _one_row(stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = getattr(s, "sql", "")
            if sql.startswith(("BEGIN", "COMMIT", "ROLLBACK", "SELECT set_config")):
                out.append(empty_res())
            elif "EXPLAIN" in sql:
                out.append(text_res('[{"Plan": {"Node Type": "Result"}}]'))
            elif "json_agg" in sql:
                out.append(text_res('[{"x":42}]'))
            elif "row_to_json" in sql:
                out.append(text_res('{"x":42}'))
            else:
                out.append(int4_res(42))
        return out

    eng = FakeEngine(lambda: FakeConn(_one_row))
    role = pg.Role("app_user")
    scoped = make_pool(eng, search_path="core").as_role(role, local_settings={"app.tenant": "t1"})
    q = pg.select_expr(pg.lit(42))
    upd = (
        pg.update(Dormitory)
        .set(name="X")
        .where(Dormitory.name == "A")
        .returning(Dormitory.dormitory_id)
    )
    assert await scoped.one_or_none(q) == (42,)
    assert await scoped.one_or_none(upd) == (42,)
    assert await scoped.scalar(upd) == 42
    assert await scoped.scalar_or_none(q) == 42
    assert await scoped.scalar_or_none(upd) == 42
    assert await scoped.scalars(q) == [42]
    assert await scoped.json(q) == b'[{"x":42}]'
    assert await scoped.json_one(q) == b'{"x":42}'
    assert await scoped.json_one(upd) == b'{"x":42}'
    assert await scoped.json_one(upd, mode=JsonMode.CLIENT) == b'{"x":42}'
    assert await scoped.json_one_or_none(upd) == b'{"x":42}'
    for bad in (
        lambda: scoped.json_one(q, mode="bad"),  # ty: ignore[invalid-argument-type]
        lambda: scoped.json_one_or_none(q, mode="bad"),  # ty: ignore[invalid-argument-type]
    ):
        with pytest.raises(TypeError, match="JsonMode"):
            await bad()
    await scoped.stream(q, batch_size=10).aclose()

    sr = ReadPool._from_engine(
        eng, search_path="core", pool_mode=PoolMode.DIRECT, owns_pool=True
    ).as_role(role, local_settings={"app.tenant": "t1"})
    assert sr.search_path == "core"
    assert sr._compile(q).sql == sr.compile(q).sql
    assert await sr.scalar(q) == 42
    assert await sr.scalar_or_none(q) == 42
    assert await sr.json_one(q) == b'{"x":42}'
    assert await sr.explain(q) is not None

    def _explain_err(stmts: list[object]) -> list[object]:
        if any("EXPLAIN" in getattr(s, "sql", "") for s in stmts):
            raise wire_err("42501", "permission denied")
        return [empty_res() for _ in stmts]

    sr_err = ReadPool._from_engine(
        FakeEngine(lambda: FakeConn(_explain_err)),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
        owns_pool=True,
    ).as_role(role, local_settings={"app.tenant": "t1"})
    with pytest.raises(PostgresError):
        await sr_err.explain(q)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("", False),
        ("VACUUM foo", True),
        ("CREATE INDEX CONCURRENTLY i ON t (a)", True),
        ("CREATE DATABASE db1", True),
    ],
)
def test_is_non_tx_ddl(sql: str, expected: bool) -> None:
    assert _exec_cw._is_non_tx_ddl(sql) is expected


async def test_compile_wire_and_connection_and_extensions_edge_cases() -> None:
    q = pg.select(Dormitory)
    compiled = _exec_we.compile_for_write(q, None)

    class _FakeCompiled:
        sql = "SELECT row_to_json(_pgdorm_j) FROM (SELECT 1) _pgdorm_j"
        params = ()
        param_types = ()
        param_oids = ()
        custom_types = ()
        str_result_cols = ()
        result_formats = (1, 1)
        op_tag = None
        shape_hash = 1
        cacheable = True
        requires_pg19 = False
        is_server_json = True

    assert _exec_cw.compiled_to_wire(cast(Any, _FakeCompiled())).result_formats == ()

    def _ddl_handler(stmts: list[object]) -> list[object]:
        sqls = [getattr(s, "sql", "") for s in stmts]
        if any("RESET search_path" in s for s in sqls):
            raise RuntimeError("reset fail")
        if any("FAIL_ME" in s for s in sqls):
            raise wire_err("42000", "syntax")
        return [empty_res() for _ in stmts]

    eng_tx = FakeEngine(
        lambda: FakeConn(_ddl_handler, tx_status=b"T"),
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql="core",
    )
    await _exec_cw.execute_standalone_ddl(
        eng_tx, _exec_cw.CompiledDdl.create_database("db_test"), allow_tx_search_path=True
    )
    assert eng_tx.released[-1].poisoned is True
    for bad_sql in ("VACUUM FAIL_ME", "CREATE TABLE FAIL_ME (id int)"):
        with pytest.raises(PostgresError):
            await _exec_cw.execute_standalone_ddl(
                eng_tx, _exec_cw.CompiledDdl(sql=bad_sql), allow_tx_search_path=True
            )

    attempts = 0

    def _retry_handler(stmts: list[object]) -> list[object]:
        nonlocal attempts
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            raise RuntimeError("rb fail")
        attempts += 1
        raise wire_err("0A000", "cached plan") if attempts == 1 else RuntimeError("other fail")

    eng_r = FakeEngine(lambda: FakeConn(_retry_handler, tx_status=b"E"))
    with pytest.raises(RuntimeError, match="other fail"):
        await _exec_cw.execute_standalone_compiled(eng_r, compiled)
    assert attempts == 2

    eng_ok = FakeEngine()
    assert "CREATE SCHEMA" in await _exec_cw.execute_create_schema(eng_ok, "s_edge")
    assert "DROP SCHEMA" in await _exec_cw.execute_drop_schema(eng_ok, "s_edge")
    assert "CREATE DATABASE" in await _exec_cw.execute_create_database(eng_ok, "d_edge")
    assert "DROP DATABASE" in await _exec_cw.execute_drop_database(eng_ok, "d_edge")

    c = _exec_conn.Connection(
        FakeConn(raising_handler(wire_err("22012", "div zero"))), engine=eng_ok, search_path=None
    )
    for coro in (c.all(q), c.execute(q), c.set_config("app.tenant", "t1")):
        with pytest.raises(PostgresError):
            await coro

    with pytest.raises(TypeError, match="expects Table"):
        _exec_ext.unpack_schema_targets([123], method_name="create_all")
    assert _exec_ext.unpack_schema_targets([Dormitory, Dormitory], method_name="create_all") == (
        Dormitory,
    )
    with pytest.raises(SchemaLintError, match="Conflicting"):
        _exec_ext.merge_extension_specs(
            [pg.Extension("citext", schema="public")], [pg.Extension("citext", schema="ext")]
        )

    ctx = _exec_hlp.extract_query_error_context(pg.select_expr(pg.lit(1)))
    assert (ctx.table, ctx.tag) == (None, None)
    _err_mod = importlib.import_module("pgdorm.runtime._primitives")
    assert _err_mod.format_cardinality_msg("1 row", 0, ctx) == "Expected 1 row, got 0"

    class _Op:
        def __init__(self, t_ms: int | None) -> None:
            self.wire = _prim.WireStmt(sql="SELECT 1")
            self.compiled = type("_C", (), {"timeout_ms": t_ms})()

    wires, idxs, has_t = _exec_hlp.expand_pipeline_ops(cast(Any, [_Op(None), _Op(50)]))
    assert (has_t, len(idxs), len(wires)) == (True, 2, 5)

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

    with pytest.raises(TypeError, match="TxOptions"):
        _exec_txs.prepare_scoped_tx_options((), "bad")  # ty: ignore[invalid-argument-type]

    exp_res = text_res('[{"Plan": {"Node Type": "Result"}}]')
    q_e = pg.select_expr(pg.lit(1))
    conn_e = FakeConn()

    def _exp_handler(stmts: list[Any]) -> list[Any]:
        if any(s.sql.startswith("BEGIN") for s in stmts):
            conn_e._fake_tx_status = b"T"
        return [exp_res for _ in stmts]

    conn_e._handler = _exp_handler
    tx_e = _exec_tx.Transaction(
        eng_ok,
        conn_e,
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    assert (await tx_e.explain(q_e)).raw_json
    assert tx_e._begun is True
    assert (await tx_e.explain(q_e)).raw_json
    tx_ee = _exec_tx.Transaction(
        eng_ok,
        FakeConn(raising_handler(wire_err("42000", "exp err"))),
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        await tx_ee.explain(q_e)

    eng18 = FakeEngine()
    eng18.server_version, eng18.server_version_num = "18.1", 180001
    c_pg19 = _FakeCompiled()
    c_pg19.requires_pg19 = True
    with pytest.raises(RuntimeError, match="requires PostgreSQL 19"):
        await _exec_pw._run_probed_impl(
            FakeConn(lambda stmts: [exp_res for _ in stmts]),
            eng18,
            q_e,
            cast(Any, c_pg19),
            _exec_pw._ProbeContext(in_tx=False, local_settings=()),
        )

    op_vis = _exec_kf._KeyedOp(
        stmt=None, compiled=None, wire=_prim.WireStmt(sql="SELECT 1", op_tag="t1", shape_hash=7)
    )
    op_sil = _exec_kf._KeyedOp(
        stmt=None, compiled=None, wire=_prim.WireStmt(sql="BEGIN", silent=True)
    )
    flushes_a: list[Any] = []
    _exec_pp._append_unexecuted_ops(flushes_a, [op_vis, op_sil], commit=True)
    assert len(flushes_a) == 1
    assert len(flushes_a[0].statements) == 2
    flushes_b: list[Any] = []
    _exec_pp._append_unexecuted_ops(flushes_b, [op_sil], commit=False)
    assert flushes_b == []

    conn_kf = FakeConn()

    def _kf_handler(stmts: list[Any]) -> list[Any]:
        if any(s.sql.startswith("BEGIN") for s in stmts):
            conn_kf._fake_tx_status = b"T"
        return [empty_res() for _ in stmts]

    conn_kf._handler = _kf_handler
    tx_kf = _exec_tx.Transaction(
        eng_ok,
        conn_kf,
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    assert len(await _exec_kf._exec_fixpoint_round(tx_kf, [op_vis])) == 1
    assert tx_kf._begun is True
    assert len(await _exec_kf._exec_fixpoint_round(tx_kf, [op_vis])) == 1

    tx_kf_err = _exec_tx.Transaction(
        eng_ok,
        FakeConn(raising_handler(wire_err("42000", "bad fixpoint"))),
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(pg.errors.PostgresError):
        await _exec_kf._exec_fixpoint_round(tx_kf_err, [op_vis])

    _sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")
    with _sql_cov_mod.SqlCoverageRecorder():
        c_no_eng = _exec_conn.Connection(
            FakeConn(lambda stmts: [int4_res(1) for _ in stmts]), engine=None, search_path=None
        )
        assert await c_no_eng.execute(pg.select_expr(pg.lit(1))) == 1


async def test_exec_and_pool_mutation_guards() -> None:
    from schema.core import StageRegionDepthSession
    from tests.test_support.dorm import Region

    q_one = pg.select_expr(pg.lit(1))
    c_one = _exec_we.compile_for_write(q_one, None)

    for mode, expect_set_cfg in ((PoolMode.TRANSACTION, True), (PoolMode.DIRECT, False)):
        seen: list[str] = []
        eng = FakeEngine(
            lambda s_log=seen: FakeConn(
                lambda stmts: (
                    s_log.extend(getattr(s, "sql", "") for s in stmts)
                    or [empty_res() for _ in stmts]
                )
            ),
            pool_mode=mode,
            search_path_sql="core",
        )
        await _exec_cw.execute_standalone_compiled(eng, c_one, read_only=True)
        assert any("set_config" in s for s in seen) is expect_set_cfg

    conn_direct = FakeConn(lambda stmts: [int4_res(7) for _ in stmts])
    assert await _exec_conn.Connection(conn_direct, engine=FakeEngine(), search_path=None).all(
        q_one
    ) == [(7,)]
    assert len(conn_direct.batches) == 1

    kf_sqls: list[list[str]] = []
    kf_conn = FakeConn(
        lambda stmts: (
            kf_sqls.append([getattr(s, "sql", "") for s in stmts])
            or [
                int4_res(0) if "count(" in getattr(s, "sql", "").lower() else empty_res()
                for s in stmts
            ]
        )
    )
    tx_k = _exec_tx.Transaction(
        FakeEngine(),
        kf_conn,
        options=_prim.TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    for _ in range(2):
        await _exec_kf.run_iterate_keyed(
            tx_k,
            StageRegionDepthSession,
            seed=None,
            step=lambda t: pg.delete(t).where(t.region_id == 0),
            max_rounds=1,
        )
    assert any("CREATE TEMP TABLE" in s for s in kf_sqls[0])
    assert not any("CREATE TEMP TABLE" in s for s in kf_sqls[1])

    with pytest.raises(RuntimeError, match="requires a transaction pipeline"):
        _exec_pipe.Pipeline(
            FakeEngine(), search_path=None, pool_mode=PoolMode.DIRECT, tx=None
        ).lock(Region)
    tx_pipe = _exec_pipe.Pipeline(
        FakeEngine(), search_path=None, pool_mode=PoolMode.DIRECT, tx=tx_k
    )
    tx_pipe.lock(Region, nowait=True)
    assert any("LOCK TABLE" in item.compiled.sql for item in tx_pipe._entries)


def test_compiled_to_wire_search_path_tag_isolation_and_escaping() -> None:
    q = pg.compile(pg.select_expr(pg.lit(1)))
    eng_tx_sp = FakeEngine(
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql='"public", "ext_tools"',
    )
    eng_tx_none = FakeEngine(pool_mode=PoolMode.TRANSACTION, search_path_sql=None)
    eng_direct_sp = FakeEngine(
        pool_mode=PoolMode.DIRECT,
        search_path_sql='"public", "ext_tools"',
    )
    eng_tx_tricky = FakeEngine(
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql='"a/*b", "c*/d%e"',
    )

    w_tx = _exec_cw.compiled_to_wire(q, engine=eng_tx_sp)
    assert w_tx.sql == f'{q.sql}\n/* search_path:"public", "ext_tools" */'
    assert _exec_cw.compiled_to_wire(q, engine=eng_tx_sp, silent=True).sql == q.sql
    assert _exec_cw.compiled_to_wire(q, engine=eng_tx_none).sql == q.sql
    assert _exec_cw.compiled_to_wire(q, engine=eng_direct_sp).sql == q.sql
    assert _exec_cw.compiled_to_wire(q).sql == q.sql

    w_tricky = _exec_cw.compiled_to_wire(q, engine=eng_tx_tricky)
    comment_body = w_tricky.sql.split("/* search_path:", 1)[1].removesuffix(" */")
    assert "/*" not in comment_body
    assert "*/" not in comment_body
    assert w_tricky.sql.endswith('/* search_path:"a%2F*b", "c*%2Fd%25e" */')
