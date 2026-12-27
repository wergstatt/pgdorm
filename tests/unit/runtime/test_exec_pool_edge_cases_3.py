"""Zero-mock branch-completion tests for remaining runtime _exec/ and _pool/ paths."""

import asyncio
import importlib
from collections.abc import AsyncGenerator, Callable, Iterator
from datetime import date
from typing import Any, cast

import pytest

import pgdorm as pg
from cookbook_operational_doctor_and_types import DoorGateway
from pgdorm import (
    MultipleResultsError,
    PostgresError,
    QueryBuildError,
    SchemaLintError,
    TxOptions,
)
from pgdorm.enums import JsonMode, OnCommit, PoolMode
from pgdorm.model import PartitionBounds, ResolvedUnique, TableInfo
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import ReadPool
from schema.core import StageRegionDepth, StageRegionDepthSession
from tests.test_support.dorm import Dormitory, Region, Room, RoomAssignment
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
_exec_ext = importlib.import_module("pgdorm.runtime._exec._extensions")
_exec_hlp = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
_exec_kf = importlib.import_module("pgdorm.runtime._exec._keyed_fixpoint")
_exec_pipe = importlib.import_module("pgdorm.runtime._exec._pipeline")
_exec_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
_exec_rp = importlib.import_module("pgdorm.runtime._exec._read_pipeline")
_exec_st: Any = importlib.import_module("pgdorm.runtime._exec._stream")
_exec_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_exec_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_sql_cov = importlib.import_module("pgdorm.runtime._sql_cov")


async def test_ddl_compile_wire_helpers_extensions_and_pipeline_branches() -> None:
    # _compile_wire.py:285->290 (conn already poisoned during non-tx DDL skips RESET search_path)
    def _poison_on_ddl(stmts: list[object]) -> list[object]:
        if any("VACUUM" in getattr(s, "sql", "") for s in stmts):
            c_p.poisoned = True
        return [_empty_res() for _ in stmts]

    c_p = _FakeConn(_poison_on_ddl)
    eng_p = _FakeEngine(lambda: c_p, pool_mode=PoolMode.TRANSACTION, search_path_sql="core")

    await _exec_cw.execute_standalone_ddl(
        eng_p, CompiledDdl(sql="VACUUM core.dormitory"), allow_tx_search_path=True
    )

    # _exec_helpers.rollback_if_in_tx exception path -> conn.poisoned = True
    c_rb = _FakeConn(lambda _s: (_ for _ in ()).throw(RuntimeError("rb")), tx_status=b"E")
    await _exec_hlp.rollback_if_in_tx(c_rb)
    assert c_rb.poisoned is True

    # _extensions.py:92 conflicting explicit extensions
    e1 = pg.Extension("citext", schema="public")
    e2 = pg.Extension("citext", schema="ext")
    with pytest.raises(SchemaLintError, match="Conflicting"):
        _exec_ext.merge_extension_specs([e1, e2], [])

    # _pipeline.py:200 standalone _record_stage_temp with OnCommit.DELETE_ROWS
    pipe = _exec_pipe.Pipeline(_FakeEngine(), search_path=None, pool_mode=PoolMode.DIRECT)
    fake_del = type("_TmpDel", (), {"__pg_meta__": TableInfo(temp_mode=OnCommit.DELETE_ROWS)})
    pipe._record_stage_temp(fake_del, "pg_temp.tmp_del", create_ddl=True)  # ty: ignore[invalid-argument-type]
    assert "pg_temp.tmp_del" in pipe._standalone_temps

    # _ddl_ops.py: gist hint, empty TypeTable seed, non-race error, detach finalize
    gist_exc = _prim.pg_error_from_fields(
        _prim.PgErrorFields(
            sqlstate="42704",
            message='data type integer has no default operator class for access method "gist"',
        )
    )
    with pytest.raises(SchemaLintError, match="btree_gist"):
        _exec_ddl._raise_gist_hint_if_applicable(gist_exc)
    other_exc = _prim.pg_error_from_fields(_prim.PgErrorFields(sqlstate="42000", message="syntax"))
    _exec_ddl._raise_gist_hint_if_applicable(other_exc)

    class _EmptyTTMeta(type):
        def __iter__(cls) -> Iterator[object]:
            return iter(())

    class _EmptyTT(metaclass=_EmptyTTMeta):
        __pg_schema__ = None
        __pg_table__ = "empty_tt"
        __pg_meta__ = TableInfo(table="empty_tt")

    assert _exec_ddl._build_type_table_seed_wire(cast(Any, _EmptyTT), search_path=None) is None

    eng_nonrace = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: (
                [_empty_res()]
                if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]
                else (_ for _ in ()).throw(_wire_err("42704", 'access method "gist"'))
            ),
            tx_status=b"E",
        )
    )
    with pytest.raises(PostgresError):
        await _exec_ddl._exec_tx_batch(eng_nonrace, [_prim.WireStmt(sql="CREATE TABLE x ()")])
    with pytest.raises(SchemaLintError, match="btree_gist"):
        await _exec_ddl.execute_create_all(eng_nonrace, [Dormitory])

    eng_other_pg = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: (
                [_empty_res()]
                if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]
                else (_ for _ in ()).throw(_wire_err("42000", "other"))
            ),
            tx_status=b"E",
        )
    )
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_create_all(eng_other_pg, [Dormitory])

    with pytest.raises(ValueError, match="relpages"):
        await _exec_ddl.execute_simulate_scale(eng_p, Dormitory, relpages=-1, reltuples=1.0)
    with pytest.raises(ValueError, match="reltuples"):
        await _exec_ddl.execute_simulate_scale(eng_p, Dormitory, relpages=1, reltuples=-1.0)

    # execute_detach_partition 55000 pending detach -> FINALIZE + non-matching re-raise
    detach_calls = 0

    def _detach_handler(stmts: list[object]) -> list[object]:
        nonlocal detach_calls
        detach_calls += 1
        if detach_calls == 1:
            raise _wire_err("55000", "partition has pending detach")
        return [_empty_res() for _ in stmts]

    eng_det = _FakeEngine(lambda: _FakeConn(_detach_handler))
    sql_fin = await _exec_ddl.execute_detach_partition(eng_det, Dormitory, "p1", concurrently=True)
    assert "FINALIZE" in sql_fin

    eng_det_err = _FakeEngine(
        lambda: _FakeConn(lambda _s: (_ for _ in ()).throw(_wire_err("42P01", "no such table")))
    )
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_detach_partition(eng_det_err, Dormitory, "p1", concurrently=True)


