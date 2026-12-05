import asyncio

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.testing import TestDB

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


class _AsyncBarrier:
    def __init__(self, parties: int) -> None:
        self._parties = parties
        self._arrived = 0
        self._event = asyncio.Event()

    async def wait(self) -> None:
        self._arrived += 1
        if self._arrived >= self._parties:
            self._event.set()
        await self._event.wait()


class OnCallResident(Table, schema="public"):
    on_call_resident_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col(unique=True)
    on_call: Col[bool] = pg.col(default=True)


class VaultAccount(Table, schema="public"):
    vault_account_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    balance: Col[int]


class WorkItem(Table, schema="public"):
    work_item_id: Col[int] = pg.pk(default=pg.identity())
    payload: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)


class HitCounter(Table, schema="public"):
    hit_counter_id: Col[int] = pg.pk(default=pg.identity())
    bucket: Col[str] = pg.col(unique=True)
    hits: Col[int]


async def test_serializable_write_skew_raises_40001(pg_db: TestDB) -> None:
    await pg_db.create_all(OnCallResident)
    await pg_db.insert_many(
        [
            OnCallResident(name="Ada", on_call=True),
            OnCallResident(name="Grace", on_call=True),
        ]
    )
    barrier = _AsyncBarrier(2)

    async def leave_shift(resident_name: str) -> str:
        async with pg_db.transaction(isolation=pg.enums.IsolationLevel.SERIALIZABLE) as tx:
            active = await tx.all(
                pg.select(OnCallResident).where(OnCallResident.on_call == True)  # noqa: E712
            )
            assert len(active) >= 2
            await barrier.wait()
            await tx.execute(
                pg.update(OnCallResident)
                .set(on_call=False)
                .where(OnCallResident.name == resident_name)
            )
        return resident_name

    results = await asyncio.gather(
        leave_shift("Ada"),
        leave_shift("Grace"),
        return_exceptions=True,
    )
    committed = [r for r in results if isinstance(r, str)]
    errors = [r for r in results if isinstance(r, BaseException)]
    assert len(committed) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], pg.RetryablePgError)
    assert errors[0].sqlstate == "40001"

    remaining = await pg_db.all(
        pg.select(OnCallResident).where(OnCallResident.on_call == True)  # noqa: E712
    )
    assert len(remaining) == 1


async def test_serializable_retry_transaction_converges(pg_db: TestDB) -> None:
    await pg_db.create_all(OnCallResident)
    await pg_db.insert_many(
        [
            OnCallResident(name="Ada", on_call=True),
            OnCallResident(name="Grace", on_call=True),
        ]
    )
    barrier = _AsyncBarrier(2)
    attempts = {"Ada": 0, "Grace": 0}

    async def try_leave_shift(resident_name: str) -> bool:
        async def _body(tx: pg.Transaction) -> bool:
            attempts[resident_name] += 1
            active = await tx.all(
                pg.select(OnCallResident).where(OnCallResident.on_call == True)  # noqa: E712
            )
            if attempts[resident_name] == 1:
                await barrier.wait()
            if len(active) < 2:
                return False
            await tx.execute(
                pg.update(OnCallResident)
                .set(on_call=False)
                .where(OnCallResident.name == resident_name)
            )
            return True

        return await pg_db.retry_transaction(
            _body,
            isolation=pg.enums.IsolationLevel.SERIALIZABLE,
            max_attempts=5,
            base_delay=0.005,
        )

    outcomes = await asyncio.gather(try_leave_shift("Ada"), try_leave_shift("Grace"))
    assert sorted(outcomes) == [False, True]
    assert sum(attempts.values()) >= 3

    remaining = await pg_db.all(
        pg.select(OnCallResident).where(OnCallResident.on_call == True)  # noqa: E712
    )
    assert len(remaining) == 1


async def test_deadlock_40p01_aborts_victim_and_keeps_pool_healthy(pg_db: TestDB) -> None:
    await pg_db.create_all(VaultAccount)
    await pg_db.insert_many(
        [
            VaultAccount(code="A", balance=100),
            VaultAccount(code="B", balance=100),
        ]
    )
    barrier = _AsyncBarrier(2)

    async def lock_pair(first: str, second: str) -> str:
        async with pg_db.transaction() as tx:
            await tx.one(pg.select(VaultAccount).where(VaultAccount.code == first).for_update())
            await barrier.wait()
            await tx.one(pg.select(VaultAccount).where(VaultAccount.code == second).for_update())
            await tx.execute(
                pg.update(VaultAccount)
                .set(balance=VaultAccount.balance + 1)
                .where(VaultAccount.code == second)
            )
        return f"{first}->{second}"

    results = await asyncio.gather(
        lock_pair("A", "B"),
        lock_pair("B", "A"),
        return_exceptions=True,
    )
    committed = [r for r in results if isinstance(r, str)]
    errors = [r for r in results if isinstance(r, BaseException)]
    assert len(committed) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], pg.RetryablePgError)
    assert errors[0].sqlstate == "40P01"

    # Both connections return healthy to the pool.
    checks = await asyncio.gather(
        pg_db.one(pg.select(VaultAccount).where(VaultAccount.code == "A")),
        pg_db.one(pg.select(VaultAccount).where(VaultAccount.code == "B")),
    )
    assert sum(row.balance for row in checks) == 201


async def test_skip_locked_disjoint_batch_claiming(pg_db: TestDB) -> None:
    await pg_db.create_all(WorkItem)
    await pg_db.insert_many([WorkItem(payload=f"job-{i}") for i in range(12)])
    barrier = _AsyncBarrier(4)

    async def claim_batch(worker: str) -> list[int]:
        async with pg_db.transaction() as tx:
            rows = await tx.all(
                pg.select(WorkItem)
                .where(WorkItem.claimed_by.is_null())
                .order_by(WorkItem.work_item_id.asc())
                .for_update(skip_locked=True)
                .limit(3)
            )
            await barrier.wait()
            ids = [row.work_item_id for row in rows]
            await tx.execute(
                pg.update(WorkItem).set(claimed_by=worker).where(WorkItem.work_item_id.in_any(ids))
            )
        return ids

    batches = await asyncio.gather(*(claim_batch(f"w{i}") for i in range(4)))
    assert all(len(batch) == 3 for batch in batches)
    flat = [item_id for batch in batches for item_id in batch]
    assert len(flat) == 12
    assert len(set(flat)) == 12

    # Verify a single SKIP LOCKED select executes in 1 RTT.
    async with pg_db.trace() as tr:
        await pg_db.all(
            pg.select(WorkItem)
            .where(WorkItem.claimed_by.is_null())
            .order_by(WorkItem.work_item_id.asc())
            .for_update(skip_locked=True)
            .limit(3)
        )
    assert tr.rtts == 1


async def test_on_conflict_do_update_concurrent_counter_no_lost_updates(pg_db: TestDB) -> None:
    await pg_db.create_all(HitCounter)
    workers = 16

    async def increment() -> None:
        await pg_db.execute(
            pg.insert(HitCounter)
            .values(HitCounter(bucket="api", hits=1))
            .on_conflict_do_update(
                HitCounter.bucket,
                hits=HitCounter.hits + 1,
            )
        )

    await asyncio.gather(*(increment() for _ in range(workers)))
    row = await pg_db.one(pg.select(HitCounter).where(HitCounter.bucket == "api"))
    assert row.hits == workers
