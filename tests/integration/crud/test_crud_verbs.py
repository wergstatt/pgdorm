from typing import assert_type

import pytest

import pgdorm as pg
from pgdorm.model import Col
from pgdorm.testing import TestDB


class CrudItem(pg.Table, schema="public"):
    crud_item_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str]
    qty: Col[int] = pg.col(default=1)


class CompositeKeyRow(pg.Table, temp=True):
    tenant_id: Col[int] = pg.pk()
    code: Col[str] = pg.pk()


async def test_crud_convenience_verbs_live(pg_db: TestDB) -> None:
    await pg_db.create_all(CrudItem, CompositeKeyRow)

    # 1. db.insert(model) -> hydrated model in 1 RTT
    async with pg_db.trace() as tr_ins:
        first = await pg_db.insert(CrudItem(name="widget", qty=3))
    assert_type(first, CrudItem)
    assert tr_ins.rtts == 1
    assert first.name == "widget"
    assert first.qty == 3

    # 2. db.insert(Create[T]) -> hydrated model in 1 RTT
    create_dto = pg.Create(CrudItem, name="gadget", qty=5)
    second = await pg_db.insert(create_dto)
    assert_type(second, CrudItem)
    assert second.name == "gadget"
    assert second.qty == 5

    # 3. db.insert_many(rows) -> ordered hydrated models in 1 RTT (and empty shortcut -> 0 RTTs)
    async with pg_db.trace() as tr_empty:
        empty_res = await pg_db.insert_many(list[CrudItem]())
    assert_type(empty_res, list[CrudItem])
    assert empty_res == []
    assert tr_empty.rtts == 0

    async with pg_db.trace() as tr_many:
        batch = await pg_db.insert_many([CrudItem(name="bolt", qty=10), CrudItem(name="nut")])
    assert_type(batch, list[CrudItem])
    assert tr_many.rtts == 1
    assert [r.name for r in batch] == ["bolt", "nut"]
    assert [r.qty for r in batch] == [10, 1]

    # 4. db.get(Table, pk) on Pool, ReadPool, Transaction, ReadTransaction (hit + miss in 1 RTT)
    async with pg_db.trace() as tr_get:
        found = await pg_db.get(CrudItem, first.crud_item_id)
    assert_type(found, CrudItem | None)
    assert tr_get.rtts == 1
    assert found == first

    missing = await pg_db.get(CrudItem, 999_999)
    assert missing is None

    ro = pg_db.read_only()
    assert not hasattr(ro, "insert")
    assert not hasattr(ro, "insert_many")
    async with ro.trace() as tr_ro_get:
        ro_found = await ro.get(CrudItem, second.crud_item_id)
    assert_type(ro_found, CrudItem | None)
    assert tr_ro_get.rtts == 1
    assert ro_found == second

    async with ro.read_transaction() as rtx:
        assert not hasattr(rtx, "insert")
        assert not hasattr(rtx, "insert_many")
        assert await rtx.get(CrudItem, batch[0].crud_item_id) == batch[0]

    async with pg_db.transaction() as tx:
        tx_row = await tx.insert(CrudItem(name="washer", qty=2))
        assert await tx.get(CrudItem, tx_row.crud_item_id) == tx_row

    # 5. Prepared write query binds to BoundQuery (not ReadBoundQuery) and executes in 1 RTT
    pq_upd = pg.prepare(
        pg.update(CrudItem)
        .set(CrudItem.qty.to(pg.param("q", int)))
        .where(CrudItem.crud_item_id == pg.param("id", int))
        .returning(CrudItem)
    )
    assert isinstance(pq_upd, pg.PreparedQuery)
    assert not isinstance(pq_upd, pg.ReadPreparedQuery)
    bound_upd = pq_upd.bind(q=99, id=first.crud_item_id)
    assert isinstance(bound_upd, pg.BoundQuery)
    assert not isinstance(bound_upd, pg.ReadBoundQuery)
    updated = await pg_db.one(bound_upd)
    assert_type(updated, CrudItem)
    assert updated.qty == 99

    # 6. Composite PK raises QueryBuildError on get()
    with pytest.raises(pg.QueryBuildError, match="single-column primary key"):
        await pg_db.get(CompositeKeyRow, 1)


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