async def test_read_write_executor_and_pool_branches() -> None:
    q = pg.select_expr(pg.lit(1))
    compiled = _exec_we.compile_for_write(q, None)

    # _read_executor: hydrate_result with __pg_nested_plan__ carrier
    class _Carrier:
        __pg_nested_plan__ = (tuple, "model", False, (), None, ())

    assert _exec_re.hydrate_result(_empty_res(), cast(Any, _Carrier())) == []

    # _read_executor: cardinality, JsonMode validation, server JSON helpers
    with pytest.raises(MultipleResultsError):
        _exec_re._check_single_raw_rows(2, allow_none=False, compiled=compiled)
    with pytest.raises(TypeError, match="JsonMode"):
        await _exec_re.run_pool_json(_FakeEngine(), q, compiled, mode="bad")  # ty: ignore[invalid-argument-type]
    assert _exec_re._read_first_json_cell(_empty_res()) is None
    two = _res((_col("j", 114, 0),), [b"{}", b"{}"], rows_affected=2)
    with pytest.raises(MultipleResultsError):
        _exec_re._extract_server_json(two, single=True, allow_none=False, compiled=compiled)
    assert (
        _exec_re._extract_server_json(
            _empty_res(), single=False, allow_none=False, compiled=compiled
        )
        == b"[]"
    )

    # _read_executor: server JSON outside SQL-cov (_run_server_json else branch)
    eng_srv_plain = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: [
                _text_res("[]") if "json" in getattr(s, "sql", "") else _empty_res() for s in stmts
            ]
        )
    )
    assert await _exec_re.run_pool_json(eng_srv_plain, q, compiled, mode=JsonMode.SERVER) == b"[]"

    # _compile_wire: timeout_ms + TRANSACTION search_path + non-retryable PgWireError
    q_to = pg.select(Dormitory).timeout(50)
    c_to = _exec_we.compile_for_write(q_to, None)
    eng_tx_err = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: (
                [_empty_res()]
                if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]
                else (_ for _ in ()).throw(_wire_err("42000", "bad"))
            ),
            tx_status=b"E",
        ),
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql="core",
    )
    with pytest.raises(PostgresError):
        await _exec_cw.execute_standalone_compiled(eng_tx_err, c_to)

    # _read_executor: run_pool_query & _run_server_json under SQL-cov (retry 0A000 + fatal error)
    with _sql_cov.SqlCoverageRecorder():
        tries = 0

        def _cov_retry(stmts: list[object]) -> list[object]:
            nonlocal tries
            sqls = [getattr(s, "sql", "") for s in stmts]
            if any("pg_proc" in s for s in sqls):
                return [_empty_res() for _ in stmts]
            if sqls == ["ROLLBACK"]:
                return [_empty_res()]
            tries += 1
            if tries == 1:
                raise _wire_err("0A000", "stale")
            raise _wire_err("42000", "fatal")

        eng_cov = _FakeEngine(lambda: _FakeConn(_cov_retry, tx_status=b"E"))
        with pytest.raises(PostgresError):
            await _exec_re.run_pool_query(eng_cov, q, compiled)
        assert tries >= 2

        eng_srv_ok = _FakeEngine(
            lambda: _FakeConn(
                lambda stmts: [
                    _text_res("[]") if "json" in getattr(s, "sql", "") else _empty_res()
                    for s in stmts
                ]
            )
        )
        assert await _exec_re.run_pool_json(eng_srv_ok, q, compiled, mode=JsonMode.SERVER) == b"[]"
        with pytest.raises(PostgresError):
            await _exec_re.run_pool_json(eng_cov, q, compiled, mode=JsonMode.SERVER)

    # _write_executor: AND/unique/where helpers, WithQuery, copy_in text & error paths
    class _BadAnd:
        op = "AND"
        items = "not_a_tuple"

    assert len(_exec_we._collect_and_terms([_BadAnd()])) == 1

    fake_tbl = type(
        "_FT",
        (),
        {
            "__pg_meta__": TableInfo(
                resolved_uniques=(
                    ResolvedUnique(name="uq_a", columns=("a",)),
                    ResolvedUnique(name="uq_bc", columns=("b", "c")),
                ),
            ),
        },
    )
    assert _exec_we._single_unique_col_names(cast(Any, fake_tbl)) == {"a"}
    upd_w = pg.update(Dormitory).set(name="A").where(Dormitory.dormitory_id == 1)
    assert len(_exec_we._extract_raw_where_preds(upd_w)) == 1
    assert _exec_we._extract_raw_where_preds(object()) == ()
    assert (
        _exec_we._is_single_pk_predicate(
            type("_W2", (), {"where_preds": (type("_Op", (), {"op": ">"})(),)})(), Dormitory
        )
        is False
    )

    cte_q = pg.cte("c", pg.select(Dormitory))
    wq = pg.with_(cte_q, query=pg.select(cte_q))
    assert _exec_we._is_multi_row_capable_dml(wq) is False
    upd_from = pg.update(Room).set(number="1").from_(Dormitory).where(Room.room_id == 1)
    assert _exec_we._is_multi_row_capable_dml(upd_from) is True

    def _copy_err(*_args: object) -> int:
        raise _wire_err("23505", "dup")

    eng_idle_err = _FakeEngine(
        lambda: _FakeConn(
            lambda _s: (_ for _ in ()).throw(_wire_err("23505", "dup")),
            tx_status=b"I",
            copy_handler=_copy_err,
        )
    )
    with pytest.raises(PostgresError):
        await _exec_we.run_atomic_single_dml(eng_idle_err, q, compiled, allow_none=False)
    with pytest.raises(PostgresError):
        await _exec_we.run_copy_in_standalone(eng_idle_err, Region, [{"code": "A", "name": "B"}])

    # copy_in binary & text format fallback
    seen_copy_fmts: list[bool] = []
    c_cp = _FakeConn(
        copy_handler=lambda _sql, _oids, rows, binary: seen_copy_fmts.append(binary) or len(rows)
    )
    n_cp = await _exec_we.run_copy_in_on_conn(
        c_cp, _FakeEngine(), Region, [{"code": "EU", "name": "Europe"}]
    )
    assert n_cp == 1
    assert seen_copy_fmts[-1] is True

    n_txt = await _exec_we.run_copy_in_on_conn(
        c_cp,
        _FakeEngine(),
        DoorGateway,
        [{"mac_address": "aa:bb:cc:dd:ee:ff"}],
        by_name=True,
    )
    assert n_txt == 1

    # _pool/_read_pool.py: close(owns_pool=False), _compile, json, json_one
    def _rp_res(s: object) -> object:
        sql = getattr(s, "sql", "")
        if "json_agg" in sql:
            return _text_res('[{"x":3}]')
        return _text_res('{"x":3}') if "row_to_json" in sql else _int4_res(3)

    eng_rp = _FakeEngine(lambda: _FakeConn(lambda stmts: [_rp_res(s) for s in stmts]))
    rpool = ReadPool._from_engine(
        eng_rp, search_path=None, pool_mode=PoolMode.DIRECT, owns_pool=False
    )
    assert rpool._compile(q).sql == rpool.compile(q).sql
    assert await rpool.json(q) == b'[{"x":3}]'
    assert await rpool.json_one(q) == b'{"x":3}'
    assert await rpool.json(q, mode=JsonMode.CLIENT) == b'[{"x":3}]'
    assert await rpool.json_one(q, mode=JsonMode.CLIENT) == b'{"x":3}'
    await rpool.close()


