"""Zero-mock branch-completion tests for remaining runtime _exec/ and _pool/ paths."""

import asyncio
import importlib
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any, cast

import pytest

import pgdorm as pg
from cookbook_operational_doctor_and_types import DoorGateway
from pgdorm import TxOptions
from pgdorm.enums import JsonMode, OnCommit, PoolMode
from pgdorm.errors import (
    MultipleResultsError,
    OptimisticLockError,
    PostgresError,
    QueryBuildError,
    SchemaLintError,
)
from pgdorm.model import PartitionBounds, ResolvedUnique, TableInfo
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import ReadPool
from schema.core import StageRegionDepth, StageRegionDepthSession
from tests.test_support.dorm import Dormitory, FrontDeskNote, Region, Room, RoomAssignment
from tests.test_support.wire_stubs import (
    FakeConn,
    FakeEngine,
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
_exec_ext = importlib.import_module("pgdorm.runtime._exec._extensions")
_exec_hlp = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
_exec_kf = importlib.import_module("pgdorm.runtime._exec._keyed_fixpoint")
_exec_pipe = importlib.import_module("pgdorm.runtime._exec._pipeline")
_exec_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
_exec_rp = importlib.import_module("pgdorm.runtime._exec._read_pipeline")
_exec_sp = importlib.import_module("pgdorm.runtime._exec._savepoint")
_exec_st: Any = importlib.import_module("pgdorm.runtime._exec._stream")
_exec_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_exec_we = importlib.import_module("pgdorm.runtime._exec._write_executor")
_sql_cov = importlib.import_module("pgdorm.runtime._sql_cov")


def _rollback_or_raise(exc: Exception) -> Callable[[list[object]], list[Any]]:
    def _handler(stmts: list[object]) -> list[Any]:
        if [getattr(s, "sql", "") for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        raise exc

    return _handler


async def test_ddl_compile_wire_helpers_extensions_and_pipeline_branches() -> None:
    def _poison_on_ddl(stmts: list[object]) -> list[object]:
        if any("VACUUM" in getattr(s, "sql", "") for s in stmts):
            c_p.poisoned = True
        return [empty_res() for _ in stmts]

    c_p = FakeConn(_poison_on_ddl)
    eng_p = FakeEngine(lambda: c_p, pool_mode=PoolMode.TRANSACTION, search_path_sql="core")
    await _exec_cw.execute_standalone_ddl(
        eng_p, CompiledDdl(sql="VACUUM core.dormitory"), allow_tx_search_path=True
    )

    c_rb = FakeConn(raising_handler(RuntimeError("rb")), tx_status=b"E")
    await _exec_hlp.rollback_if_in_tx(c_rb)
    assert c_rb.poisoned is True

    with pytest.raises(SchemaLintError, match="Conflicting"):
        _exec_ext.merge_extension_specs(
            [pg.Extension("citext", schema="public"), pg.Extension("citext", schema="ext")], []
        )

    pipe = _exec_pipe.Pipeline(FakeEngine(), search_path=None, pool_mode=PoolMode.DIRECT)
    fake_del = type("_TmpDel", (), {"__pg_meta__": TableInfo(temp_mode=OnCommit.DELETE_ROWS)})
    pipe._record_stage_temp(fake_del, "pg_temp.tmp_del", create_ddl=True)  # ty: ignore[invalid-argument-type]
    assert "pg_temp.tmp_del" in pipe._standalone_temps

    gist_exc = _prim.pg_error_from_fields(
        _prim.PgErrorFields(
            sqlstate="42704",
            message='data type integer has no default operator class for access method "gist"',
        )
    )
    with pytest.raises(SchemaLintError, match="btree_gist"):
        _exec_ddl._raise_gist_hint_if_applicable(gist_exc)
    _exec_ddl._raise_gist_hint_if_applicable(
        _prim.pg_error_from_fields(_prim.PgErrorFields(sqlstate="42000", message="syntax"))
    )

    class _EmptyTTMeta(type):
        def __iter__(cls) -> Iterator[object]:
            return iter(())

    class _EmptyTT(metaclass=_EmptyTTMeta):
        __pg_schema__, __pg_table__ = None, "empty_tt"
        __pg_meta__ = TableInfo(table="empty_tt")

    assert _exec_ddl._build_type_table_seed_wire(cast(Any, _EmptyTT), search_path=None) is None

    eng_gist = FakeEngine(
        lambda: FakeConn(
            _rollback_or_raise(wire_err("42704", 'access method "gist"')), tx_status=b"E"
        )
    )
    with pytest.raises(PostgresError):
        await _exec_ddl._exec_tx_batch(eng_gist, [_prim.WireStmt(sql="CREATE TABLE x ()")])
    with pytest.raises(SchemaLintError, match="btree_gist"):
        await _exec_ddl.execute_create_all(eng_gist, [Dormitory])

    eng_other = FakeEngine(
        lambda: FakeConn(_rollback_or_raise(wire_err("42000", "other")), tx_status=b"E")
    )
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_create_all(eng_other, [Dormitory])

    for rp, rt, pat in ((-1, 1.0, "relpages"), (1, -1.0, "reltuples")):
        with pytest.raises(ValueError, match=pat):
            await _exec_ddl.execute_simulate_scale(eng_p, Dormitory, relpages=rp, reltuples=rt)

    detach_calls = 0

    def _detach(stmts: list[object]) -> list[object]:
        nonlocal detach_calls
        detach_calls += 1
        if detach_calls == 1:
            raise wire_err("55000", "partition has pending detach")
        return [empty_res() for _ in stmts]

    assert "FINALIZE" in await _exec_ddl.execute_detach_partition(
        FakeEngine(lambda: FakeConn(_detach)), Dormitory, "p1", concurrently=True
    )
    with pytest.raises(PostgresError):
        await _exec_ddl.execute_detach_partition(
            FakeEngine(lambda: FakeConn(raising_handler(wire_err("42P01", "no such table")))),
            Dormitory,
            "p1",
            concurrently=True,
        )


async def test_read_write_executor_and_pool_branches() -> None:
    q = pg.select_expr(pg.lit(1))
    compiled = _exec_we.compile_for_write(q, None)

    from pgdorm.query._internal import NestedIntoPlan, NestedIntoTarget

    carrier = NestedIntoTarget(
        plan=NestedIntoPlan(
            model_cls=tuple,
            is_table=False,
            optional=False,
            presence_indices=(),
            scalars=(),
            children=(),
        )
    )
    assert _exec_re.hydrate_result(empty_res(), cast(Any, carrier)) == []
    with pytest.raises(MultipleResultsError):
        _exec_re.require_cardinality(
            2,
            allow_none=False,
            ctx=_exec_re.resolve_query_error_context(q, compiled=compiled),
        )
    with pytest.raises(TypeError, match="JsonMode"):
        await _exec_re.run_pool_json(FakeEngine(), q, compiled, mode="bad")  # ty: ignore[invalid-argument-type]
    assert _exec_re._read_first_json_cell(empty_res()) is None
    two = make_res((make_col("j", 114, 0),), [b"{}", b"{}"], rows_affected=2)
    with pytest.raises(MultipleResultsError):
        _exec_re._extract_server_json(two, single=True, allow_none=False, compiled=compiled)
    assert (
        _exec_re._extract_server_json(
            empty_res(), single=False, allow_none=False, compiled=compiled
        )
        == b"[]"
    )

    eng_srv = FakeEngine(
        lambda: FakeConn(
            lambda stmts: [
                text_res("[]") if "json" in getattr(s, "sql", "") else empty_res() for s in stmts
            ]
        )
    )
    assert await _exec_re.run_pool_json(eng_srv, q, compiled, mode=JsonMode.SERVER) == b"[]"

    eng_tx_err = FakeEngine(
        lambda: FakeConn(_rollback_or_raise(wire_err("42000", "bad")), tx_status=b"E"),
        pool_mode=PoolMode.TRANSACTION,
        search_path_sql="core",
    )
    with pytest.raises(PostgresError):
        await _exec_cw.execute_standalone_compiled(
            eng_tx_err, _exec_we.compile_for_write(pg.select(Dormitory).timeout(50), None)
        )

    with _sql_cov.SqlCoverageRecorder():
        tries = 0

        def _cov_retry(stmts: list[object]) -> list[object]:
            nonlocal tries
            sqls = [getattr(s, "sql", "") for s in stmts]
            if any("pg_proc" in s for s in sqls) or sqls == ["ROLLBACK"]:
                return [empty_res() for _ in stmts]
            tries += 1
            raise wire_err("0A000", "stale") if tries == 1 else wire_err("42000", "fatal")

        eng_cov = FakeEngine(lambda: FakeConn(_cov_retry, tx_status=b"E"))
        with pytest.raises(PostgresError):
            await _exec_re.run_pool_query(eng_cov, q, compiled)
        assert tries >= 2
        assert await _exec_re.run_pool_json(eng_srv, q, compiled, mode=JsonMode.SERVER) == b"[]"
        with pytest.raises(PostgresError):
            await _exec_re.run_pool_json(eng_cov, q, compiled, mode=JsonMode.SERVER)

    class _BadAnd:
        op, items = "AND", "not_a_tuple"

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
    assert (
        len(
            _exec_we._extract_raw_where_preds(
                pg.update(Dormitory).set(name="A").where(Dormitory.dormitory_id == 1)
            )
        )
        == 1
    )
    assert _exec_we._extract_raw_where_preds(pg.select(Dormitory)) == ()
    exec_helpers = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
    assert exec_helpers._table_name_of(pg.select(Dormitory.alias("d"))) == "dormitory"
    assert (
        _exec_we._is_single_pk_predicate(
            pg.update(Dormitory).set(name="A").where(Dormitory.dormitory_id > 1), Dormitory
        )
        is False
    )
    cte_q = pg.cte("c", pg.select(Dormitory))
    assert _exec_we._is_multi_row_capable_dml(pg.with_(cte_q, query=pg.select(cte_q))) is False
    assert (
        _exec_we._is_multi_row_capable_dml(
            pg.update(Room).set(number="1").from_(Dormitory).where(Room.room_id == 1)
        )
        is True
    )

    eng_idle_err = FakeEngine(
        lambda: FakeConn(
            raising_handler(wire_err("23505", "dup")),
            tx_status=b"I",
            copy_handler=lambda *_a: (_ for _ in ()).throw(wire_err("23505", "dup")),
        )
    )
    with pytest.raises(PostgresError):
        await _exec_we.run_atomic_single_dml(eng_idle_err, q, compiled, allow_none=False)
    with pytest.raises(PostgresError):
        await _exec_we.run_copy_in_standalone(eng_idle_err, Region, [{"code": "A", "name": "B"}])

    seen_fmts: list[bool] = []
    c_cp = FakeConn(copy_handler=lambda _s, _o, rows, binary: seen_fmts.append(binary) or len(rows))
    assert (
        await _exec_we.run_copy_in_on_conn(
            c_cp, FakeEngine(), Region, [{"code": "EU", "name": "Europe"}]
        )
        == 1
    )
    assert seen_fmts[-1] is True
    assert (
        await _exec_we.run_copy_in_on_conn(
            c_cp, FakeEngine(), DoorGateway, [{"mac_address": "aa:bb:cc:dd:ee:ff"}], by_name=True
        )
        == 1
    )

    def _rp_res(s: object) -> object:
        sql = getattr(s, "sql", "")
        if "json_agg" in sql:
            return text_res('[{"x":3}]')
        return text_res('{"x":3}') if "row_to_json" in sql else int4_res(3)

    rpool = ReadPool._from_engine(
        FakeEngine(lambda: FakeConn(lambda stmts: [_rp_res(s) for s in stmts])),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        owns_pool=False,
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

    def _ok(stmts: list[object]) -> list[object]:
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
                out.append(empty_res())
            elif "json" in sql:
                out.append(text_res("[]"))
            elif "dormitory" in sql and "SELECT" in sql:
                out.append(make_res((make_col("dormitory_id", 23, 1),), [(1,)], rows_affected=1))
            else:
                out.append(int4_res(1))
        return out

    eng = FakeEngine(lambda: FakeConn(_ok))
    tx = _exec_tx.Transaction(
        eng, FakeConn(_ok), options=TxOptions(), search_path=None, pool_mode=PoolMode.DIRECT
    )
    assert tx.compile(q).sql == tx._compile(q).sql
    assert await tx.scalar_or_none(q) == 1
    got = await tx.get(Dormitory, 1)
    assert got is not None
    assert got.dormitory_id == 1
    assert await tx.json(q) == b"[]"
    assert await tx.json(q, mode=JsonMode.CLIENT) == b'[{"x":1}]'
    assert await tx.json(q, mode=JsonMode.SERVER) == b"[]"
    with pytest.raises(TypeError, match="JsonMode"):
        await tx.json(q, mode="bad")  # ty: ignore[invalid-argument-type]
    assert "ATTACH PARTITION" in await tx.attach_partition(
        Dormitory, "p2", bounds=PartitionBounds.range(date(2026, 1, 1), date(2026, 2, 1))
    )

    tx_cp_err = _exec_tx.Transaction(
        eng,
        FakeConn(copy_handler=lambda *_a: (_ for _ in ()).throw(wire_err("23505", "dup"))),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(PostgresError):
        await tx_cp_err.copy_in(Region, [{"code": "EU", "name": "Europe"}])

    with _sql_cov.SqlCoverageRecorder():
        tx_cancel = _exec_tx.Transaction(
            eng,
            FakeConn(
                lambda stmts: (
                    [empty_res() for _ in stmts]
                    if any("pg_proc" in getattr(s, "sql", "") for s in stmts)
                    else raising_handler(asyncio.CancelledError())(stmts)
                )
            ),
            options=TxOptions(),
            search_path=None,
            pool_mode=PoolMode.DIRECT,
        )
        with pytest.raises(asyncio.CancelledError):
            await tx_cancel.all(q)
        assert tx_cancel._aborted is True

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

        async def _fake_stream_1(
            *_args: object, on_flush: Callable[[Any], None] | None = None, **_kwargs: object
        ) -> AsyncGenerator[tuple[tuple[Any, ...], list[object]]]:
            if on_flush is not None:
                on_flush(
                    _prim.BatchFlushSummary(
                        sync_count=1,
                        wall_us=1,
                        statements=(_prim.ExecutedStmtInfo(sql="SELECT 1"),),
                    )
                )
            yield (make_col("x", 23, 1),), [(1,)]

        async def _fake_stream_2(
            *_args: object, **_kwargs: object
        ) -> AsyncGenerator[tuple[tuple[Any, ...], list[object]]]:
            yield (make_col("x", 23, 1),), [(2,)]

        orig_sb = _exec_st.stream_query_batches
        _exec_st.stream_query_batches = _fake_stream_1
        try:
            assert [
                b
                async for b in _exec_st.stream_from_tx(
                    FakeConn(_ok),
                    eng,
                    q,
                    compiled,
                    batch_size=1,
                    begin_prefix=[_prim.WireStmt(sql="BEGIN", cacheable=False, silent=True)],
                    local_settings=(),
                    on_done=lambda: None,
                )
            ] == [[(1,)]]
            _exec_st.stream_query_batches = _fake_stream_2
            assert [
                b
                async for b in _exec_st.stream_from_tx(
                    FakeConn(_ok),
                    eng,
                    q,
                    compiled,
                    batch_size=1,
                    begin_prefix=[],
                    local_settings=(),
                    on_done=lambda: None,
                )
            ] == [[(2,)]]
        finally:
            _exec_st.stream_query_batches = orig_sb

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

    q_br = pg.select(Dormitory).where(Dormitory.name == "A")
    with _sql_cov.SqlCoverageRecorder():
        rs_fail = _exec_st.stream_from_pool(
            FakeEngine(lambda: FakeConn(raising_handler(RuntimeError("pre-inner fail")))),
            q_br,
            _exec_we.compile_for_write(q_br, None),
            batch_size=5,
        )
        with pytest.raises(RuntimeError, match="pre-inner fail"):
            await rs_fail.__anext__()

    _rtx_mod = importlib.import_module("pgdorm.runtime._exec._read_tx")
    async with tx.savepoint():
        with pytest.raises(RuntimeError, match="active savepoint"):
            _rtx_mod.ReadTransaction.pipeline(tx, commit=True)

    await tx.stage(StageRegionDepthSession, [StageRegionDepthSession(region_id=1, depth=0)])
    await tx.stage(StageRegionDepthSession, [StageRegionDepthSession(region_id=2, depth=1)])

    tx_kf = _exec_tx.Transaction(
        eng, FakeConn(_ok), options=TxOptions(), search_path=None, pool_mode=PoolMode.DIRECT
    )
    for tbl, seed in (
        (StageRegionDepth, pg.select(StageRegionDepth)),
        (StageRegionDepthSession, pg.select(StageRegionDepthSession)),
        (StageRegionDepthSession, pg.select(StageRegionDepthSession)),
        (StageRegionDepthSession, None),
    ):
        assert (
            await tx_kf.iterate_keyed(
                tbl, seed=seed, step=lambda t: pg.delete(t).where(t.region_id == 0), max_rounds=2
            )
        ).rounds == 1
    with _sql_cov.SqlCoverageRecorder():
        assert (
            await tx_kf.iterate_keyed(
                StageRegionDepthSession,
                seed=None,
                step=lambda t: pg.delete(t).where(t.region_id == 0),
                max_rounds=2,
            )
        ).rounds == 1

    async def _fake_pool_stream(
        *_args: object, **_kwargs: object
    ) -> AsyncGenerator[tuple[tuple[Any, ...], list[object]]]:
        yield (make_col("x", 23, 1),), [(1,)]

    orig_sb2 = _exec_st.stream_query_batches
    _exec_st.stream_query_batches = _fake_pool_stream
    try:
        rs_ok = _exec_st.stream_from_pool(FakeEngine(FakeConn), q, compiled, batch_size=1)
        assert await rs_ok.__anext__() == [(1,)]
        assert rs_ok._on_del is not None
        rs_ok._on_del.clear()
        assert [b async for b in rs_ok] == []
    finally:
        _exec_st.stream_query_batches = orig_sb2

    # Cancellation during inner.aclose() still poisons and releases pool/tx streams.
    async def _cancel_on_close_stream(
        *_args: object, **_kwargs: object
    ) -> AsyncGenerator[tuple[tuple[Any, ...], list[object]]]:
        try:
            yield (make_col("x", 23, 1),), [(1,)]
        finally:
            raise asyncio.CancelledError

    orig_sb3 = _exec_st.stream_query_batches
    _exec_st.stream_query_batches = _cancel_on_close_stream
    try:
        pool_conn = FakeConn(_ok)
        pool_eng = FakeEngine(lambda: pool_conn)
        rs_cancel = _exec_st.stream_from_pool(pool_eng, q, compiled, batch_size=1)
        assert await rs_cancel.__anext__() == [(1,)]
        with pytest.raises(asyncio.CancelledError):
            await rs_cancel.aclose()
        assert pool_conn.poisoned is True
        assert pool_eng.released == [pool_conn]

        tx_conn = FakeConn(_ok)
        tx_done: list[bool] = []
        tx_gen = _exec_st.stream_from_tx(
            tx_conn,
            eng,
            q,
            compiled,
            batch_size=1,
            begin_prefix=[],
            local_settings=(),
            on_done=lambda: tx_done.append(True),
        )
        assert await tx_gen.__anext__() == [(1,)]
        with pytest.raises(asyncio.CancelledError):
            await tx_gen.aclose()
        assert tx_conn.poisoned is True
        assert tx_done == [True]
    finally:
        _exec_st.stream_query_batches = orig_sb3

    async with tx.pipeline(commit=False) as pipe_warm:
        h_w = pipe_warm.add(q)
    assert h_w.one() == (1,)

    with pytest.raises(PostgresError):
        async with _exec_rp.ReadPipeline(
            FakeEngine(
                lambda: FakeConn(_rollback_or_raise(wire_err("42000", "bad pipe")), tx_status=b"E")
            ),
            search_path=None,
            pool_mode=PoolMode.DIRECT,
        ) as rp_err:
            rp_err.add(q)


async def test_copy_in_text_format_fallback_custom_oid() -> None:
    doc_snippets = importlib.import_module("tests.unit.docs.test_doc_guide_snippets")
    seen_bin: list[bool] = []
    n_txt = await _exec_we.run_copy_in_on_conn(
        FakeConn(copy_handler=lambda _s, _o, rows, binary: seen_bin.append(binary) or len(rows)),
        FakeEngine(),
        doc_snippets.DirectoryEntry,
        [{"email": "a@b.c", "wing_path": "north.wing"}],
        by_name=True,
    )
    assert (n_txt, seen_bin) == (1, [False])


async def test_retry_optimistic_delete_and_pool_json_routing() -> None:
    tx_k = _exec_tx.Transaction(
        FakeEngine(), FakeConn(), options=TxOptions(), search_path=None, pool_mode=PoolMode.DIRECT
    )

    @asynccontextmanager
    async def _noop_tx() -> Any:
        yield tx_k

    pol2 = pg.RetryPolicy(max_attempts=2, base_delay=0.0, max_delay=0.0)
    attempts = 0

    async def _flaky(_tx: object) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _prim.SerializationFailureError("retry me")
        return "ok"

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
        FakeEngine(),
        FakeConn(lambda stmts: [empty_res() for _ in stmts]),
        options=TxOptions(),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(OptimisticLockError):
        await tx_zero.delete(note)
    with pytest.raises(OptimisticLockError):
        await tx_zero.delete(note, into=_NoteIdDto)

    tx_hit = _exec_tx.Transaction(
        FakeEngine(),
        FakeConn(
            lambda stmts: [
                make_res((make_col("front_desk_note_id", 20, 1),), [(1,)], rows_affected=1)
                for _ in stmts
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

    captured_cj: list[bool] = []
    eng_cj = FakeEngine(
        lambda: FakeConn(
            lambda stmts: [
                captured_cj.append(getattr(s, "client_json", False))
                or (
                    make_res((make_col("code", 25, 0),), [("EU",)], rows_affected=1)
                    if "UPDATE" in getattr(s, "sql", "")
                    else empty_res()
                )
                for s in stmts
            ]
        )
    )
    upd_raw = (
        pg.update(Region).set(name="Europe").where(Region.region_id == 1).returning(Region.code)
    )
    assert (
        await _exec_we.run_atomic_single_dml(
            eng_cj,
            upd_raw,
            _exec_we.compile_for_write(upd_raw, None),
            allow_none=False,
            result_kind=JsonMode.CLIENT,
        )
        == b'{"code":"EU"}'
    )
    assert any(captured_cj)
    captured_cj.clear()
    upd_dto = upd_raw.into(_CodeDto)
    assert (
        await _exec_we.run_atomic_single_dml(
            eng_cj,
            upd_dto,
            _exec_we.compile_for_write(upd_dto, None),
            allow_none=False,
            result_kind=JsonMode.CLIENT,
        )
        == b'{"code":"EU"}'
    )
    assert not any(captured_cj)
    _hyd = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    assert (
        _hyd._get_dto_json_serializer(_CodeDto, single=False)([_CodeDto(code="EU")])
        == b'[{"code":"EU"}]'
    )

    pool_sqls: list[list[str]] = []
    eng_p = FakeEngine(
        lambda: FakeConn(
            lambda stmts: (
                pool_sqls.append([getattr(s, "sql", "") for s in stmts])
                or [
                    make_res((make_col("json", 114, 0),), [(b'{"code":"EU"}',)], rows_affected=1)
                    if "SELECT" in getattr(s, "sql", "") or "UPDATE" in getattr(s, "sql", "")
                    else empty_res()
                    for s in stmts
                ]
            )
        )
    )
    p = pg.Pool._from_engine(eng_p, search_path=None, pool_mode=PoolMode.DIRECT)
    assert await p.json(pg.select(Region).columns(Region.code)) == b'{"code":"EU"}'
    pool_sqls.clear()
    assert await p.json_one(pg.select(Region).columns(Region.code)) == b'{"code":"EU"}'
    assert not any("BEGIN" in s for b in pool_sqls for s in b)
    pool_sqls.clear()
    assert (
        await p.json_one(
            pg.update(Region).set(name="Europe").where(Region.name == "Old").returning(Region.code)
        )
        == b'{"code":"EU"}'
    )
    assert any("BEGIN" in s for b in pool_sqls for s in b)
