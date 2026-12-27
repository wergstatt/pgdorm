"""Zero-mock edge-case tests for runtime _exec/ execution, streaming, and probing."""

import asyncio
import importlib
from collections.abc import AsyncGenerator
from datetime import date
from typing import Any, cast

import pytest

import pgdorm as pg
from pgdorm import (
    ExplainOptions,
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    PostgresError,
    TxOptions,
)
from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoolCombineNode, PartitionBounds, TableInfo
from tests.test_support.dorm import (
    Dormitory,
    FrontDeskNote,
    RoomAssignment,
)
from tests.unit.runtime.test_exec_pool_edge_cases import (
    _col,
    _empty_res,
    _FakeConn,
    _FakeEngine,
    _int4_res,
    _res,
    _text_res,
    _wire_err,
)

_prim = importlib.import_module("pgdorm.runtime._primitives")
_exec_cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_exec_ddl = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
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
_exec_st: Any = importlib.import_module("pgdorm.runtime._exec._stream")
_exec_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_exec_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_sql_cov = importlib.import_module("pgdorm.runtime._sql_cov")


def _bool_res(val: bool) -> object:
    return _res((_col("ok", 16, 1),), [(val,)], rows_affected=1)


# ---------------------------------------------------------------------------
# _ddl_ops & _rbac_bootstrap edge cases
# ---------------------------------------------------------------------------


async def test_ddl_ops_and_rbac_edge_cases() -> None:
    # _exec_tx_batch empty, catalog race retry, non-PgWireError rollback
    eng_empty = _FakeEngine()
    await _exec_ddl._exec_tx_batch(eng_empty, [])
    assert not eng_empty.flushes

    tries = 0

    def _race_handler(stmts: list[object]) -> list[object]:
        nonlocal tries
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [_empty_res()]
        tries += 1
        if tries == 1:
            raise _wire_err("42P07", "already exists")
        if tries == 2:
            raise _wire_err("23505", "dup", constraint="pg_type_typname_nsp_index")
        raise RuntimeError("hard crash")

    eng_race = _FakeEngine(lambda: _FakeConn(_race_handler, tx_status=b"E"))
    with pytest.raises(RuntimeError, match="hard crash"):
        await _exec_ddl._exec_tx_batch(eng_race, [_prim.WireStmt(sql="CREATE TABLE x ()")])
    assert tries == 3

    # execute_simulate_scale with schema=None + error rollback
    class _NoSchemaTbl:
        __pg_table__ = "bare_tbl"
        __pg_schema__ = None
        __pg_meta__ = TableInfo(table="bare_tbl", schema=None)

    def _scale_err(stmts: list[object]) -> list[object]:
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [_empty_res()]
        raise _wire_err("42P01", "missing")

    eng_sc = _FakeEngine(lambda: _FakeConn(_scale_err, tx_status=b"E"))
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_simulate_scale(eng_sc, _NoSchemaTbl, relpages=5, reltuples=10.0)  # ty: ignore[invalid-argument-type]

    # execute_attach_partition with conn vs standalone + create_partitions branches
    conn_ok = _FakeConn()
    eng_ok = _FakeEngine(lambda: conn_ok)
    bounds = PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1))
    sql_a = await _exec_ddl.execute_attach_partition(
        eng_ok, Dormitory, "dorm_p1", bounds=bounds, conn=conn_ok
    )
    assert "ATTACH PARTITION" in sql_a
    sql_b = await _exec_ddl.execute_attach_partition(eng_ok, Dormitory, "dorm_p1", bounds=bounds)
    assert "ATTACH PARTITION" in sql_b

    assert await _exec_ddl.execute_create_partitions(eng_ok, Dormitory, []) == []
    res_p1 = await _exec_ddl.execute_create_partitions(
        eng_ok, Dormitory, [("dorm_p1", bounds)], if_not_exists=False, conn=conn_ok
    )
    res_p2 = await _exec_ddl.execute_create_partitions(
        eng_ok, Dormitory, [("dorm_p1", bounds)], if_not_exists=False
    )
    assert len(res_p1) == 1
    assert len(res_p2) == 1

    # execute_create_partitions if_not_exists=True with conn + PgWireError standalone
    def _part_ver_handler(stmts: list[object]) -> list[object]:
        cols = (
            _col("relname", 25, 0),
            _col("pnsp", 25, 0),
            _col("pname", 25, 0),
            _col("bound", 25, 0),
            _col("nsp", 25, 0),
        )
        ver = _res(
            cols,
            [
                (
                    "dorm_p1",
                    "core",
                    "dormitory",
                    "FOR VALUES FROM ('2026-01-01') TO ('2026-02-01')",
                    "core",
                )
            ],
            rows_affected=1,
        )
        return [*(_empty_res() for _ in stmts[:-1]), ver]

    conn_ver = _FakeConn(_part_ver_handler)
    res_p3 = await _exec_ddl.execute_create_partitions(
        eng_ok, Dormitory, [("dorm_p1", bounds)], if_not_exists=True, conn=conn_ver
    )
    assert len(res_p3) == 1

    def _part_err(_stmts: list[object]) -> list[object]:
        raise _wire_err("42P07", "err")

    eng_perr = _FakeEngine(lambda: _FakeConn(_part_err))
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_create_partitions(
            eng_perr, Dormitory, [("dorm_p1", bounds)], if_not_exists=True
        )

    # _rbac_bootstrap: unknown grant kind, non-eligible table grant, policy filter
    class _FakeGrant:
        def __init__(self, kind: str, table_name: str | None = None) -> None:
            self.kind = kind
            self.schema_name = "core"
            self.table_name = table_name
            self.privileges = ("SELECT",)

    class _FakeRole:
        name = "app_reader"
        grants = (_FakeGrant("table", "not_in_eligible"), _FakeGrant("other_kind"))

    out_ddls: list[Any] = []
    _exec_rbac._plan_role_grants(cast(Any, _FakeRole()), [Dormitory], out_ddls, set())
    assert out_ddls == []

    # prepare_rbac_bootstrap_ddls with a fake policy (not in existing -> appended)
    class _FakePol:
        name = "p_tenant"
        cmd = "ALL"
        roles = ("app_reader",)
        using_sql = "true"
        with_check_sql = None
        permissive = True

    class _PolTbl:
        __pg_schema__ = "core"
        __pg_table__ = "pol_t"
        __pg_temp_mode__ = None
        __pg_read_only__ = False
        __pg_resolved_policies__ = (_FakePol(),)
        __pg_meta__ = TableInfo(
            schema="core",
            table="pol_t",
            resolved_policies=(_FakePol(),),  # ty: ignore[invalid-argument-type]
        )

    def _rbac_handler(stmts: list[object]) -> list[object]:
        sql = getattr(stmts[0], "sql", "").lower()
        if "current_user" in sql:
            return [_text_res("postgres")]
        return [_empty_res()]

    eng_rb = _FakeEngine(lambda: _FakeConn(_rbac_handler))
    ddls_rb = await _exec_rbac.prepare_rbac_bootstrap_ddls(eng_rb, [_PolTbl], [])  # ty: ignore[invalid-argument-type]
    assert any("CREATE POLICY" in d.sql for d in ddls_rb)