async def test_tx_pipeline_stream_and_fixpoint_remaining_branches() -> None:
    q = pg.select_expr(pg.lit(1))
    compiled = _exec_we.compile_for_write(q, None)

    def _ok_handler(stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = getattr(s, "sql", "")
            if any(
                k in sql
                for k in (
                    "BEGIN",
                    "COMMIT",
                    "ROLLBACK",
                    "SAVEPOINT",
                    "RELEASE",
                    "CREATE",
                    "DELETE",
                    "pg_proc",
                )
            ):
                out.append(_empty_res(rows_affected=0))
            elif "json" in sql:
                out.append(_text_res("[]"))
            elif "dormitory" in sql and "SELECT" in sql:
                out.append(_res((_col("dormitory_id", 23, 1),), [(1,)], rows_affected=1))
            else:
                out.append(_int4_res(1, rows_affected=1))
        return out

    eng = _FakeEngine(lambda: _FakeConn(_ok_handler))
    tx = _exec_tx.Transaction(
        eng,
        _FakeConn(_ok_handler),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    assert tx.compile(q).sql == tx._compile(q).sql
    assert await tx.scalar_or_none(q) == 1
    got_dorm = await tx.get(Dormitory, 1)
    assert got_dorm is not None
    assert got_dorm.dormitory_id == 1
    assert await tx.json(q) == b"[]"
    assert await tx.json(q, mode=JsonMode.CLIENT) == b'[{"x":1}]'
    assert await tx.json(q, mode=JsonMode.SERVER) == b"[]"
    with pytest.raises(TypeError, match="JsonMode"):
        await tx.json(q, mode="bad")  # ty: ignore[invalid-argument-type]
    # tx.attach_partition when already begun
    bounds = PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1))
    assert "ATTACH PARTITION" in await tx.attach_partition(Dormitory, "p2", bounds=bounds)

    # tx.copy_in PgWireError path
    c_cp_err = _FakeConn(copy_handler=lambda *_a: (_ for _ in ()).throw(_wire_err("23505", "dup")))
    tx_cp_err = _exec_tx.Transaction(
        eng, c_cp_err, options=TxOptions(), search_path=None, pool_mode=PoolMode.DIRECT
    )
    with pytest.raises(PostgresError):
        await tx_cp_err.copy_in(Region, [{"code": "EU", "name": "Europe"}])

    # _read_tx.py:203-206 CancelledError under SQL-cov + _read_pipeline probed branches
    with _sql_cov.SqlCoverageRecorder():
        tx_cancel = _exec_tx.Transaction(
            eng,
            _FakeConn(
                lambda stmts: (
                    [_empty_res() for _ in stmts]
                    if any("pg_proc" in getattr(s, "sql", "") for s in stmts)
                    else (_ for _ in ()).throw(asyncio.CancelledError())
                )
            ),
            options=TxOptions(),
            search_path=None,
            pool_mode=PoolMode.DIRECT,
        )
        with pytest.raises(asyncio.CancelledError):
            await tx_cancel.all(q)
        assert tx_cancel._aborted is True

        # _read_pipeline probed branches (tx._begun=True, do_commit=False, empty temps)
        async with tx.pipeline(commit=False) as pipe_p:
            h_p = pipe_p.add(q)
        assert h_p.one() == (1,)

        async with _exec_rp.ReadPipeline(eng, search_path=None, pool_mode=PoolMode.DIRECT) as rp_p:
            h_s = rp_p.add(q)
        assert h_s.one() == (1,)

        async with _exec_rp.ReadPipeline(eng, search_path=None, pool_mode=PoolMode.DIRECT) as rp_t:
            rp_t._standalone_temps.add("pg_temp.t_cov")
            h_st = rp_t.add(q)
        assert h_st.one() == (1,)

        # _stream.py:195-201 pre_flushes + second flush call -> engine.record_flush
        async def _fake_stream_1(
            *_args: object,
            on_flush: Callable[[_prim.BatchFlushSummary], None] | None = None,
            **_kwargs: object,
        ) -> AsyncGenerator[tuple[tuple[_prim.ColumnDesc, ...], list[object]]]:
            if on_flush is not None:
                on_flush(
                    _prim.BatchFlushSummary(
                        sync_count=1,
                        wall_us=1,
                        statements=(_prim.ExecutedStmtInfo(sql="SELECT 1"),),
                    )
                )
            yield (_col("x", 23, 1),), [(1,)]

        async def _fake_stream_2(
            *_args: object, **_kwargs: object
        ) -> AsyncGenerator[tuple[tuple[_prim.ColumnDesc, ...], list[object]]]:
            yield (_col("x", 23, 1),), [(2,)]

        orig_sb = _exec_st.stream_query_batches
        _exec_st.stream_query_batches = _fake_stream_1
        try:
            out_st = [
                b
                async for b in _exec_st.stream_from_tx(
                    _FakeConn(_ok_handler),
                    eng,
                    q,
                    compiled,
                    batch_size=1,
                    begin_prefix=[_prim.WireStmt(sql="BEGIN", cacheable=False, silent=True)],
                    local_settings=(),
                    on_done=lambda: None,
                )
            ]
            assert out_st == [[(1,)]]

            _exec_st.stream_query_batches = _fake_stream_2
            out_st2 = [
                b
                async for b in _exec_st.stream_from_tx(
                    _FakeConn(_ok_handler),
                    eng,
                    q,
                    compiled,
                    batch_size=1,
                    begin_prefix=[],
                    local_settings=(),
                    on_done=lambda: None,
                )
            ]
            assert out_st2 == [[(2,)]]
        finally:
            _exec_st.stream_query_batches = orig_sb

        # _keyed_fixpoint: invalid max_rounds, non-convergence, SQL-cov active rounds
        with pytest.raises(QueryBuildError, match="max_rounds"):
            await tx.iterate_keyed(
                RoomAssignment,
                step=lambda t: pg.delete(t).where(t.room_assignment_id == 0),
                max_rounds=0,
            )

        plan_nc = _exec_kf.KeyedFixpointPlan(
            state_table=RoomAssignment,
            ddl=(),
            reset_stmt=None,
            seed_stmt=None,
            step_stmts=(pg.select_expr(pg.lit(1)),),
            tracked_indices=(0,),
        )
        with pytest.raises(QueryBuildError, match="did not converge"):
            await _exec_kf._run_keyed_rounds(tx, RoomAssignment, plan_nc, max_rounds=1)

    # _stream.py:123->125 (exception before inner assigned) & 125->exit (del_state already cleared)
    def _fail_probe(_stmts: list[object]) -> list[object]:
        raise RuntimeError("pre-inner fail")

    eng_sf = _FakeEngine(lambda: _FakeConn(_fail_probe))
    q_br = pg.select(Dormitory).where(Dormitory.name == "A")
    c_br = _exec_we.compile_for_write(q_br, None)
    with _sql_cov.SqlCoverageRecorder():
        rs_fail = _exec_st.stream_from_pool(eng_sf, q_br, c_br, batch_size=5)
        with pytest.raises(RuntimeError, match="pre-inner fail"):
            await rs_fail.__anext__()

    # _read_tx.py:428 ReadTransaction.pipeline(commit=True) + _tx.py:324 warm stage
    _rtx_mod = importlib.import_module("pgdorm.runtime._exec._read_tx")
    async with tx.savepoint():
        with pytest.raises(RuntimeError, match="active savepoint"):
            _rtx_mod.ReadTransaction.pipeline(tx, commit=True)

    # _tx.py:324 warm-wave tx.stage() when temp table already initialized in tx
    await tx.stage(StageRegionDepthSession, [StageRegionDepthSession(region_id=1, depth=0)])
    await tx.stage(StageRegionDepthSession, [StageRegionDepthSession(region_id=2, depth=1)])

    # _keyed_fixpoint: run_iterate_keyed full path (DROP + DELETE_ROWS + seed + reset + seed=None)
    tx_kf = _exec_tx.Transaction(
        eng,
        _FakeConn(_ok_handler),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    res_kf1 = await tx_kf.iterate_keyed(
        StageRegionDepth,
        seed=pg.select(StageRegionDepth),
        step=lambda t: pg.delete(t).where(t.region_id == 0),
        max_rounds=2,
    )
    assert res_kf1.rounds == 1
    res_kf2 = await tx_kf.iterate_keyed(
        StageRegionDepthSession,
        seed=pg.select(StageRegionDepthSession),
        step=lambda t: pg.delete(t).where(t.region_id == 0),
        max_rounds=2,
    )
    assert res_kf2.rounds == 1
    res_kf3 = await tx_kf.iterate_keyed(
        StageRegionDepthSession,
        seed=pg.select(StageRegionDepthSession),
        step=lambda t: pg.delete(t).where(t.region_id == 0),
        max_rounds=2,
    )
    assert res_kf3.rounds == 1
    res_kf4 = await tx_kf.iterate_keyed(
        StageRegionDepthSession,
        seed=None,
        step=lambda t: pg.delete(t).where(t.region_id == 0),
        max_rounds=2,
    )
    assert res_kf4.rounds == 1
    with _sql_cov.SqlCoverageRecorder():
        res_kf5 = await tx_kf.iterate_keyed(
            StageRegionDepthSession,
            seed=None,
            step=lambda t: pg.delete(t).where(t.region_id == 0),
            max_rounds=2,
        )
        assert res_kf5.rounds == 1

    # _stream.py:125->exit: del_state cleared externally before generator exits normally
    async def _fake_pool_stream(
        *_args: object, **_kwargs: object
    ) -> AsyncGenerator[tuple[tuple[_prim.ColumnDesc, ...], list[object]]]:
        yield (_col("x", 23, 1),), [(1,)]

    eng_ok_st = _FakeEngine(_FakeConn)
    orig_sb2 = _exec_st.stream_query_batches
    _exec_st.stream_query_batches = _fake_pool_stream
    try:
        rs_ok = _exec_st.stream_from_pool(eng_ok_st, q, compiled, batch_size=1)
        first = await rs_ok.__anext__()
        assert first == [(1,)]
        assert rs_ok._on_del is not None
        rs_ok._on_del.clear()
        rest = [b async for b in rs_ok]
        assert rest == []
    finally:
        _exec_st.stream_query_batches = orig_sb2

    # _read_pipeline: in-tx flush with tx._begun=True (no SQL-cov) & standalone non-retryable error
    assert tx._begun is True
    async with tx.pipeline(commit=False) as pipe_warm:
        h_w = pipe_warm.add(q)
    assert h_w.one() == (1,)

    eng_p_err = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: (
                [_empty_res()]
                if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]
                else (_ for _ in ()).throw(_wire_err("42000", "bad pipe"))
            ),
            tx_status=b"E",
        )
    )
    with pytest.raises(PostgresError):
        async with _exec_rp.ReadPipeline(
            eng_p_err, search_path=None, pool_mode=PoolMode.DIRECT
        ) as rp_err:
            rp_err.add(q)


