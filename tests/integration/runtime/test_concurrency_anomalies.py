import asyncio
from datetime import timedelta

import pytest

import pgdorm as pgd
from pgdorm.runtime import RetryPolicy, TxOptions
from pgdorm.testing import TestDB, assert_matches, instance_of, make_factory, unordered
from tests.test_support.dorm import Guest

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


_GUEST_FACTORY = make_factory(Guest)


async def test_serializable_write_skew_raises_40001(dorm_db: TestDB) -> None:
    await _GUEST_FACTORY.create_many(
        dorm_db,
        [{"email": "ada@dorm.test"}, {"email": "grace@dorm.test"}],
        marketing_opt_in=True,
    )
    barrier = _AsyncBarrier(2)

    async def leave_shift(guest_email: str) -> str:
        async with dorm_db.transaction(
            TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
        ) as tx:
            active = await tx.all(pgd.select(Guest).where(Guest.marketing_opt_in.is_true()))
            assert len(active) >= 2
            await barrier.wait()
            await tx.execute(
                pgd.update(Guest).set(marketing_opt_in=False).where(Guest.email == guest_email)
            )
        return guest_email

    results = await asyncio.gather(
        leave_shift("ada@dorm.test"),
        leave_shift("grace@dorm.test"),
        return_exceptions=True,
    )
    assert_matches(
        results,
        unordered([instance_of(str), instance_of(pgd.errors.RetryablePgError, sqlstate="40001")]),
    )

    remaining = await dorm_db.all(pgd.select(Guest).where(Guest.marketing_opt_in.is_true()))
    assert len(remaining) == 1


async def test_serializable_retry_transaction_converges(dorm_db: TestDB) -> None:
    await _GUEST_FACTORY.create_many(
        dorm_db,
        [{"email": "ada@dorm.test"}, {"email": "grace@dorm.test"}],
        marketing_opt_in=True,
    )
    barrier = _AsyncBarrier(2)
    attempts = {"ada@dorm.test": 0, "grace@dorm.test": 0}

    async def try_leave_shift(guest_email: str) -> bool:
        async def _body(tx: pgd.Transaction) -> bool:
            attempts[guest_email] += 1
            active = await tx.all(pgd.select(Guest).where(Guest.marketing_opt_in.is_true()))
            if attempts[guest_email] == 1:
                await barrier.wait()
            if len(active) < 2:
                return False
            await tx.execute(
                pgd.update(Guest).set(marketing_opt_in=False).where(Guest.email == guest_email)
            )
            return True

        return await dorm_db.retry_transaction(
            _body,
            retry=RetryPolicy(max_attempts=5, base_delay=timedelta(milliseconds=5)),
            options=TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE),
        )

    outcomes = await asyncio.gather(
        try_leave_shift("ada@dorm.test"), try_leave_shift("grace@dorm.test")
    )
    assert sorted(outcomes) == [False, True]
    assert sum(attempts.values()) >= 3

    remaining = await dorm_db.all(pgd.select(Guest).where(Guest.marketing_opt_in.is_true()))
    assert len(remaining) == 1


async def test_deadlock_40p01_aborts_victim_and_keeps_pool_healthy(dorm_db: TestDB) -> None:
    await _GUEST_FACTORY.create_many(
        dorm_db,
        [{"email": "a@dorm.test"}, {"email": "b@dorm.test"}],
        peanut_points=100,
    )
    barrier = _AsyncBarrier(2)

    async def lock_pair(first: str, second: str) -> str:
        async with dorm_db.transaction() as tx:
            await tx.one(pgd.select(Guest).where(Guest.email == first).for_update())
            await barrier.wait()
            await tx.one(pgd.select(Guest).where(Guest.email == second).for_update())
            await tx.execute(
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + 1)
                .where(Guest.email == second)
            )
        return f"{first}->{second}"

    results = await asyncio.gather(
        lock_pair("a@dorm.test", "b@dorm.test"),
        lock_pair("b@dorm.test", "a@dorm.test"),
        return_exceptions=True,
    )
    assert_matches(
        results,
        unordered([instance_of(str), instance_of(pgd.errors.RetryablePgError, sqlstate="40P01")]),
    )

    # Both connections return healthy to the pool.
    checks = await asyncio.gather(
        dorm_db.one(pgd.select(Guest).where(Guest.email == "a@dorm.test")),
        dorm_db.one(pgd.select(Guest).where(Guest.email == "b@dorm.test")),
    )
    assert sum(row.peanut_points for row in checks) == 201