# ---------------------------------------------------------------------------
# _read_executor & _write_executor edge cases
# ---------------------------------------------------------------------------


async def test_read_and_write_executor_edge_cases() -> None:
    q = pg.select(Dormitory)
    compiled = _exec_we.compile_for_write(q, None)

    # check_one / check_one_or_none op_tag fallback when stmt has no tag
    with pytest.raises(NoResultError) as ei:
        _exec_re.check_one([], op_tag="tag1", shape_hash=7, stmt=q)
    assert ei.value.tag == "tag1"
    with pytest.raises(MultipleResultsError) as ei2:
        _exec_re.check_one_or_none([1, 2], op_tag="tag2", shape_hash=7, stmt=q)
    assert ei2.value.tag == "tag2"

    # _read_first_json_cell: NULL cell & JSONB bytes/dict/tuple handling
    null_res = _res((_col("j", 3802, 1),), [None], rows_affected=1)
    assert _exec_re._read_first_json_cell(null_res) is None
    jb_res = _res((_col("j", 3802, 1),), [b'{"a":1}'], rows_affected=1)
    assert _exec_re._read_first_json_cell(jb_res) == b'{"a":1}'
    assert _exec_re._read_first_json_cell(_res((_col("j", 114, 0),), [({"a": 1},)])) == b'{"a":1}'
    assert _exec_re._read_first_json_cell(_res((_col("j", 114, 0),), [("[]",)])) == b"[]"
    with pytest.raises(NoResultError):
        _exec_re._extract_server_json(null_res, single=True, allow_none=False, compiled=compiled)

    # build_explain_sql all flags
    sql_exp = _exec_re.build_explain_sql(
        "SELECT 1",
        ExplainOptions(analyze=True, timing=False, buffers=True, settings=True, wal=True),
    )
    for tok in ("ANALYZE", "TIMING OFF", "BUFFERS", "SETTINGS", "WAL"):
        assert tok in sql_exp
    assert "GENERIC_PLAN" in _exec_re.build_explain_sql(
        "SELECT 1", ExplainOptions(generic_plan=True)
    )

    # run_explain_on_conn: empty rows + JSONB dict row + failed explain cleanup in_tx/standalone
    eng_exp = _FakeEngine()
    with pytest.raises(ValueError, match="Invalid EXPLAIN JSON"):
        await _exec_re.run_explain_on_conn(
            _FakeConn(lambda stmts: [_empty_res() for _ in stmts]), eng_exp, compiled
        )
    col_jb = _col("QUERY PLAN", 3802, 1)
    jb_plan_res = _res((col_jb,), [b'[{"Plan": {"Node Type": "Result"}}]'], rows_affected=1)
    plan_jb = await _exec_re.run_explain_on_conn(
        _FakeConn(lambda stmts: [jb_plan_res for _ in stmts]), eng_exp, compiled
    )
    assert "Result" in plan_jb.raw_json

    c_fail_tx = _FakeConn(
        lambda stmts: (
            [_empty_res() for _ in stmts]
            if len(stmts) == 2 and "ROLLBACK TO SAVEPOINT" in getattr(stmts[0], "sql", "")
            else (_ for _ in ()).throw(_wire_err("42000", "bad"))
        ),
        tx_status=b"E",
    )
    with pytest.raises(_prim.PgWireError):
        await _exec_re.run_explain_on_conn(c_fail_tx, eng_exp, compiled, in_tx=True)
    # _cleanup_failed_explain when tx_status == b"I" (neither branch runs)
    await _exec_re._cleanup_failed_explain(_FakeConn(tx_status=b"I"), in_tx=True)
    await _exec_re._cleanup_failed_explain(_FakeConn(tx_status=b"T"), in_tx=False)

    # _write_executor: nested AND, unique cols, _is_multi_row_capable_dml
    class _Leaf:
        op = "="

    nested_and = BoolCombineNode(
        op="AND",
        items=(_Leaf(), BoolCombineNode(op="AND", items=(_Leaf(),))),  # ty: ignore[invalid-argument-type]
    )
    assert len(_exec_we._collect_and_terms([nested_and])) == 2
    assert "code" in _exec_we._single_unique_col_names(Dormitory)
    assert _exec_we._is_single_pk_predicate(object(), None) is False
    upd_pk = pg.update(Dormitory).set(name="A").where(Dormitory.dormitory_id == 1)
    assert _exec_we._is_multi_row_capable_dml(upd_pk) is False
    upd_nonpk = pg.update(Dormitory).set(name="A").where(Dormitory.name == "B")
    assert _exec_we._is_multi_row_capable_dml(upd_nonpk) is True
    ins_sel = pg.insert(Dormitory).from_select(
        pg.select(Dormitory).columns(Dormitory.code), columns=(Dormitory.code,)
    )
    assert _exec_we._is_multi_row_capable_dml(ins_sel) is True
    assert _exec_we._is_multi_row_capable_dml(upd_pk.returning(Dormitory.dormitory_id)) is False

    # run_atomic_single_dml: >1 rows, 0 rows, JsonMode + scalar, PgWireError rollback
    two_rows = _res((_col("x", 23, 1),), [(1,), (2,)], rows_affected=2)
    eng_2 = _FakeEngine(lambda: _FakeConn(lambda stmts: [two_rows for _ in stmts]))
    with pytest.raises(MultipleResultsError):
        await _exec_we.run_atomic_single_dml(eng_2, q, compiled, allow_none=False)

    eng_0 = _FakeEngine(lambda: _FakeConn(lambda stmts: [_empty_res() for _ in stmts]))
    assert await _exec_we.run_atomic_single_dml(eng_0, q, compiled, allow_none=True) is None
    with pytest.raises(KeyError):
        await _exec_we.run_atomic_single_dml(eng_0, q, compiled, allow_none=False, error=KeyError)

    q_scalar = pg.select_expr(pg.lit(7))
    c_scalar = _exec_we.compile_for_write(q_scalar, None)
    eng_1 = _FakeEngine(lambda: _FakeConn(lambda stmts: [_int4_res(7) for _ in stmts]))
    assert (
        await _exec_we.run_atomic_single_dml(
            eng_1, q_scalar, c_scalar, allow_none=False, result_kind=JsonMode.CLIENT
        )
        == b'{"x":7}'
    )
    assert (
        await _exec_we.run_atomic_single_dml(
            eng_1, q_scalar, c_scalar, allow_none=False, result_kind="scalar"
        )
        == 7
    )

    def _dml_wire_err(stmts: list[object]) -> list[object]:
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [_empty_res()]
        raise _wire_err("23505", "dup")

    eng_we = _FakeEngine(lambda: _FakeConn(_dml_wire_err, tx_status=b"E"))
    with pytest.raises(PostgresError):
        await _exec_we.run_atomic_single_dml(eng_we, q, compiled, allow_none=False)

    # run_copy_in_on_conn / run_copy_in_standalone empty + rollback + text copy fallback
    assert await _exec_we.run_copy_in_on_conn(_FakeConn(), eng_1, Dormitory, []) == 0
    assert await _exec_we.run_copy_in_standalone(eng_1, Dormitory, []) == 0
    # Copy standalone with need_tx=True and failure triggers rollback
    eng_cp = _FakeEngine(
        lambda: _FakeConn(_dml_wire_err, tx_status=b"E"),
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql="core",
    )
    with pytest.raises(PostgresError):
        await _exec_we.run_copy_in_standalone(
            eng_cp, Dormitory, [{"code": "C1", "name": "D1"}], local_settings=[("app.x", "1")]
        )