async def test_copy_in_text_format_fallback_custom_oid() -> None:
    doc_snippets = importlib.import_module("tests.unit.docs.test_doc_guide_snippets")
    seen_bin: list[bool] = []
    n_txt = await _exec_we.run_copy_in_on_conn(
        _FakeConn(
            copy_handler=lambda _sql, _oids, rows, binary: seen_bin.append(binary) or len(rows)
        ),
        _FakeEngine(),
        doc_snippets.DirectoryEntry,
        [{"email": "a@b.c", "wing_path": "north.wing"}],
        by_name=True,
    )
    assert n_txt == 1
    assert seen_bin == [False]


async def test_retry_optimistic_delete_and_pool_json_routing() -> None:
    from contextlib import asynccontextmanager
    from dataclasses import dataclass

    from tests.test_support.dorm import FrontDeskNote

    _exec_sp = importlib.import_module("pgdorm.runtime._exec._savepoint")
    tx_k = _exec_tx.Transaction(
        _FakeEngine(),
        _FakeConn(),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )

    @asynccontextmanager
    async def _noop_tx() -> Any:
        yield tx_k

    attempts = 0

    async def _flaky(_tx: object) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _prim.SerializationFailureError("retry me")
        return "ok"

    pol2 = pg.RetryPolicy(max_attempts=2, base_delay=0.0, max_delay=0.0)
    assert await _exec_sp.run_retry_transaction(_noop_tx, _flaky, retry=pol2) == "ok"
    assert attempts == 2

    fail_calls = 0

    async def _always_fail(_tx: object) -> str:
        nonlocal fail_calls
        fail_calls += 1
        raise _prim.SerializationFailureError("always")

    with pytest.raises(_prim.SerializationFailureError):
        await _exec_sp.run_retry_transaction(_noop_tx, _always_fail, retry=pol2)
    assert fail_calls == 2

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _NoteIdDto:
        front_desk_note_id: int

    note = FrontDeskNote(front_desk_note_id=1, dormitory_id=1, message="hi")
    object.__setattr__(note, "_pg_xmin", 9)
    tx_zero = _exec_tx.Transaction(
        _FakeEngine(),
        _FakeConn(lambda stmts: [_empty_res(rows_affected=0) for _ in stmts]),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(pg.OptimisticLockError):
        await tx_zero.delete(note)
    with pytest.raises(pg.OptimisticLockError):
        await tx_zero.delete(note, into=_NoteIdDto)

    tx_hit = _exec_tx.Transaction(
        _FakeEngine(),
        _FakeConn(
            lambda stmts: [
                _res((_col("front_desk_note_id", 20, 1),), [(1,)], rows_affected=1) for _ in stmts
            ]
        ),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    assert await tx_hit.delete(note) is True
    assert await tx_hit.delete(note, into=_NoteIdDto) == _NoteIdDto(front_desk_note_id=1)

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _CodeDto:
        code: str

    captured_cjson: list[bool] = []
    eng_cj = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: [
                captured_cjson.append(getattr(s, "client_json", False))
                or (
                    _res((_col("code", 25, 0),), [("EU",)], rows_affected=1)
                    if "UPDATE" in getattr(s, "sql", "")
                    else _empty_res()
                )
                for s in stmts
            ]
        )
    )
    upd_raw = (
        pg.update(Region).set(name="Europe").where(Region.region_id == 1).returning(Region.code)
    )
    out_raw = await _exec_we.run_atomic_single_dml(
        eng_cj,
        upd_raw,
        _exec_we.compile_for_write(upd_raw, None),
        allow_none=False,
        result_kind=JsonMode.CLIENT,
    )
    assert out_raw == b'{"code":"EU"}'
    assert any(captured_cjson)

    captured_cjson.clear()
    upd_dto = upd_raw.into(_CodeDto)
    out_dto = await _exec_we.run_atomic_single_dml(
        eng_cj,
        upd_dto,
        _exec_we.compile_for_write(upd_dto, None),
        allow_none=False,
        result_kind=JsonMode.CLIENT,
    )
    assert out_dto == b'{"code":"EU"}'
    assert not any(captured_cjson)
    _hyd = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    assert _hyd._get_dto_json_serializer(_CodeDto, single=False)([_CodeDto(code="EU")]) == (
        b'[{"code":"EU"}]'
    )

    pool_sqls: list[list[str]] = []
    eng_p = _FakeEngine(
        lambda: _FakeConn(
            lambda stmts: (
                pool_sqls.append([getattr(s, "sql", "") for s in stmts])
                or [
                    _res((_col("json", 114, 0),), [(b'{"code":"EU"}',)], rows_affected=1)
                    if "SELECT" in getattr(s, "sql", "") or "UPDATE" in getattr(s, "sql", "")
                    else _empty_res()
                    for s in stmts
                ]
            )
        )
    )
    p = pg.Pool._from_engine(eng_p, search_path=None, pool_mode=PoolMode.DIRECT)
    assert await p.json(pg.select(Region).columns(Region.code)) == b'{"code":"EU"}'
    pool_sqls.clear()
    assert await p.json_one(pg.select(Region).columns(Region.code)) == b'{"code":"EU"}'
    assert not any("BEGIN" in s for batch in pool_sqls for s in batch)
    upd_multi = (
        pg.update(Region).set(name="Europe").where(Region.name == "Old").returning(Region.code)
    )
    pool_sqls.clear()
    assert await p.json_one(upd_multi) == b'{"code":"EU"}'
    assert any("BEGIN" in s for batch in pool_sqls for s in batch)
