"""Unit tests for opt-in per-statement pipeline timing and transaction telemetry correlation."""

import importlib
from typing import Self

import pytest

import pgdorm as pgd
import pgdorm.typing as pgt
from tests.test_support.wire_stubs import FakeConn, FakeEngine, empty_res, int4_res, make_pool

pytestmark = pytest.mark.unit


class _TimingHook:
    def __init__(self, *, per_statement_timing: bool) -> None:
        self.per_statement_timing = per_statement_timing
        self.events: list[pgt.WireFlushInfo] = []

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        self.events.append(event)


def test_compute_stmt_wall_us_isolates_slow_middle_statement() -> None:
    dt = importlib.import_module("pgdorm.runtime._primitives._driver_timing")
    c1, c2, c3, c4 = object(), object(), object(), object()
    t0 = 1_000_000_000
    arrivals = {
        id(c1): t0 + 130_000,  # 0.13 ms
        id(c2): t0 + 301_240_000,  # +301.11 ms (slow!)
        id(c3): t0 + 301_250_000,  # +0.01 ms
        id(c4): t0 + 301_280_000,  # +0.03 ms
    }
    deltas = dt.compute_stmt_wall_us(t0, [c1, c2, c3, c4], arrivals, total_wall_us=301_300)
    assert deltas == (130, 301_110, 10, 30)
    assert deltas.index(max(d for d in deltas if d is not None)) == 1
    assert dt.compute_stmt_wall_us(t0, [], {}, total_wall_us=10) == ()
    assert dt.compute_stmt_wall_us(t0, [c1], {}, total_wall_us=42) == (42,)


async def test_per_statement_timing_is_opt_in_on_hook_and_trace() -> None:
    pool = make_pool(FakeEngine(FakeConn))
    assert pool._engine.wants_per_stmt_timing() is False

    hook_off = _TimingHook(per_statement_timing=False)
    pool.set_telemetry(hook_off)
    assert pool._engine.wants_per_stmt_timing() is False

    async with pool.trace():
        assert pool._engine.wants_per_stmt_timing() is False

    async with pool.trace(per_statement_timing=True):
        assert pool._engine.wants_per_stmt_timing() is True
    assert pool._engine.wants_per_stmt_timing() is False

    hook_on = _TimingHook(per_statement_timing=True)
    pool.set_telemetry(hook_on)
    assert pool._engine.wants_per_stmt_timing() is True
    pool.set_telemetry(None)
    assert pool._engine.wants_per_stmt_timing() is False


async def test_wire_flush_tx_id_and_retry_attempt_grouping() -> None:
    prim = importlib.import_module("pgdorm.runtime._primitives")
    call_no = 0

    def _handler(stmts: list[object]) -> list[object]:
        return [int4_res(1) if "SELECT" in getattr(s, "sql", "") else empty_res() for s in stmts]

    pool = make_pool(FakeEngine(lambda: FakeConn(handler=_handler)))
    hook = _TimingHook(per_statement_timing=False)
    pool.set_telemetry(hook)

    # 1. Standalone query has tx_id=None, attempt=None
    await pool.scalar(pgd.select_expr(pgd.lit(1)))
    assert len(hook.events) == 1
    assert hook.events[0].tx_id is None
    assert hook.events[0].attempt is None

    # 2. Plain transaction assigns one unique tx_id across all flushes; nested pool call stays None
    hook.events.clear()
    async with pool.transaction() as tx:
        await tx.scalar(pgd.select_expr(pgd.lit(1)))
        await pool.scalar(pgd.select_expr(pgd.lit(2)))
        await tx.scalar(pgd.select_expr(pgd.lit(3)))
    tx_events = [e for e in hook.events if e.tx_id is not None]
    standalone_events = [e for e in hook.events if e.tx_id is None]
    assert len(standalone_events) == 1
    assert len(tx_events) >= 2
    assert len({e.tx_id for e in tx_events}) == 1
    assert all(e.attempt is None for e in tx_events)
    plain_tx_id = tx_events[0].tx_id

    # 3. retry_transaction shares ONE tx_id across all attempts and increments attempt=1, 2
    hook.events.clear()

    async def _flaky(tx: pgd.Transaction) -> int:
        nonlocal call_no
        call_no += 1
        await tx.scalar(pgd.select_expr(pgd.lit(call_no)))
        if call_no == 1:
            raise pgd.errors.SerializationFailureError(
                "could not serialize",
                fields=prim.PgErrorFields(sqlstate="40001", message="could not serialize"),
            )
        return 99

    res = await pool.retry_transaction(
        _flaky, retry=pgd.RetryPolicy(max_attempts=3, base_delay=0.0)
    )
    assert res == 99
    retry_tx_ids = {e.tx_id for e in hook.events}
    assert len(retry_tx_ids) == 1
    retry_tx_id = next(iter(retry_tx_ids))
    assert retry_tx_id is not None
    assert retry_tx_id != plain_tx_id
    attempts_seen = {e.attempt for e in hook.events}
    assert attempts_seen == {1, 2}


