from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Tenant(pg.Table):
    tenant_id: Col[int] = pg.pk(default=pg.identity())
    slug: Col[str] = pg.col(unique=True)


class Member(pg.Table):
    member_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.fk(Tenant.tenant_id, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str] = pg.col()

    __constraints__ = (pg.Unique(tenant_id, member_id),)


class Task(pg.Table):
    task_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    assignee_id: Col[int | None] = pg.col(default=None)
    title: Col[str] = pg.col()

    # PG 15+ column-targeted `ON DELETE SET NULL ("assignee_id")`: keeps NOT NULL `tenant_id`!
    __constraints__ = (
        pg.ForeignKey(
            local_refs=(tenant_id, assignee_id),
            ref_cols=(Member.tenant_id, Member.member_id),
            on_delete=pg.SetNull(assignee_id),
        ),
    )


class Order(pg.Table):
    order_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.fk(Tenant.tenant_id, on_delete=pg.enums.OnDelete.CASCADE)
    status: Col[str] = pg.col()

    __constraints__ = (pg.Unique(tenant_id, order_id),)


class OrderItem(pg.Table):
    order_item_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    order_id: Col[int] = pg.col()
    line_no: Col[pg.Int4] = pg.col()
    sku: Col[str] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()

    __constraints__ = (
        pg.Unique(tenant_id, order_id, line_no),
        pg.ForeignKey(
            local_refs=(tenant_id, order_id),
            ref_cols=(Order.tenant_id, Order.order_id),
            on_delete=pg.enums.OnDelete.CASCADE,
        ),
    )


class UnindexedNote(pg.Table):
    unindexed_note_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    order_id: Col[int] = pg.col()
    body: Col[str] = pg.col()

    __constraints__ = (
        pg.ForeignKey(
            local_refs=(tenant_id, order_id),
            ref_cols=(Order.tenant_id, Order.order_id),
            on_delete=pg.enums.OnDelete.CASCADE,
            auto_index=False,
        ),
    )