async def test_skip_locked_disjoint_batch_claiming(dorm_db: TestDB) -> None:
    await _GUEST_FACTORY.create_many(dorm_db, 12)
    barrier = _AsyncBarrier(4)

    async def claim_batch(worker: str) -> list[int]:
        async with dorm_db.transaction() as tx:
            rows = await tx.all(
                pgd.select(Guest)
                .where(Guest.phone.is_null())
                .order_by(Guest.guest_id.asc())
                .for_update(skip_locked=True)
                .limit(3)
            )
            await barrier.wait()
            ids = [row.guest_id for row in rows]
            await tx.execute(pgd.update(Guest).set(phone=worker).where(Guest.guest_id.in_any(ids)))
        return ids

    batches = await asyncio.gather(*(claim_batch(f"w{i}") for i in range(4)))
    assert all(len(batch) == 3 for batch in batches)
    flat = [item_id for batch in batches for item_id in batch]
    assert len(flat) == 12
    assert len(set(flat)) == 12

    # Verify a single SKIP LOCKED select executes in 1 RTT.
    async with dorm_db.trace() as tr:
        await dorm_db.all(
            pgd.select(Guest)
            .where(Guest.phone.is_null())
            .order_by(Guest.guest_id.asc())
            .for_update(skip_locked=True)
            .limit(3)
        )
    assert tr.rtts == 1


async def test_on_conflict_do_update_concurrent_counter_no_lost_updates(dorm_db: TestDB) -> None:
    workers = 16

    seed_guest = Guest(email="api@dorm.test", first_name="Test", last_name="Guest", peanut_points=1)

    async def increment() -> None:
        await dorm_db.execute(
            pgd.insert(Guest)
            .values(seed_guest)
            .on_conflict_do_update(
                Guest.email,
                peanut_points=Guest.peanut_points + 1,
            )
        )

    await asyncio.gather(*(increment() for _ in range(workers)))
    row = await dorm_db.one(pgd.select(Guest).where(Guest.email == "api@dorm.test"))
    assert row.peanut_points == workers


async def test_transaction_lock_modes_timeout_nowait_and_1rtt_pipeline(dorm_db: TestDB) -> None:
    from tests.test_support.dorm import Room

    await _GUEST_FACTORY(dorm_db, email="lock@dorm.test")

    # 1. Pipeline.lock() + first SELECT ride in 1 RTT (lazy BEGIN + set_config + LOCK + SELECT).
    async with dorm_db.trace() as tr, dorm_db.transaction() as tx:
        async with tx.pipeline() as pipe:
            pipe.lock(
                Room,
                Guest,
                mode=pgd.enums.TableLockMode.SHARE_ROW_EXCLUSIVE,
                timeout=2.0,
            )
            h = pipe.add(pgd.select(Guest).columns(pgd.fn.count()))
        assert h.one() == (1,)
    # 1 RTT for BEGIN + set_config + LOCK + SELECT, 1 RTT for COMMIT.
    assert tr.rtts == 2

    # 2. Pool.pipeline().lock() is refused (must be inside a transaction).
    with pytest.raises(RuntimeError, match="requires a transaction pipeline"):
        async with dorm_db.pipeline() as pipe:
            pipe.lock(Guest, mode=pgd.enums.TableLockMode.SHARE, nowait=True)

    # 3. EXCLUSIVE blocks concurrent NOWAIT and timed-out writers, while plain SELECT still reads.
    locked = asyncio.Event()
    release = asyncio.Event()

    async def holder() -> None:
        async with dorm_db.transaction() as tx:
            await tx.lock(Guest, mode=pgd.enums.TableLockMode.EXCLUSIVE, timeout=2.0)
            locked.set()
            await release.wait()

    holder_task = asyncio.create_task(holder())
    await locked.wait()
    try:
        # Plain SELECT succeeds concurrently under EXCLUSIVE.
        cnt = await dorm_db.one(pgd.select(Guest).columns(pgd.fn.count()))
        assert cnt == (1,)

        # NOWAIT raises LockNotAvailableError (SQLSTATE 55P03) immediately.
        with pytest.raises(pgd.errors.LockNotAvailableError) as nw_exc:
            async with dorm_db.transaction() as tx2:
                await tx2.lock(Guest, mode=pgd.enums.TableLockMode.SHARE_ROW_EXCLUSIVE, nowait=True)
        assert nw_exc.value.sqlstate == "55P03"

        # Bounded timeout raises LockNotAvailableError (55P03) when lock is held.
        with pytest.raises(pgd.errors.LockNotAvailableError) as to_exc:
            async with dorm_db.transaction() as tx3:
                await tx3.lock(
                    Guest,
                    mode=pgd.enums.TableLockMode.SHARE_ROW_EXCLUSIVE,
                    timeout=timedelta(milliseconds=50),
                )
        assert to_exc.value.sqlstate == "55P03"
    finally:
        release.set()
        await holder_task
