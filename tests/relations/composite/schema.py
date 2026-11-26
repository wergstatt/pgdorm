from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Tenant(pg.Table, name="tenants"):
    tenant_id: Col[int] = pg.pk(default=pg.identity())
    slug: Col[str] = pg.col(unique=True)


class Member(pg.Table, name="members"):
    tenant_id: Col[int] = pg.pk()
    user_id: Col[int] = pg.pk()
    name: Col[str] = pg.col()

    __constraints__ = (pg.ForeignKey((tenant_id,), (Tenant.tenant_id,), on_delete="cascade"),)


class Task(pg.Table, name="tasks"):
    tenant_id: Col[int] = pg.pk()
    task_id: Col[int] = pg.pk()
    assignee_id: Col[int | None] = pg.col(default=None)
    title: Col[str] = pg.col()

    # PG 15+ column-targeted `ON DELETE SET NULL ("assignee_id")`: keeps NOT NULL `tenant_id`!
    __constraints__ = (
        pg.ForeignKey(
            (tenant_id, assignee_id),
            (Member.tenant_id, Member.user_id),
            on_delete=pg.SetNull(assignee_id),
        ),
    )


class Order(pg.Table, name="orders"):
    tenant_id: Col[int] = pg.pk()
    order_id: Col[int] = pg.pk()
    status: Col[str] = pg.col()

    __constraints__ = (pg.ForeignKey((tenant_id,), (Tenant.tenant_id,), on_delete="cascade"),)


class OrderItem(pg.Table, name="order_items"):
    tenant_id: Col[int] = pg.pk()
    order_id: Col[int] = pg.pk()
    line_no: Col[pg.Int4] = pg.pk()
    sku: Col[str] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.col()

    __constraints__ = (
        pg.ForeignKey(
            (tenant_id, order_id),
            (Order.tenant_id, Order.order_id),
            on_delete="cascade",
        ),
    )


class UnindexedNote(pg.Table, name="unindexed_notes"):
    note_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    order_id: Col[int] = pg.col()
    body: Col[str] = pg.col()

    __constraints__ = (
        pg.ForeignKey(
            (tenant_id, order_id),
            (Order.tenant_id, Order.order_id),
            on_delete="cascade",
            auto_index=False,
        ),
    )
