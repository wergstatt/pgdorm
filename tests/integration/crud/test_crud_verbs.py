from typing import assert_type

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.model import Col
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region, RoomAssignment


async def test_crud_convenience_verbs_live(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)

    # 1. db.insert(model) -> hydrated model in 1 RTT
    async with pg_db.trace() as tr_ins:
        first = await pg_db.insert(Region(code="EUR", name="Europe"))
    assert_type(first, Region)
    assert tr_ins.rtts == 1
    assert first.code == "EUR"
    assert first.name == "Europe"

    # 2. db.insert(Create[T]) -> hydrated model in 1 RTT
    create_dto = pg.Create(Region, code="NAM", name="North America")
    second = await pg_db.insert(create_dto)
    assert_type(second, Region)
    assert second.code == "NAM"
    assert second.name == "North America"

    # 3. db.insert_many(rows) -> ordered hydrated models in 1 RTT (and empty shortcut -> 0 RTTs)
    async with pg_db.trace() as tr_empty:
        empty_res = await pg_db.insert_many(list[Region]())
    assert_type(empty_res, list[Region])
    assert empty_res == []
    assert tr_empty.rtts == 0

    async with pg_db.trace() as tr_many:
        batch = await pg_db.insert_many(
            [Region(code="SAM", name="South America"), Region(code="AFR", name="Africa")]
        )
    assert_type(batch, list[Region])
    assert tr_many.rtts == 1
    assert [r.code for r in batch] == ["SAM", "AFR"]
    assert [r.parent_region_id for r in batch] == [None, None]

    # 4. db.get(Table, pk) on Pool, ReadPool, Transaction, ReadTransaction (hit + miss in 1 RTT)
    async with pg_db.trace() as tr_get:
        found = await pg_db.get(Region, first.region_id)
    assert_type(found, Region | None)
    assert tr_get.rtts == 1
    assert found == first

    missing = await pg_db.get(Region, 999_999)
    assert missing is None

    ro = pg_db.read_only()
    assert not hasattr(ro, "insert")
    assert not hasattr(ro, "insert_many")
    async with ro.trace() as tr_ro_get:
        ro_found = await ro.get(Region, second.region_id)
    assert_type(ro_found, Region | None)
    assert tr_ro_get.rtts == 1
    assert ro_found == second

    async with ro.read_transaction() as rtx:
        assert not hasattr(rtx, "insert")
        assert not hasattr(rtx, "insert_many")
        assert await rtx.get(Region, batch[0].region_id) == batch[0]

    async with pg_db.transaction() as tx:
        tx_row = await tx.insert(Region(code="ASI", name="Asia"))
        assert await tx.get(Region, tx_row.region_id) == tx_row

    # 5. Prepared write query binds to BoundQuery (not ReadBoundQuery) and executes in 1 RTT
    pq_upd = pg.prepare(
        pg.update(Region)
        .set(Region.name.to(pg.param("n", str)))
        .where(Region.region_id == pg.param("id", int))
        .returning(Region)
    )
    assert isinstance(pq_upd, pgt.PreparedQuery)
    assert not isinstance(pq_upd, pgt.ReadPreparedQuery)
    bound_upd = pq_upd.bind(n="Europe Updated", id=first.region_id)
    assert isinstance(bound_upd, pgt.BoundQuery)
    assert not isinstance(bound_upd, pgt.ReadBoundQuery)
    updated = await pg_db.one(bound_upd)
    assert_type(updated, Region)
    assert updated.name == "Europe Updated"

    # 6. Composite PK raises QueryBuildError on get()
    with pytest.raises(pg.QueryBuildError, match="single-column primary key"):
        await pg_db.get(RoomAssignment, 1)


class GuestbookEntry(pg.Table, schema="public"):
    guestbook_entry_id: Col[int] = pg.pk(default=pg.identity())
    doodle: Col[str | None]
    stamped: Col[bool] = pg.col(default=False)


async def test_default_only_insert_binds_nullable_columns_live(pg_db: TestDB) -> None:
    await pg_db.create_all(GuestbookEntry)
    async with pg_db.trace() as tr:
        entry = await pg_db.one(pg.insert(GuestbookEntry).returning(GuestbookEntry))
    assert tr.rtts == 1
    assert entry.guestbook_entry_id >= 1
    assert entry.doodle is None
    assert entry.stamped is False
