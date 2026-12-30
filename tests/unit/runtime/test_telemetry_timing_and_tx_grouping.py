"""Unit tests for opt-in per-statement pipeline timing and transaction telemetry correlation."""

import importlib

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