# ---------------------------------------------------------------------------
# _read_tx, _tx, _savepoint, _read_pipeline, _pipeline, _stream, _keyed_fixpoint
# ---------------------------------------------------------------------------


async def test_tx_savepoint_pipeline_stream_and_fixpoint_edge_cases() -> None:
    def _ok_handler(stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = getattr(s, "sql", "")
            if "EXISTS" in sql:
                out.append(_bool_res(True))
            elif sql.startswith(("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "CREATE")):
                out.append(_empty_res(rows_affected=0))
            elif sql.startswith("DELETE"):
                out.append(_empty_res(rows_affected=0 if "room_assignment" in sql else 1))
            elif "UPDATE" in sql and "front_desk_note" in sql:
                out.append(_res((_col("front_desk_note_id", 23, 1),), [(1,)], rows_affected=1))
            elif "UPDATE" in sql and "dormitory" in sql:
                out.append(_res((_col("dormitory_id", 23, 1),), [(1,)], rows_affected=1))
            else:
                out.append(_int4_res(9, rows_affected=1))
        return out

    eng = _FakeEngine(lambda: _FakeConn(_ok_handler))
    conn = _FakeConn(_ok_handler)
    tx = _exec_tx.Transaction(
        eng, conn, options=TxOptions(), search_path="core", pool_mode=PoolMode.DIRECT
    )
    assert tx.pool_mode is PoolMode.DIRECT
    q = pg.select_expr(pg.lit(9))
    assert await tx.exists(Dormitory, 1) is True
    assert await tx.json_one(q, mode=pg.enums.JsonMode.CLIENT) == b'{"x":9}'
    assert await tx.json_one_or_none(q, mode=pg.enums.JsonMode.CLIENT) == b'{"x":9}'
    ddl_meth = "_execute_ddl"
    await getattr(tx, ddl_meth)(_exec_cw.CompiledDdl.create_schema("s"))
    assert await tx.insert_many([]) == []
    assert await tx.copy_in(Dormitory, []) == 0
    with pytest.raises(TypeError, match="callable"):
        tx.on_commit("not_callable")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="batch_size"):
        tx.stream(q, batch_size=0)

    # update / update_versioned / delete / delete_versioned / attach_partition in tx
    upd_d = await tx.update(1, pg.Patch(Dormitory, name="N"))
    assert upd_d.dormitory_id == 1
    assert await tx.delete(Dormitory, 1) is True
    _ht: Any = importlib.import_module("pgdorm.runtime._primitives._hydrate_targets")
    note = _ht.instantiate_table_from_dict(FrontDeskNote, {"front_desk_note_id": 1, "xmin": 5})
    upd_n = await tx.update_versioned(note, pg.Patch(FrontDeskNote, message="updated"))
    assert upd_n.front_desk_note_id == 1
    await tx.delete_versioned(note)

    # Versioned conflict paths (0 rows returned / affected)
    tx_empty = _exec_tx.Transaction(
        eng,
        _FakeConn(lambda stmts: [_empty_res(rows_affected=0) for _ in stmts]),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(OptimisticLockError):
        await tx_empty.update_versioned(note, pg.Patch(FrontDeskNote, message="updated"))
    with pytest.raises(OptimisticLockError):
        await tx_empty.delete_versioned(note)

    # tx.attach_partition on unbegun tx
    tx_unbegun = _exec_tx.Transaction(
        eng,
        _FakeConn(_ok_handler),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    bounds = PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1))
    assert "ATTACH PARTITION" in await tx_unbegun.attach_partition(Dormitory, "p1", bounds=bounds)

    # Savepoint enter failure + exit when _aborted=True + pipeline(commit=True) inside savepoint
    tx_sp = _exec_tx.Transaction(
        eng,
        _FakeConn(lambda _stmts: (_ for _ in ()).throw(_wire_err("42000", "sp err"))),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        async with tx_sp.savepoint():
            pass
    assert tx_sp._savepoint_depth == 0

    tx_sp2 = _exec_tx.Transaction(
        eng,
        _FakeConn(_ok_handler),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    async with tx_sp2.savepoint():
        with pytest.raises(RuntimeError, match="active savepoint"):
            tx_sp2.pipeline(commit=True)
        tx_sp2._aborted = True
    assert tx_sp2._savepoint_depth == 0

    # _require_open states: committed, rolled_back, aborted + CancelledError in _exec_raw
    tx_ab = _exec_tx.Transaction(
        eng,
        _FakeConn(lambda _stmts: (_ for _ in ()).throw(asyncio.CancelledError())),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(asyncio.CancelledError):
        await tx_ab._exec_raw([_prim.WireStmt(sql="SELECT 1")])
    assert tx_ab._aborted is True
    with pytest.raises(PostgresError):
        tx_ab._require_open()
    tx_ab._rolled_back = True
    with pytest.raises(RuntimeError, match="rolled back"):
        tx_ab._require_open()
    tx_ab._committed = True
    with pytest.raises(RuntimeError, match="committed"):
        tx_ab._require_open()

    # ReadPipeline in-tx fused commit + error + standalone retry (0A000) & non-wire exc
    tx_p = _exec_tx.Transaction(
        eng,
        _FakeConn(_ok_handler),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    async with tx_p.pipeline(commit=True) as pipe:
        h = pipe.add(q)
    assert h.one() == (9,)

    tx_pe = _exec_tx.Transaction(
        eng,
        _FakeConn(lambda _s: (_ for _ in ()).throw(_wire_err("42000", "pipe err"))),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        async with tx_pe.pipeline() as pipe:
            pipe.add(q)

    # Standalone ReadPipeline: 0A000 retry -> success, then non-wire error
    p_tries = 0

    def _pipe_retry(stmts: list[object]) -> list[object]:
        nonlocal p_tries
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [_empty_res()]
        p_tries += 1
        if p_tries == 1:
            raise _wire_err("0A000", "stale")
        return [_int4_res(5) for _ in stmts]

    eng_pr = _FakeEngine(lambda: _FakeConn(_pipe_retry, tx_status=b"E"))
    async with _exec_rp.ReadPipeline(eng_pr, search_path=None, pool_mode=PoolMode.DIRECT) as rp:
        rp._standalone_temps.add("pg_temp.t1")
        h_rp = rp.add(q)
    assert h_rp.one() == (5,)
    assert p_tries >= 2

    eng_pe = _FakeEngine(lambda: _FakeConn(lambda _s: (_ for _ in ()).throw(RuntimeError("boom"))))
    with pytest.raises(RuntimeError, match="boom"):
        async with _exec_rp.ReadPipeline(eng_pe, search_path=None, pool_mode=PoolMode.DIRECT) as rp:
            rp.add(q)

    # _stream.py edge cases: batch_size < 1, RowStream.__del__, aclose(on_del=None)
    with pytest.raises(ValueError, match="batch_size"):
        _exec_st.stream_from_pool(eng, q, _exec_we.compile_for_write(q, None), batch_size=0)

    async def _empty_gen() -> AsyncGenerator[list[object]]:
        if False:
            yield []

    rs_none = _exec_st.RowStream(_empty_gen(), on_del=None)
    await rs_none.aclose()
    rs_bad = _exec_st.RowStream(_empty_gen(), on_del=["x", "y"])
    rs_bad.__del__()
    c_del = _FakeConn()
    rs_real = _exec_st.RowStream(_empty_gen(), on_del=[eng, c_del])
    rs_real.__del__()
    assert c_del.poisoned is True

    # _stream.py stream_from_tx without SQL-cov (with patched stream_query_batches)
    c_st = _FakeConn()
    done_flag: list[bool] = []

    async def _fake_stream_batches(
        *_args: object, **_kwargs: object
    ) -> AsyncGenerator[tuple[tuple[_prim.ColumnDesc, ...], list[object]]]:
        yield (_col("x", 23, 1),), [(11,)]

    orig_stream = _exec_st.stream_query_batches
    _exec_st.stream_query_batches = _fake_stream_batches
    try:
        out_batches = [
            b
            async for b in _exec_st.stream_from_tx(
                c_st,
                eng,
                q,
                _exec_we.compile_for_write(q, None),
                batch_size=10,
                begin_prefix=[],
                local_settings=(),
                on_done=lambda: done_flag.append(True),
            )
        ]
    finally:
        _exec_st.stream_query_batches = orig_stream
    assert out_batches == [[(11,)]]
    assert done_flag == [True]

    # _keyed_fixpoint non-SQL-cov path
    plan = _exec_kf.KeyedFixpointPlan(
        state_table=RoomAssignment,
        ddl=(),
        reset_stmt=None,
        seed_stmt=None,
        step_stmts=(pg.delete(RoomAssignment).where(RoomAssignment.room_assignment_id == 0),),
        tracked_indices=(0,),
    )
    res_kf = await _exec_kf._run_keyed_rounds(tx, RoomAssignment, plan, max_rounds=2)
    assert res_kf.rounds == 1
    assert res_kf.row_count == 9


# ---------------------------------------------------------------------------
# _probe_schema, _probe_wire, _probe_pipeline edge cases
# ---------------------------------------------------------------------------


async def test_probe_helpers_edge_cases() -> None:
    eng = _FakeEngine()
    # encode_probe_wire param_types fallback
    probe_obj = type(
        "_P",
        (),
        {
            "probe_sql": "SELECT $1",
            "probe_params": (42,),
            "probe_param_types": ("int4",),
            "probe_param_oids": (0,),
        },
    )()
    w = _exec_ps.encode_probe_wire(cast(Any, probe_obj))
    assert w.param_oids == (23,)

    # decode_probe_hits: empty, array single col, multi scalar cols, bare bool
    assert _exec_ps.decode_probe_hits(_empty_res()) == []
    col_b = _col("a", 16, 1)
    multi = _res((col_b, col_b), [(True, False)], rows_affected=1)
    assert _exec_ps.decode_probe_hits(multi) == [True, False]
    assert _exec_ps.decode_probe_hits(_res((col_b,), [True], rows_affected=1)) == [True]

    # merge_probe_flushes: empty list + empty stmts
    assert _exec_ps.merge_probe_flushes([]) is None
    empty_flush = _prim.BatchFlushSummary(sync_count=1, wall_us=1, statements=())
    assert _exec_ps.merge_probe_flushes([empty_flush]) is None

    # _emit_merged_flush & _emit_pipeline_flush when merged is None
    _exec_pw._emit_merged_flush(eng, [], silent_main=False)
    _exec_pp._emit_pipeline_flush(eng, [])
    assert not eng.flushes

    # _rollback_probe_savepoint: early return when idle + exception poisons conn
    c_idle = _FakeConn(tx_status=b"I")
    await _exec_pw._rollback_probe_savepoint(c_idle)
    assert not c_idle.batches

    c_rb_err = _FakeConn(lambda _s: (_ for _ in ()).throw(RuntimeError("rb")), tx_status=b"E")
    await _exec_pw._rollback_probe_savepoint(c_rb_err)
    assert c_rb_err.poisoned is True

    # _ConnSilentExecutor: unsupported compiled -> ((), 0) + in_tx error with tx_status == b"E"
    c_sp = _FakeConn(
        lambda stmts: (
            [_empty_res() for _ in stmts]
            if any("ROLLBACK TO SAVEPOINT" in getattr(s, "sql", "") for s in stmts)
            else (_ for _ in ()).throw(RuntimeError("meta fail"))
        ),
        tx_status=b"E",
    )
    adapter = _exec_ps._ConnSilentExecutor(c_sp, 1, in_tx=True)
    assert await adapter.execute_compiled_silent("not_compiled") == ((), 0)
    compiled = _exec_we.compile_for_write(pg.select_expr(pg.lit(1)), None)
    assert await adapter.execute_compiled_silent(compiled) == ((), 0)

    # _active_role_from_settings, _has_bool_generated_cols, _probe_post_dml_schema non-Table
    assert _exec_ps._active_role_from_settings([("app.a", "1"), ("ROLE", "r1")]) == "r1"
    col_gen = type("_Col", (), {"generated": "always", "pg_type": "boolean"})()
    tbl_gen = type(
        "_T",
        (),
        {
            "__pg_generated__": (),
            "__pg_columns__": {"flag": col_gen},
            "__pg_meta__": TableInfo(columns={"flag": col_gen}),  # ty: ignore[invalid-argument-type]
        },
    )
    assert _exec_ps._has_bool_generated_cols(tbl_gen) is True
    await _exec_ps._probe_post_dml_schema(
        c_idle,
        eng,
        object,
        in_tx=False,
        search_path=None,
        cb=lambda *_a: None,
        probe_excludes=False,
    )

    # record_schema_cov_after_dml with empty __pg_table__
    class _EmptyTbl:
        __pg_schema__ = "core"
        __pg_table__ = ""
        __pg_meta__ = TableInfo(schema="core", table="")

    class _FakeRec:
        def match_schema_table(self, _tbl: object, _verb: object) -> bool:
            return True

    pending = type(
        "_FakePending", (), {"sql": "INSERT INTO x VALUES (1)", "table_cls": _EmptyTbl}
    )()
    token = _sql_cov._SCOPED_RECORDERS.set((_FakeRec(),))
    try:
        await _exec_ps.record_schema_cov_after_dml(c_idle, eng, cast(Any, pending), rows_affected=1)
    finally:
        _sql_cov._SCOPED_RECORDERS.reset(token)

    # _run_with_stale_retry caps 26000/0A000 retries at exactly 2 retries (3 total attempts)
    cw_mod = importlib.import_module("pgdorm.runtime._exec._compile_wire")
    retry_attempts = 0

    def _always_26000(_stmts: object) -> list[object]:
        nonlocal retry_attempts
        retry_attempts += 1
        raise _prim.PgWireError(_prim.PgErrorFields(sqlstate="26000", message="stale stmt"))

    c_stale = _FakeConn(_always_26000)
    eng_stale = _FakeEngine(lambda: c_stale)
    with pytest.raises(pg.PostgresError):
        await cw_mod._run_with_stale_retry(eng_stale, [_prim.WireStmt(sql="SELECT 1")], 0)
    assert retry_attempts == 3

    # _run_keyed_rounds invokes on_first_round exclusively on round 1 (both 1-round & 2-round runs)
    kf_mod = importlib.import_module("pgdorm.runtime._exec._keyed_fixpoint")
    from schema.core import StageRegionDepth

    step_stmt = pg.delete(StageRegionDepth).allow_full_table(reason="fixpoint test")
    plan = kf_mod.build_keyed_fixpoint_plan(
        StageRegionDepth, seed=None, step=step_stmt, create_ddl=False
    )

    class _FakeFixTx:
        def __init__(self, deltas: list[int]) -> None:
            self._deltas = list(deltas)
            self.round_seen = 0

        def _compile(self, stmt: object) -> object:
            return pg.compile(stmt)  # ty: ignore[invalid-argument-type]

        async def _ensure_begun_and_exec(self, stmts: list[Any]) -> list[Any]:
            if any("count(*)" in s.sql.lower() for s in stmts):
                return [_res((_col("count", 20, 0),), [(0,)], rows_affected=1)]
            self.round_seen += 1
            d = self._deltas.pop(0)
            return [_res((), [], rows_affected=d) for _ in stmts]

    for deltas in ([0], [2, 0]):
        ftx = _FakeFixTx(deltas)
        fired_rounds: list[int] = []
        res = await kf_mod._run_keyed_rounds(
            cast(Any, ftx),
            StageRegionDepth,
            plan,
            5,
            on_first_round=lambda tx=ftx, log=fired_rounds: log.append(tx.round_seen),
        )
        assert res.rounds == len(deltas)
        assert fired_rounds == [1]
