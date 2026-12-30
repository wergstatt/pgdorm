"""Zero-mock edge-case tests for runtime _exec/ execution, streaming, and probing."""

import asyncio
import importlib
from collections.abc import AsyncGenerator
from datetime import date
from typing import Any, cast

import pytest

import pgdorm as pg
from pgdorm import ExplainOptions, TxOptions
from pgdorm.enums import JsonMode, PoolMode
from pgdorm.errors import MultipleResultsError, NoResultError, OptimisticLockError, PostgresError
from pgdorm.model import BoolCombineNode, PartitionBounds, TableInfo
from tests.test_support.dorm import Dormitory, FrontDeskNote, RoomAssignment
from tests.test_support.wire_stubs import (
    FakeConn,
    FakeEngine,
    bool_res,
    empty_res,
    int4_res,
    make_col,
    make_res,
    raising_handler,
    text_res,
    wire_err,
)

_prim = importlib.import_module("pgdorm.runtime._primitives")
_exec_cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_exec_ddl = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
_exec_kf = importlib.import_module("pgdorm.runtime._exec._keyed_fixpoint")
_exec_pp = importlib.import_module("pgdorm.runtime._exec._probe_pipeline")
_exec_ps = importlib.import_module("pgdorm.runtime._exec._probe_schema")
_exec_pw = importlib.import_module("pgdorm.runtime._exec._probe_wire")
_exec_rbac = importlib.import_module("pgdorm.runtime._exec._rbac_bootstrap")
_exec_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
_exec_rp = importlib.import_module("pgdorm.runtime._exec._read_pipeline")
_exec_st: Any = importlib.import_module("pgdorm.runtime._exec._stream")
_exec_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_exec_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_sql_cov = importlib.import_module("pgdorm.runtime._sql_cov")


