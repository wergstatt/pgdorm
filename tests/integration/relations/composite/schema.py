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

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.tenant_id, cls.member_id),)


class Task(pg.Table):
    task_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    assignee_member_id: Col[int | None] = pg.col(default=None)
    title: Col[str] = pg.col()

    # PG 15+ `ON DELETE SET NULL ("assignee_member_id")`: keeps NOT NULL `tenant_id`!
    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.tenant_id, cls.assignee_member_id),
                ref_cols=(Member.tenant_id, Member.member_id),
                on_delete=pg.SetNull(cls.assignee_member_id),
            ),
        )


class ShopOrder(pg.Table):
    shop_order_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.fk(Tenant.tenant_id, on_delete=pg.enums.OnDelete.CASCADE)
    status: Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.tenant_id, cls.shop_order_id),)


class ShopOrderItem(pg.Table):
    shop_order_item_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    shop_order_id: Col[int] = pg.col()
    line_no: Col[pg.Int4] = pg.col()
    sku: Col[str] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.tenant_id, cls.shop_order_id, cls.line_no),
            pg.ForeignKey(
                local_refs=(cls.tenant_id, cls.shop_order_id),
                ref_cols=(ShopOrder.tenant_id, ShopOrder.shop_order_id),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )


class UnindexedNote(pg.Table):
    unindexed_note_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    shop_order_id: Col[int] = pg.col()
    body: Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.tenant_id, cls.shop_order_id),
                ref_cols=(ShopOrder.tenant_id, ShopOrder.shop_order_id),
                on_delete=pg.enums.OnDelete.CASCADE,
                auto_index=False,
            ),
        )
