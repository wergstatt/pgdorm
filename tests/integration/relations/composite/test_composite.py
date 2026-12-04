from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.relations.composite.schema import (
    Member,
    ShopOrder,
    ShopOrderItem,
    Task,
    Tenant,
    UnindexedNote,
)


async def test_pg15_composite_fk_set_null_column_list(pg_db: TestDB) -> None:
    await pg_db.create_all(Tenant, Member, Task)

    t = await pg_db.one(pg.insert(Tenant).values(Tenant(slug="acme")).returning(Tenant))
    alice = await pg_db.one(
        pg.insert(Member).values(Member(tenant_id=t.tenant_id, name="Alice")).returning(Member)
    )
    task = await pg_db.one(
        pg.insert(Task)
        .values(Task(tenant_id=t.tenant_id, assignee_member_id=alice.member_id, title="Ship v1"))
        .returning(Task)
    )
    assert task.assignee_member_id == alice.member_id

    # Deleting Alice triggers PG 15 `ON DELETE SET NULL ("assignee_member_id")`:
    # `tenant_id` stays NOT NULL while ONLY `assignee_member_id` becomes NULL!
    await pg_db.execute(pg.delete(Member).where(Member.member_id == alice.member_id))
    after = await pg_db.one(pg.select(Task).where(Task.task_id == task.task_id))
    assert after.tenant_id == t.tenant_id
    assert after.assignee_member_id is None


async def test_using_joins_and_join_lint(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Tenant, Member, Task, ShopOrder, ShopOrderItem, UnindexedNote)

    t = await pg_db.one(pg.insert(Tenant).values(Tenant(slug="beta")).returning(Tenant))
    bob = await pg_db.one(
        pg.insert(Member).values(Member(tenant_id=t.tenant_id, name="Bob")).returning(Member)
    )
    await pg_db.one(
        pg.insert(Task)
        .values(Task(tenant_id=t.tenant_id, assignee_member_id=bob.member_id, title="Review PR"))
        .returning(Task)
    )
    order = await pg_db.one(
        pg.insert(ShopOrder)
        .values(ShopOrder(tenant_id=t.tenant_id, status="paid"))
        .returning(ShopOrder)
    )
    await pg_db.all(
        pg.insert_many(
            ShopOrderItem,
            [
                ShopOrderItem(
                    tenant_id=t.tenant_id,
                    shop_order_id=order.shop_order_id,
                    line_no=1,
                    sku="BOOK-1",
                    amount=Decimal("29.00"),
                ),
                ShopOrderItem(
                    tenant_id=t.tenant_id,
                    shop_order_id=order.shop_order_id,
                    line_no=2,
                    sku="MUG-2",
                    amount=Decimal("12.50"),
                ),
            ],
        ).returning(ShopOrderItem)
    )
    await pg_db.one(
        pg.insert(UnindexedNote)
        .values(UnindexedNote(tenant_id=t.tenant_id, shop_order_id=order.shop_order_id, body="vip"))
        .returning(UnindexedNote)
    )

    # Symmetric composite FK -> emits `INNER JOIN shop_order_item USING (tenant_id, shop_order_id)`!
    q_using = (
        pg.select(ShopOrder)
        .join(ShopOrderItem, require_using=True)
        .columns(ShopOrder.shop_order_id, ShopOrder.status, ShopOrderItem.sku, ShopOrderItem.amount)
        .where(ShopOrder.tenant_id == t.tenant_id)
        .order_by(ShopOrderItem.line_no.asc())
        .tag("composite.order_lines_using")
    )
    lines = await pg_db.all(q_using)
    assert lines == pg_snapshot(name="order_lines_using")
    compiled_using = pg_db._compile(q_using)
    assert "USING (tenant_id, shop_order_id)" in compiled_using.sql

    plan_using = await pg_db.explain(q_using, disable_seqscan=True)
    plan_using.assert_no_seq_scan()
    oi_uq = ShopOrderItem.__pg_resolved_uniques__[0].name
    assert oi_uq is not None
    plan_using.assert_uses_index(oi_uq)

    # Role-named asymmetric FK (`assignee_member_id` -> `member_id`):
    # `require_using=True` fails loudly via JoinLintError; default emits clean `LEFT JOIN ... ON`.
    with pytest.raises(pg.JoinLintError, match="require_using=True"):
        pg.select(Task).join(Member, kind=pg.enums.JoinKind.LEFT, require_using=True)

    q_on = (
        pg.select(Task)
        .join(Member, kind=pg.enums.JoinKind.LEFT)
        .columns(Task.title, Member.name)
        .where(Task.tenant_id == t.tenant_id)
        .tag("composite.tasks_with_assignee")
    )
    assigned = await pg_db.all(q_on)
    assert assigned == [("Review PR", "Bob")]
    plan_on = await pg_db.explain(q_on, disable_seqscan=True)
    plan_on.assert_no_seq_scan()

    # Unindexed FK (`auto_index=False`): blocked by JoinLint until explicitly acknowledged!
    q_unindexed = (
        pg.select(ShopOrder)
        .join(UnindexedNote)
        .columns(ShopOrder.shop_order_id, UnindexedNote.body)
        .where(ShopOrder.tenant_id == t.tenant_id)
    )
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        await pg_db.all(q_unindexed)

    notes = await pg_db.all(q_unindexed.allow_seq_scan(reason="small admin export"))
    assert notes == [(order.shop_order_id, "vip")]