async def test_runtime_edge_branches_timing_defer_ddl_rbac_and_row_program(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from collections.abc import AsyncGenerator
    from contextlib import asynccontextmanager
    from dataclasses import dataclass
    from types import SimpleNamespace
    from typing import Any

    from tests.test_support.dorm import DoorEvent, Dormitory, Region, Room
    from tests.test_support.model_schema_fixtures import PartCaLog

    cw: Any = importlib.import_module("pgdorm.runtime._exec._compile_wire")
    ddl_ops: Any = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
    pp: Any = importlib.import_module("pgdorm.runtime._exec._probe_pipeline")
    rbac: Any = importlib.import_module("pgdorm.runtime._exec._rbac_bootstrap")
    sp: Any = importlib.import_module("pgdorm.runtime._exec._savepoint")
    dt: Any = importlib.import_module("pgdorm.runtime._primitives._driver_timing")
    dc: Any = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
    opt: Any = importlib.import_module("pgdorm.runtime._primitives._options")
    ptp: Any = importlib.import_module("pgdorm.runtime._primitives._pg_text_parse")
    rp: Any = importlib.import_module("pgdorm.runtime._primitives._row_program")
    err_mod: Any = importlib.import_module("pgdorm.runtime._primitives._errors")
    wire_types: Any = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    # 1. make_set_constraints_stmt(()) -> []
    assert cw.make_set_constraints_stmt(()) == []

    # 2. _resolve_drop_partition_target accepts a Table subclass
    ps, pt, cs, ct = ddl_ops._resolve_drop_partition_target(DoorEvent, PartCaLog)
    assert (ps, pt, ct) == ("security", "door_event", PartCaLog.__pg_meta__.table)
    assert cs

    # 3. _probe_pipeline early return when prepare_query_probe returns pending=None
    monkeypatch.setattr(pp, "lookup_safe_functions", lambda *_a, **_kw: _async_val(frozenset()))
    monkeypatch.setattr(pp, "prepare_query_probe", lambda *_a, **_kw: (None, None))
    await pp.run_stream_probe_before_portal(
        object(), object(), pgd.select(Region), pgd.compile(pgd.select(Region)), in_tx=False
    )

    # 4. _rbac_bootstrap retries XX000 "tuple concurrently updated"
    ddl_calls = 0

    async def _flaky_ddl(_eng: object, _ddl: object) -> None:
        nonlocal ddl_calls
        ddl_calls += 1
        if ddl_calls == 1:
            raise pgd.errors.PostgresError(
                "tuple concurrently updated",
                fields=err_mod.PgErrorFields(
                    sqlstate="XX000", message="tuple concurrently updated"
                ),
            )

    monkeypatch.setattr(rbac, "execute_standalone_ddl", _flaky_ddl)
    res_ddl = await rbac._exec_ddl_if_absent(object(), SimpleNamespace(sql="CREATE ROLE r_cov"))
    assert res_ddl is True
    assert ddl_calls == 2

    # 5. _savepoint finally resets retry_tx_ctx when tx_factory raises before yielding
    @asynccontextmanager
    async def _boom_factory() -> AsyncGenerator[object]:
        raise RuntimeError("connect failed")
        yield  # pragma: no cover

    with pytest.raises(RuntimeError, match="connect failed"):
        await sp.run_retry_transaction(_boom_factory, lambda _tx: _async_val(1))

    # 6. _driver_timing: missing cursor arrival -> None; dirty_stream_mode + cancel -> on_poison
    c1, c2 = object(), object()
    assert dt.compute_stmt_wall_us(1000, [c1, c2], {id(c1): 2000}, total_wall_us=5) == (1, None)

    poisoned: list[bool] = []
    canceled: list[bool] = []

    class _FakePsyPipe:
        def __init__(self, *, trigger_process: bool = False) -> None:
            self.command_queue: list[object] = []
            self._trigger_process = trigger_process

        def _process_results(self, _q: object, _r: object) -> None:
            return None

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_a: object) -> None:
            if self._trigger_process:
                self._process_results(None, [])
                self._process_results((object(),), [])

    class _FakePsyCur:
        def __init__(self, fail: bool) -> None:
            self._fail = fail

        async def execute(self, *_a: object, **_kw: object) -> None:
            if self._fail:
                raise asyncio.CancelledError

    class _FakePsyConn:
        pgconn = SimpleNamespace(send_flush_request=lambda: None)

        def __init__(self, *, fail_after: int = 1, trigger_process: bool = False) -> None:
            self._calls = 0
            self._fail_after = fail_after
            self._trigger_process = trigger_process

        def pipeline(self) -> _FakePsyPipe:
            return _FakePsyPipe(trigger_process=self._trigger_process)

        def cursor(self, **_kw: object) -> _FakePsyCur:
            self._calls += 1
            return _FakePsyCur(fail=self._calls > self._fail_after)

        async def cancel_safe(self, **_kw: object) -> None:
            canceled.append(True)

    import psycopg

    monkeypatch.setattr(psycopg, "AsyncConnection", _FakePsyConn)
    fake_pconn = _FakePsyConn()
    ctx_tb = dt.TimedBurstContext(
        dirty_stream_mode=True,
        tx_status=b"I",
        use_prepared=lambda _s: False,
        sql_utf8=lambda s: s.encode(),
        prep_mgr=SimpleNamespace(last_hit=False),
        on_poison=lambda: poisoned.append(True),
    )
    with pytest.raises(asyncio.CancelledError):
        await dt.send_timed_pipeline_burst(
            fake_pconn,
            [wire_types.WireStmt(sql="SELECT 1")],
            [None],
            [],
            [],
            ctx_tb,
        )
    assert poisoned == [True]
    assert canceled == [True]

    # Happy-path timed pipeline burst (dirty_stream_mode=False + _timed_process callback)
    ok_pconn = _FakePsyConn(fail_after=99, trigger_process=True)
    ctx_ok = dt.TimedBurstContext(
        dirty_stream_mode=False,
        tx_status=b"I",
        use_prepared=lambda _s: True,
        sql_utf8=lambda s: s.encode(),
        prep_mgr=SimpleNamespace(last_hit=True),
        on_poison=lambda: poisoned.append(True),
    )
    ok_cursors: list[object] = []
    ok_hits: list[bool] = []
    arr = await dt.send_timed_pipeline_burst(
        ok_pconn,
        [wire_types.WireStmt(sql="SELECT 1"), wire_types.WireStmt(sql="SELECT 2")],
        [None, None],
        ok_cursors,
        ok_hits,
        ctx_ok,
    )
    assert len(ok_cursors) == 2
    assert ok_hits == [False, False]
    assert len(arr) == 1

    # _driver_conn._mark_poisoned and _dispatch_burst multi-stmt timed path
    pg_conn = dc.PgConnection.__new__(dc.PgConnection)
    pg_conn.poisoned = False
    pg_conn._mark_poisoned()
    assert pg_conn.poisoned is True
    pg_conn._dirty_stream_mode = True
    pg_conn._conn = ok_pconn
    pg_conn._prep_mgr = SimpleNamespace(last_hit=False)
    monkeypatch.setattr(dc.PgConnection, "_use_prepared", lambda _self, _s: False)
    monkeypatch.setattr(dc, "send_timed_pipeline_burst", lambda *_a: _async_val({1: 2}))
    monkeypatch.setattr(dc.PgConnection, "tx_status", property(lambda _s: b"I"))
    burst_res = await pg_conn._dispatch_burst(
        [wire_types.WireStmt(sql="SELECT 1"), wire_types.WireStmt(sql="SELECT 2")],
        [None, None],
        [],
        [],
        per_statement_timing=True,
        has_flush=True,
    )
    assert burst_res == {1: 2}
    assert pg_conn._dirty_stream_mode is False

    # 7. _options.py: defer validation errors + list->tuple normalization + composite tuple check
    with pytest.raises(TypeError, match="expects a sequence"):
        opt.resolve_deferred_fk_constraints("not_a_seq")
    with pytest.raises(TypeError, match="Table column or tuple"):
        opt.resolve_deferred_fk_constraints([123])
    with pytest.raises(pgd.errors.QueryBuildError, match="same table"):
        opt.resolve_deferred_fk_constraints([(Dormitory.region_id, Room.dormitory_id)])
    # Single FK via list normalizes to tuple on TxOptions
    tx_opt = pgd.TxOptions(defer=[Region.parent_region_id])
    assert isinstance(tx_opt.defer, tuple)

    # 8. _pg_text_parse: unknown enum without dot in label + non-Enum ValueError re-raise
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_info:
        ptp.coerce_enum_post("NOPE", pgd.enums.PoolMode, label="pool_mode")
    assert exc_info.value.table is None
    assert exc_info.value.column == "pool_mode"
    with pytest.raises(ValueError, match="invalid literal"):
        ptp.coerce_enum_post("x", int, label="x")

    # 9. _row_program: packed to_one include (optional & required) and empty col_indices
    @dataclass(frozen=True, slots=True)
    class _MiniChild:
        code: str

    inc_packed_opt = rp.NestedIncludeSlot(
        field_name="child",
        alias="child",
        elem_cls=_MiniChild,
        col_names=("code",),
        col_indices=(0,),
        post_specs=(None,),
        to_one=True,
        optional=True,
        packed_record=True,
    )
    inc_packed_req = rp.NestedIncludeSlot(
        field_name="child",
        alias="child",
        elem_cls=_MiniChild,
        col_names=("code",),
        col_indices=(0,),
        post_specs=(None,),
        to_one=True,
        optional=False,
        packed_record=True,
    )
    inc_empty_idx = rp.NestedIncludeSlot(
        field_name="child",
        alias="child",
        elem_cls=_MiniChild,
        col_names=(),
        col_indices=(),
        post_specs=(),
        to_one=True,
        optional=True,
    )
    b = rp._Gen(1, (wire_types.ColumnDesc(name="child", type_oid=25),))
    assert "None" in b._to_one_include_expr(inc_packed_opt, as_dict=False)
    req_expr = b._to_one_include_expr(inc_packed_req, as_dict=True)
    assert "_null_nested" in req_expr or "if v0 is None" in req_expr
    assert b._to_one_include_expr(inc_empty_idx, as_dict=False) == "None"


def _bad_int_fn(_val: object) -> int:
    raise ValueError("bad int")


async def _async_val[T](val: T) -> T:
    return val
