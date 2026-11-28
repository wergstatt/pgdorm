import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest
from tests.test_support.factories import DormSeededEnv, seed_lisbon


async def test_keyset_pagination_preserves_order_and_ties(dorm_seeded: DormSeededEnv) -> None:
    page1 = await dorm_seeded.pool.all(
        pg.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).limit(3)
    )
    assert len(page1) == 3
    cursor = (page1[-1].last_name, page1[-1].guest_id)
    page2 = await dorm_seeded.pool.all(
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > cursor)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(3)
        .tag("analytics.guest_keyset_page")
    )
    assert len(page2) == 3
    all_names = [g.first_name for g in (*page1, *page2)]
    assert all_names == ["Ada", "Babar", "Jumbo", "Dumbo", "Pip", "Manny"]


async def test_row_locks_skip_locked_and_lock_modes(dorm_db: TestDB) -> None:
    await seed_lisbon(dorm_db)

    q_lock = (
        pg.select(Guest)
        .order_by(Guest.guest_id.asc())
        .limit(1)
        .for_update(skip_locked=True)
        .tag("analytics.claim_guest")
    )
    async with dorm_db.transaction() as tx1:
        first = await tx1.one(q_lock)
        async with dorm_db.transaction() as tx2:
            second = await tx2.one(q_lock)
        assert second.guest_id != first.guest_id

    async with dorm_db.transaction() as tx:
        r1 = await tx.all(pg.select(Guest).for_no_key_update(skip_locked=True).limit(1))
        r2 = await tx.all(pg.select(Guest).for_share(nowait=True).limit(1))
        r3 = await tx.all(pg.select(Guest).for_key_share().limit(1))
        assert len(r1) == len(r2) == len(r3) == 1
        await tx.execute(
            pg.update(Guest)
            .set(peanut_points=Guest.peanut_points + 10)
            .where(Guest.guest_id == r1[0].guest_id)
        )