async def test_ddl_ops_and_rbac_edge_cases() -> None:
    eng_empty = FakeEngine()
    await _exec_ddl._exec_tx_batch(eng_empty, [])
    assert not eng_empty.flushes

    tries = 0

    def _race_handler(stmts: list[object]) -> list[object]:
        nonlocal tries
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        tries += 1
        if tries == 1:
            raise wire_err("42P07", "already exists")
        if tries == 2:
            raise wire_err("42710", 'type "workspace" already exists')
        if tries == 3:
            raise wire_err("23505", "dup", constraint="pg_type_typname_nsp_index")
        raise RuntimeError("hard crash")

    eng_race = FakeEngine(lambda: FakeConn(_race_handler, tx_status=b"E"))
    with pytest.raises(RuntimeError, match="hard crash"):
        await _exec_ddl._exec_tx_batch(eng_race, [_prim.WireStmt(sql="CREATE TABLE x ()")])
    assert tries == 4

    dup_obj_tries = 0

    def _dup_obj_recover(stmts: list[object]) -> list[object]:
        nonlocal dup_obj_tries
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        dup_obj_tries += 1
        if dup_obj_tries == 1:
            raise wire_err("42710", 'type "workspace" already exists')
        return [empty_res()]

    eng_dup_obj = FakeEngine(lambda: FakeConn(_dup_obj_recover, tx_status=b"E"))
    await _exec_ddl._exec_tx_batch(eng_dup_obj, [_prim.WireStmt(sql="CREATE TABLE workspace ()")])
    assert dup_obj_tries == 2

    class _NoSchemaTbl:
        __pg_table__ = "bare_tbl"
        __pg_schema__ = None
        __pg_meta__ = TableInfo(table="bare_tbl", schema=None)

    def _scale_err(stmts: list[object]) -> list[object]:
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        raise wire_err("42P01", "missing")

    with pytest.raises(PostgresError):
        await _exec_ddl.execute_simulate_scale(
            FakeEngine(lambda: FakeConn(_scale_err, tx_status=b"E")),
            _NoSchemaTbl,  # ty: ignore[invalid-argument-type]
            relpages=5,
            reltuples=10.0,
        )

    conn_ok = FakeConn()
    eng_ok = FakeEngine(lambda: conn_ok)
    bounds = PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1))
    assert "ATTACH PARTITION" in await _exec_ddl.execute_attach_partition(
        eng_ok, Dormitory, "dorm_p1", bounds=bounds, conn=conn_ok
    )
    assert "ATTACH PARTITION" in await _exec_ddl.execute_attach_partition(
        eng_ok, Dormitory, "dorm_p1", bounds=bounds
    )
    assert await _exec_ddl.execute_create_partitions(eng_ok, Dormitory, []) == []
    assert (
        len(
            await _exec_ddl.execute_create_partitions(
                eng_ok, Dormitory, [("dorm_p1", bounds)], if_not_exists=False, conn=conn_ok
            )
        )
        == 1
    )
    assert (
        len(
            await _exec_ddl.execute_create_partitions(
                eng_ok, Dormitory, [("dorm_p1", bounds)], if_not_exists=False
            )
        )
        == 1
    )

    def _part_ver(stmts: list[object]) -> list[object]:
        cols = (
            make_col("relname", 25, 0),
            make_col("pnsp", 25, 0),
            make_col("pname", 25, 0),
            make_col("bound", 25, 0),
            make_col("nsp", 25, 0),
        )
        ver = make_res(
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
        return [*[empty_res() for _ in stmts[:-1]], ver]

    assert (
        len(
            await _exec_ddl.execute_create_partitions(
                eng_ok,
                Dormitory,
                [("dorm_p1", bounds)],
                if_not_exists=True,
                conn=FakeConn(_part_ver),
            )
        )
        == 1
    )
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_create_partitions(
            FakeEngine(lambda: FakeConn(raising_handler(wire_err("42P07", "err")))),
            Dormitory,
            [("dorm_p1", bounds)],
            if_not_exists=True,
        )

    class _FakeGrant:
        def __init__(self, kind: str, table_name: str | None = None) -> None:
            self.kind, self.schema_name, self.table_name, self.privileges = (
                kind,
                "core",
                table_name,
                ("SELECT",),
            )

    class _FakeRole:
        name = "app_reader"

    fake_grants = (_FakeGrant("table", "not_in_eligible"), _FakeGrant("other_kind"))
    out_ddls: list[Any] = []
    _exec_rbac._plan_role_grants(
        cast(Any, _FakeRole()), cast(Any, fake_grants), [Dormitory], out_ddls, set()
    )
    assert out_ddls == []

    class _FakePol:
        name, cmd, roles, using_sql, with_check_sql, permissive = (
            "p_tenant",
            "ALL",
            ("app_reader",),
            "true",
            None,
            True,
        )

    class _PolTbl:
        __pg_schema__, __pg_table__, __pg_temp_mode__, __pg_read_only__ = (
            "core",
            "pol_t",
            None,
            False,
        )
        __pg_resolved_policies__ = (_FakePol(),)
        __pg_meta__ = TableInfo(
            schema="core",
            table="pol_t",
            resolved_policies=(_FakePol(),),  # ty: ignore[invalid-argument-type]
        )

    assert any(
        "CREATE POLICY" in d.sql
        for d in _exec_rbac.plan_rbac_bootstrap_ddls(
            [_PolTbl],  # ty: ignore[invalid-argument-type]
            [],
            current_user="postgres",
        ).policy_ddls
    )


async def test_read_and_write_executor_edge_cases() -> None:
    q = pg.select(Dormitory)
    compiled = _exec_we.compile_for_write(q, None)

    with pytest.raises(NoResultError) as ei:
        _exec_re.check_one([], op_tag="tag1", shape_hash=7, stmt=q)
    assert ei.value.tag == "tag1"
    with pytest.raises(MultipleResultsError) as ei2:
        _exec_re.check_one_or_none([1, 2], op_tag="tag2", shape_hash=7, stmt=q)
    assert ei2.value.tag == "tag2"

    null_res = make_res((make_col("j", 3802, 1),), [None], rows_affected=1)
    assert _exec_re._read_first_json_cell(null_res) is None
    assert (
        _exec_re._read_first_json_cell(
            make_res((make_col("j", 3802, 1),), [b'{"a":1}'], rows_affected=1)
        )
        == b'{"a":1}'
    )
    assert (
        _exec_re._read_first_json_cell(make_res((make_col("j", 114, 0),), [({"a": 1},)]))
        == b'{"a":1}'
    )
    assert _exec_re._read_first_json_cell(make_res((make_col("j", 114, 0),), [("[]",)])) == b"[]"
    with pytest.raises(NoResultError):
        _exec_re._extract_server_json(null_res, single=True, allow_none=False, compiled=compiled)

    sql_exp = _exec_re.build_explain_sql(
        "SELECT 1",
        ExplainOptions(analyze=True, timing=False, buffers=True, settings=True, wal=True),
    )
    assert all(tok in sql_exp for tok in ("ANALYZE", "TIMING OFF", "BUFFERS", "SETTINGS", "WAL"))
    assert "GENERIC_PLAN" in _exec_re.build_explain_sql(
        "SELECT 1", ExplainOptions(generic_plan=True)
    )

    eng_exp = FakeEngine()
    with pytest.raises(ValueError, match="Invalid EXPLAIN JSON"):
        await _exec_re.run_explain_on_conn(
            FakeConn(lambda stmts: [empty_res() for _ in stmts]), eng_exp, compiled
        )
    jb_plan = make_res(
        (make_col("QUERY PLAN", 3802, 1),),
        [b'[{"Plan": {"Node Type": "Result"}}]'],
        rows_affected=1,
    )
    assert (
        "Result"
        in (
            await _exec_re.run_explain_on_conn(
                FakeConn(lambda stmts: [jb_plan for _ in stmts]), eng_exp, compiled
            )
        ).raw_json
    )

    c_fail_tx = FakeConn(
        lambda stmts: (
            [empty_res() for _ in stmts]
            if len(stmts) == 2 and "ROLLBACK TO SAVEPOINT" in getattr(stmts[0], "sql", "")
            else raising_handler(wire_err("42000", "bad"))(stmts)
        ),
        tx_status=b"E",
    )
    with pytest.raises(_prim.PgWireError):
        await _exec_re.run_explain_on_conn(c_fail_tx, eng_exp, compiled, in_tx=True)
    await _exec_re._cleanup_failed_explain(FakeConn(tx_status=b"I"), in_tx=True)
    await _exec_re._cleanup_failed_explain(FakeConn(tx_status=b"T"), in_tx=False)

    class _Leaf:
        op = "="

    nested_and = BoolCombineNode(
        op="AND",
        items=(_Leaf(), BoolCombineNode(op="AND", items=(_Leaf(),))),  # ty: ignore[invalid-argument-type]
    )
    assert len(_exec_we._collect_and_terms([nested_and])) == 2
    assert "code" in _exec_we._single_unique_col_names(Dormitory)
    assert _exec_we._is_single_pk_predicate(pg.select(Dormitory), None) is False
    upd_pk = pg.update(Dormitory).set(name="A").where(Dormitory.dormitory_id == 1)
    assert _exec_we._is_multi_row_capable_dml(upd_pk) is False
    assert (
        _exec_we._is_multi_row_capable_dml(
            pg.update(Dormitory).set(name="A").where(Dormitory.name == "B")
        )
        is True
    )
    assert (
        _exec_we._is_multi_row_capable_dml(
            pg.insert(Dormitory).from_select(
                pg.select(Dormitory).columns(Dormitory.code), columns=(Dormitory.code,)
            )
        )
        is True
    )
    assert _exec_we._is_multi_row_capable_dml(upd_pk.returning(Dormitory.dormitory_id)) is False

    two_rows = make_res((make_col("x", 23, 1),), [(1,), (2,)], rows_affected=2)
    with pytest.raises(MultipleResultsError):
        await _exec_we.run_atomic_single_dml(
            FakeEngine(lambda: FakeConn(lambda stmts: [two_rows for _ in stmts])),
            q,
            compiled,
            allow_none=False,
        )
    eng_0 = FakeEngine(lambda: FakeConn(lambda stmts: [empty_res() for _ in stmts]))
    assert await _exec_we.run_atomic_single_dml(eng_0, q, compiled, allow_none=True) is None
    with pytest.raises(KeyError):
        await _exec_we.run_atomic_single_dml(eng_0, q, compiled, allow_none=False, error=KeyError)

    q_scalar = pg.select_expr(pg.lit(7))
    c_scalar = _exec_we.compile_for_write(q_scalar, None)
    eng_1 = FakeEngine(lambda: FakeConn(lambda stmts: [int4_res(7) for _ in stmts]))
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

    def _dml_err(stmts: list[object]) -> list[object]:
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        raise wire_err("23505", "dup")

    with pytest.raises(PostgresError):
        await _exec_we.run_atomic_single_dml(
            FakeEngine(lambda: FakeConn(_dml_err, tx_status=b"E")), q, compiled, allow_none=False
        )

    assert await _exec_we.run_copy_in_on_conn(FakeConn(), eng_1, Dormitory, []) == 0
    assert await _exec_we.run_copy_in_standalone(eng_1, Dormitory, []) == 0
    with pytest.raises(PostgresError):
        await _exec_we.run_copy_in_standalone(
            FakeEngine(
                lambda: FakeConn(_dml_err, tx_status=b"E"),
                pool_mode=PoolMode.TRANSACTION,
                search_path_sql="core",
            ),
            Dormitory,
            [{"code": "C1", "name": "D1"}],
            local_settings=[("app.x", "1")],
        )


async def test_tx_savepoint_pipeline_stream_and_fixpoint_edge_cases() -> None:
    def _ok(stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = getattr(s, "sql", "")
            if "EXISTS" in sql:
                out.append(bool_res(True))
            elif sql.startswith(("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "CREATE")):
                out.append(empty_res())
            elif sql.startswith("DELETE"):
                out.append(empty_res(rows_affected=0 if "room_assignment" in sql else 1))
            elif "UPDATE" in sql and "front_desk_note" in sql:
                out.append(
                    make_res((make_col("front_desk_note_id", 23, 1),), [(1,)], rows_affected=1)
                )
            elif "UPDATE" in sql and "dormitory" in sql:
                out.append(make_res((make_col("dormitory_id", 23, 1),), [(1,)], rows_affected=1))
            else:
                out.append(int4_res(9))
        return out

    eng = FakeEngine(lambda: FakeConn(_ok))
    tx = _exec_tx.Transaction(
        eng, FakeConn(_ok), options=TxOptions(), search_path="core", pool_mode=PoolMode.DIRECT
    )
    assert tx.pool_mode is PoolMode.DIRECT
    q = pg.select_expr(pg.lit(9))
    assert await tx.exists(Dormitory, 1) is True
    assert await tx.json_one(q, mode=JsonMode.CLIENT) == b'{"x":9}'
    assert await tx.json_one_or_none(q, mode=JsonMode.CLIENT) == b'{"x":9}'
    ddl_meth = "_execute_ddl"
    await getattr(tx, ddl_meth)(_exec_cw.CompiledDdl.create_schema("s"))
    assert await tx.insert([]) == []
    assert await tx.copy_in(Dormitory, []) == 0
    with pytest.raises(TypeError, match="callable"):
        tx.on_commit("not_callable")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="batch_size"):
        tx.stream(q, batch_size=0)

    assert (await tx.update(1, pg.Patch(Dormitory, name="N"))).dormitory_id == 1
    assert await tx.delete(Dormitory, 1) is True
    _rp: Any = importlib.import_module("pgdorm.runtime._primitives._row_program")
    note = _rp.row_maker(FrontDeskNote, (make_col("front_desk_note_id", 20), make_col("xmin", 28)))(
        (1, 5)
    )
    assert (
        await tx.update(note, pg.Patch(FrontDeskNote, message="updated"))
    ).front_desk_note_id == 1
    assert await tx.delete(note) is True

    tx_empty = _exec_tx.Transaction(
        eng,
        FakeConn(lambda stmts: [empty_res() for _ in stmts]),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(OptimisticLockError):
        await tx_empty.update(note, pg.Patch(FrontDeskNote, message="updated"))
    with pytest.raises(OptimisticLockError):
        await tx_empty.delete(note)

    tx_unbegun = _exec_tx.Transaction(
        eng, FakeConn(_ok), options=TxOptions(), search_path="core", pool_mode=PoolMode.DIRECT
    )
    bounds = PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1))
    assert "ATTACH PARTITION" in await tx_unbegun.attach_partition(Dormitory, "p1", bounds=bounds)

    tx_sp = _exec_tx.Transaction(
        eng,
        FakeConn(raising_handler(wire_err("42000", "sp err"))),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        async with tx_sp.savepoint():
            pass
    assert tx_sp._savepoint_depth == 0

    tx_sp2 = _exec_tx.Transaction(
        eng, FakeConn(_ok), options=TxOptions(), search_path="core", pool_mode=PoolMode.DIRECT
    )
    async with tx_sp2.savepoint():
        with pytest.raises(RuntimeError, match="active savepoint"):
            tx_sp2.pipeline(commit=True)
        tx_sp2._aborted = True
    assert tx_sp2._savepoint_depth == 0

    tx_ab = _exec_tx.Transaction(
        eng,
        FakeConn(raising_handler(asyncio.CancelledError())),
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

    tx_p = _exec_tx.Transaction(
        eng, FakeConn(_ok), options=TxOptions(), search_path="core", pool_mode=PoolMode.DIRECT
    )
    async with tx_p.pipeline(commit=True) as pipe:
        h = pipe.add(q)
    assert h.one() == (9,)

    tx_pe = _exec_tx.Transaction(
        eng,
        FakeConn(raising_handler(wire_err("42000", "pipe err"))),
        options=TxOptions(),
        search_path="core",
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        async with tx_pe.pipeline() as pipe:
            pipe.add(q)

    p_tries = 0

    def _pipe_retry(stmts: list[object]) -> list[object]:
        nonlocal p_tries
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        p_tries += 1
        if p_tries == 1:
            raise wire_err("0A000", "stale")
        return [int4_res(5) for _ in stmts]

    async with _exec_rp.ReadPipeline(
        FakeEngine(lambda: FakeConn(_pipe_retry, tx_status=b"E")),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    ) as rp:
        rp._standalone_temps.add("pg_temp.t1")
        h_rp = rp.add(q)
    assert h_rp.one() == (5,)
    assert p_tries >= 2

    with pytest.raises(RuntimeError, match="boom"):
        async with _exec_rp.ReadPipeline(
            FakeEngine(lambda: FakeConn(raising_handler(RuntimeError("boom")))),
            search_path=None,
            pool_mode=PoolMode.DIRECT,
        ) as rp:
            rp.add(q)

    with pytest.raises(ValueError, match="batch_size"):
        _exec_st.stream_from_pool(eng, q, _exec_we.compile_for_write(q, None), batch_size=0)

    async def _empty_gen() -> AsyncGenerator[list[object]]:
        if False:
            yield []

    await _exec_st.RowStream(_empty_gen(), on_del=None).aclose()
    _exec_st.RowStream(_empty_gen(), on_del=["x", "y"]).__del__()
    c_del = FakeConn()
    _exec_st.RowStream(_empty_gen(), on_del=[eng, c_del]).__del__()
    assert c_del.poisoned is True

    done_flag: list[bool] = []

    async def _fake_stream(
        *_args: object, **_kwargs: object
    ) -> AsyncGenerator[tuple[tuple[Any, ...], list[object]]]:
        yield (make_col("x", 23, 1),), [(11,)]

    orig_stream = _exec_st.stream_query_batches
    _exec_st.stream_query_batches = _fake_stream
    try:
        out_b = [
            b
            async for b in _exec_st.stream_from_tx(
                FakeConn(),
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
    assert out_b == [[(11,)]]
    assert done_flag == [True]

    plan = _exec_kf.KeyedFixpointPlan(
        state_table=RoomAssignment,
        ddl=(),
        reset_stmt=None,
        seed_stmt=None,
        step_stmts=(pg.delete(RoomAssignment).where(RoomAssignment.room_assignment_id == 0),),
        tracked_indices=(0,),
    )
    res_kf = await _exec_kf._run_keyed_rounds(tx, RoomAssignment, plan, max_rounds=2)
    assert (res_kf.rounds, res_kf.row_count) == (1, 9)


async def test_probe_helpers_edge_cases() -> None:
    eng = FakeEngine()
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
    assert _exec_ps.encode_probe_wire(cast(Any, probe_obj)).param_oids == (23,)

    col_b = make_col("a", 16, 1)
    assert _exec_ps.decode_probe_hits(empty_res()) == []
    assert _exec_ps.decode_probe_hits(
        make_res((col_b, col_b), [(True, False)], rows_affected=1)
    ) == [True, False]
    assert _exec_ps.decode_probe_hits(make_res((col_b,), [True], rows_affected=1)) == [True]

    assert _exec_ps.merge_probe_flushes([]) is None
    assert (
        _exec_ps.merge_probe_flushes(
            [_prim.BatchFlushSummary(sync_count=1, wall_us=1, statements=())]
        )
        is None
    )
    _exec_pw._emit_merged_flush(eng, [], silent_main=False)
    _exec_pp._emit_pipeline_flush(eng, [])
    assert not eng.flushes

    c_idle = FakeConn(tx_status=b"I")
    await _exec_pw._rollback_probe_savepoint(c_idle)
    assert not c_idle.batches
    c_rb_err = FakeConn(raising_handler(RuntimeError("rb")), tx_status=b"E")
    await _exec_pw._rollback_probe_savepoint(c_rb_err)
    assert c_rb_err.poisoned is True

    c_sp = FakeConn(
        lambda stmts: (
            [empty_res() for _ in stmts]
            if any("ROLLBACK TO SAVEPOINT" in getattr(s, "sql", "") for s in stmts)
            else raising_handler(RuntimeError("meta fail"))(stmts)
        ),
        tx_status=b"E",
    )
    compiled = _exec_we.compile_for_write(pg.select_expr(pg.lit(1)), None)
    assert await _exec_ps._ConnSilentExecutor(c_sp, 1, in_tx=True).execute_compiled_silent(
        compiled
    ) == ((), 0)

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

    class _EmptyTbl:
        __pg_schema__, __pg_table__ = "core", ""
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

    retry_attempts = 0

    def _always_26000(_stmts: object) -> list[object]:
        nonlocal retry_attempts
        retry_attempts += 1
        raise _prim.PgWireError(_prim.PgErrorFields(sqlstate="26000", message="stale stmt"))

    eng_stale = FakeEngine(lambda: FakeConn(_always_26000))
    with pytest.raises(pg.errors.PostgresError):
        await _exec_cw.run_with_stale_retry(
            eng_stale,
            lambda conn: conn.execute_batch([_prim.WireStmt(sql="SELECT 1")]),
            allow_retry=True,
        )
    assert retry_attempts == _exec_cw.STALE_PLAN_MAX_RETRIES + 1

    # Retrying is unsafe inside a transaction with prior work (allow_retry=False).
    unsafe_attempts = 0
    rolled_back = False

    def _unsafe_26000(stmts: list[object]) -> list[object]:
        nonlocal unsafe_attempts, rolled_back
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            rolled_back = True
            return [empty_res()]
        unsafe_attempts += 1
        raise _prim.PgWireError(_prim.PgErrorFields(sqlstate="26000", message="stale stmt"))

    eng_unsafe = FakeEngine(lambda: FakeConn(_unsafe_26000, tx_status=b"E"))
    with pytest.raises(pg.errors.PostgresError):
        await _exec_cw.run_with_stale_retry(
            eng_unsafe,
            lambda conn: conn.execute_batch([_prim.WireStmt(sql="SELECT 1")]),
            allow_retry=False,
        )
    assert unsafe_attempts == 1
    assert rolled_back is True
    assert eng_unsafe.released[-1].cleared_cache == 0

    # Probed server-JSON execution retries stale plans (0A000) via the shared retry helper.
    srv_json_tries = 0

    def _srv_json_retry(stmts: list[object]) -> list[object]:
        nonlocal srv_json_tries
        sqls = [getattr(s, "sql", "") for s in stmts]
        if any("pg_proc" in s for s in sqls) or sqls in (["ROLLBACK"], ["BEGIN"], ["COMMIT"]):
            return [empty_res() for _ in stmts]
        if any("json" in s for s in sqls):
            srv_json_tries += 1
            if srv_json_tries == 1:
                raise wire_err("0A000", "cached plan must not change result type")
            return [text_res("[]") for _ in stmts]
        return [empty_res() for _ in stmts]

    with _sql_cov.SqlCoverageRecorder():
        eng_sj = FakeEngine(lambda: FakeConn(_srv_json_retry))
        q_sj = pg.select_expr(pg.lit(1))
        c_sj = pg.compile(q_sj)
        assert await _exec_re.run_pool_json(eng_sj, q_sj, c_sj, mode=JsonMode.SERVER) == b"[]"
        assert srv_json_tries == 2

    from schema.core import StageRegionDepth

    plan = _exec_kf.build_keyed_fixpoint_plan(
        StageRegionDepth,
        seed=None,
        step=pg.delete(StageRegionDepth).allow_full_table(reason="fixpoint test"),
        create_ddl=False,
    )

    class _FakeFixTx:
        def __init__(self, deltas: list[int]) -> None:
            self._deltas, self.round_seen = list(deltas), 0
            self._begun = True
            self._local_settings: tuple[tuple[str, str], ...] = ()
            self._engine = FakeEngine()
            self._conn = FakeConn(self._handle_batch)

        def _handle_batch(self, stmts: list[Any]) -> list[Any]:
            self.round_seen += 1
            return [make_res((), [], rows_affected=self._deltas.pop(0)) for _ in stmts]

        def _compile(self, stmt: object) -> object:
            return pg.compile(stmt)  # ty: ignore[invalid-argument-type]

        async def _ensure_begun_and_exec(self, stmts: list[Any]) -> list[Any]:
            if any("count(*)" in s.sql.lower() for s in stmts):
                return [make_res((make_col("count", 20, 0),), [(0,)], rows_affected=1)]
            return self._handle_batch(stmts)

        async def _guarded[T](
            self,
            work: Any,
            *,
            enforce_deadline: bool = True,
            commit: bool = False,
        ) -> T:
            _ = (enforce_deadline, commit)
            return await work

    for deltas in ([0], [2, 0]):
        ftx, fired = _FakeFixTx(deltas), []
        res = await _exec_kf._run_keyed_rounds(
            cast(Any, ftx),
            StageRegionDepth,
            plan,
            5,
            on_first_round=lambda tx=ftx, log=fired: log.append(tx.round_seen),
        )
        assert res.rounds == len(deltas)
        assert fired == [1]
