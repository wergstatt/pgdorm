import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest
from tests.test_support.factories import DormSeededEnv, seed_lisbon


async def test_keyset_pagination_preserves_order_and_ties(dorm_seeded: DormSeededEnv) -> None:
    page1 = await dorm_seeded.pool.all(
        pgd.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).limit(3)
    )
    assert len(page1) == 3
    cursor = (page1[-1].last_name, page1[-1].guest_id)
    page2 = await dorm_seeded.pool.all(
        pgd.select(Guest)
        .where(pgd.tuple_(Guest.last_name, Guest.guest_id) > cursor)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(3)
        .tag("analytics.guest_keyset_page")
    )
    assert len(page2) == 3
    all_names = [g.first_name for g in (*page1, *page2)]
    assert all_names == ["Ada", "Babar", "Jumbo", "Dumbo", "Pip", "Bram"]


async def test_seek_after_and_seek_before_uniform_mixed_and_nullable(
    dorm_seeded: DormSeededEnv,
) -> None:
    pool = dorm_seeded.pool

    # 1. Uniform ASC forward & backward seek matches full sorted order
    full_asc = await pool.all(
        pgd.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc())
    )
    p1 = await pool.all(
        pgd.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).limit(3)
    )
    p2 = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_after(p1[-1].last_name, p1[-1].guest_id)
        .limit(10)
    )
    assert [g.guest_id for g in (*p1, *p2)] == [g.guest_id for g in full_asc]
    before_p2 = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_before(p2[0].last_name, p2[0].guest_id)
    )
    assert [g.guest_id for g in before_p2] == [g.guest_id for g in p1]

    # 2. Mixed-direction DESC/ASC seek (trichotomy predicate) matches full sorted order
    full_mixed = await pool.all(
        pgd.select(Guest).order_by(Guest.last_name.desc(), Guest.guest_id.asc())
    )
    m1 = await pool.all(
        pgd.select(Guest).order_by(Guest.last_name.desc(), Guest.guest_id.asc()).limit(2)
    )
    m2 = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.asc())
        .seek_after(m1[-1].last_name, m1[-1].guest_id)
    )
    assert [g.guest_id for g in (*m1, *m2)] == [g.guest_id for g in full_mixed]
    m_before = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.asc())
        .seek_before(m2[0].last_name, m2[0].guest_id)
    )
    assert [g.guest_id for g in m_before] == [g.guest_id for g in m1]

    # 3. Nullable leading sort column with explicit nulls_first=True / nulls_last=True
    for nulls_first in (True, False):
        ord_col = (
            Guest.country.asc(nulls_first=True)
            if nulls_first
            else Guest.country.asc(nulls_last=True)
        )
        full_n = await pool.all(pgd.select(Guest).order_by(ord_col, Guest.guest_id.asc()))
        collected: list[int] = []
        cursor: tuple[str | None, int] | None = None
        while True:
            q = pgd.select(Guest).order_by(ord_col, Guest.guest_id.asc()).limit(2)
            if cursor is not None:
                q = q.seek_after(*cursor)
            batch = await pool.all(q)
            if not batch:
                break
            collected.extend(g.guest_id for g in batch)
            cursor = (batch[-1].country, batch[-1].guest_id)
        assert collected == [g.guest_id for g in full_n]


async def test_fluent_where_agg_filters_and_pipe_one_or_none(
    dorm_db: TestDB,
) -> None:
    await seed_lisbon(dorm_db)
    opt_last: str | None = "Kalahari"
    filtered = await dorm_db.all(
        pgd.select(Guest)
        .where(None, Guest.peanut_points >= 0)
        .apply_if(opt_last, lambda q, ln: q.where(Guest.last_name == ln))
        .when(True, lambda q: q.order_by(Guest.guest_id.asc()))
    )
    assert filtered
    assert all(g.last_name == "Kalahari" for g in filtered)

    row = await dorm_db.one(
        pgd.select(Guest).columns(
            pgd.fn.count(filter=Guest.last_name == "Kalahari"),
            pgd.fn.sum(Guest.peanut_points, filter=Guest.last_name == "Kalahari"),
            pgd.fn.avg(Guest.peanut_points, filter=Guest.last_name == "Kalahari"),
            pgd.fn.min(Guest.peanut_points, filter=Guest.last_name == "Kalahari"),
            pgd.fn.max(Guest.peanut_points, filter=Guest.last_name == "Kalahari"),
        )
    )
    assert row[0] == len(filtered)
    assert row[1] == sum(g.peanut_points for g in filtered)

    async with dorm_db.pipeline() as pipe:
        h_hit = pipe.add(pgd.select(Guest).where(Guest.guest_id == filtered[0].guest_id))
        h_miss = pipe.add(pgd.select(Guest).where(Guest.guest_id == -999_999))
        h_many = pipe.add(pgd.select(Guest).order_by(Guest.guest_id.asc()).limit(2))
    assert h_hit.one_or_none() == filtered[0]
    assert h_miss.one_or_none() is None
    with pytest.raises(pgd.errors.MultipleResultsError):
        h_many.one_or_none()


async def test_row_locks_skip_locked_and_lock_modes(dorm_db: TestDB) -> None:
    await seed_lisbon(dorm_db)

    q_lock = (
        pgd.select(Guest)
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
        r1 = await tx.all(pgd.select(Guest).for_no_key_update(skip_locked=True).limit(1))
        r2 = await tx.all(pgd.select(Guest).for_share(nowait=True).limit(1))
        r3 = await tx.all(pgd.select(Guest).for_key_share().limit(1))
        assert len(r1) == len(r2) == len(r3) == 1
        await tx.execute(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 10)
            .where(Guest.guest_id == r1[0].guest_id)
        )
