"""Unit tests for apply_ddl() LockPolicy timeouts/retries and DDL helper lock_timeout."""

import importlib
from types import SimpleNamespace

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from tests.test_support.dorm import DoorEvent, Region
from tests.test_support.wire_stubs import FakeConn, FakeEngine, empty_res, wire_err

pytestmark = pytest.mark.unit


def _make_pool(eng: FakeEngine) -> pgd.Pool:
    pool_mod = importlib.import_module("pgdorm.runtime._pool._pool")
    return pool_mod.Pool._from_engine(eng, search_path="core", pool_mode=pgd.enums.PoolMode.DIRECT)


async def test_apply_ddl_pool_sends_lock_timeout_and_retries_55p03() -> None:
    sent_batches: list[list[tuple[str, tuple[object, ...]]]] = []
    attempts = 0

    def _handler(stmts: list[object]) -> list[object]:
        nonlocal attempts
        sqls = [str(getattr(s, "sql", "")) for s in stmts]
        if sqls == ["ROLLBACK"]:
            return [empty_res()]
        sent_batches.append(
            [(str(getattr(s, "sql", "")), tuple(getattr(s, "params", ()))) for s in stmts]
        )
        attempts += 1
        if attempts == 1:
            raise wire_err("55P03", "canceling statement due to lock timeout")
        return [empty_res() for _ in stmts]

    eng = FakeEngine(lambda: FakeConn(_handler, tx_status=b"E"))
    pool = _make_pool(eng)
    pol = pgdm.LockPolicy(
        lock_timeout="100ms", statement_timeout="5s", lock_retries=3, lock_retry_delay=0.0
    )
    await pgdm.apply_ddl(
        pool, pgdm.CreateSchema(schema="analytics"), schema="analytics", lock_policy=pol
    )

    assert attempts == 2
    assert any(
        "set_config" in sql and ("lock_timeout" in sql or "lock_timeout" in params)
        for sql, params in sent_batches[0]
    )


async def test_apply_ddl_pool_raises_migration_lock_error_when_retries_exhausted() -> None:
    attempts = 0

    def _always_locked(stmts: list[object]) -> list[object]:
        nonlocal attempts
        if [str(getattr(s, "sql", "")) for s in stmts] == ["ROLLBACK"]:
            return [empty_res()]
        attempts += 1
        raise wire_err("55P03", "canceling statement due to lock timeout")

    eng = FakeEngine(lambda: FakeConn(_always_locked, tx_status=b"E"))
    pool = _make_pool(eng)
    pol = pgdm.LockPolicy(lock_timeout="50ms", lock_retries=2, lock_retry_delay=0.0)
    with pytest.raises(pgdm.MigrationLockError, match="Lock timeout on"):
        await pgdm.apply_ddl(
            pool, pgdm.DropTable(table="core.region"), schema="core", lock_policy=pol
        )
    assert attempts == 2


async def test_apply_ddl_in_transaction_sets_and_restores_timeouts_without_retry() -> None:
    sent_sqls: list[str] = []

    def _tx_handler(stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = str(getattr(s, "sql", ""))
            sent_sqls.append(sql)
            if "current_setting" in sql:
                out.append(SimpleNamespace(rows=[("0", "0", "150ms", "5s")], columns=()))
            elif "set_config" in sql:
                out.append(SimpleNamespace(rows=[("0", "0")], columns=()))
            else:
                out.append(empty_res())
        return out

    eng = FakeEngine(lambda: FakeConn(_tx_handler))
    pool = _make_pool(eng)
    pol = pgdm.LockPolicy(lock_timeout="150ms", statement_timeout="5s", lock_retries=3)
    async with pool.transaction() as tx:
        await pgdm.apply_ddl(
            tx, pgdm.CreateSchema(schema="analytics"), schema="analytics", lock_policy=pol
        )

    assert any("current_setting" in s for s in sent_sqls)
    assert sum(1 for s in sent_sqls if "set_config" in s) >= 2


async def test_ddl_ops_helpers_prepend_lock_timeout() -> None:
    ddl_mod = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
    seen: list[list[str]] = []

    def _handler(stmts: list[object]) -> list[object]:
        seen.append([str(getattr(s, "sql", "")) for s in stmts])
        return [empty_res() for _ in stmts]

    eng = FakeEngine(lambda: FakeConn(_handler))
    await ddl_mod.execute_drop_all(eng, (Region,), lock_timeout="250ms")
    assert any("lock_timeout" in sql for sql in seen[0])

    seen.clear()
    await ddl_mod.execute_detach_partition(
        eng, DoorEvent, "door_event_2025_01", concurrently=False, lock_timeout="250ms"
    )
    assert any("lock_timeout" in sql for sql in seen[0])
