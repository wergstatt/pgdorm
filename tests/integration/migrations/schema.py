from datetime import datetime
from decimal import Decimal
from enum import IntEnum
from typing import Annotated

import pgdorm as pg
import pgdorm.migrate as pgm


class OrderStatus(IntEnum):
    DRAFT = 1
    OPEN = 2


class OrderStatusV2(IntEnum):
    DRAFT = 1
    OPEN = 2
    SHIPPED = 3


class OrderStatusType(pg.TypeTable, enum=OrderStatus):
    order_status_type_id: pg.Col[OrderStatus] = pg.pk()


class Account(pg.Table):
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
    full_name: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CustomerOrder(pg.Table):
    customer_order_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account.account_id, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_id: pg.Col[OrderStatus] = pg.fk(
        OrderStatusType.order_status_type_id, on_delete=pg.enums.OnDelete.RESTRICT
    )
    amount: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
    tax: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
        "amount * 0.1", mode=pg.enums.GeneratedMode.VIRTUAL
    )


Order = CustomerOrder


class RoomBooking(pg.Table):
    room_id: pg.Col[int] = pg.col()
    during: pg.Col[pg.Range[datetime]] = pg.col()
    __constraints__ = (pg.TemporalPrimaryKey(room_id, during),)


class V2:
    class OrderStatusType(pg.TypeTable, enum=OrderStatusV2):
        order_status_type_id: pg.Col[OrderStatusV2] = pg.pk()

    class Account(pg.Table):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
        full_name: pg.Col[str] = pg.col()
        active: pg.Col[bool] = pg.col(default=True)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        nickname: pg.Col[str | None] = pg.col(default=None)
        updated_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        __constraints__ = (pg.Unique(full_name, active),)


class _V2OrderScope:
    class CustomerOrder(pg.Table):
        customer_order_id: pg.Col[int] = pg.pk(default=pg.identity())
        account_id: pg.Col[int] = pg.fk(V2.Account.account_id, on_delete=pg.enums.OnDelete.CASCADE)
        order_status_id: pg.Col[OrderStatusV2] = pg.fk(
            V2.OrderStatusType.order_status_type_id, on_delete=pg.enums.OnDelete.RESTRICT
        )
        amount: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
        tax: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
            "amount * 0.1", mode=pg.enums.GeneratedMode.VIRTUAL
        )
        note: pg.Col[str | None] = pg.col(default=None)
        __constraints__ = (pg.Check(expr_sql="amount >= 0"),)


OrderStatusTypeV2 = V2.OrderStatusType
AccountV2 = V2.Account
OrderV2 = _V2OrderScope.CustomerOrder


class AuditLog(pg.Table):
    audit_log_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int | None] = pg.fk(
        AccountV2.account_id, on_delete=pg.enums.OnDelete.SET_NULL
    )
    action: pg.Col[str] = pg.col()


CLI_APP = pgm.MigrationApp(
    tables=(OrderStatusType, Account, Order),
    schema="public",
)

CLI_MIGRATION_APP = pgm.MigrationApp(
    tables=(OrderStatusType, Account, Order),
    migrations=(
        pgm.Migration(
            version="0001",
            name="add_account_bio",
            ops=(
                pgm.AddColumn(
                    table="account",
                    column=pgm.ColumnSnapshot(name="bio", pg_type="text", nullable=True),
                ),
            ),
        ),
    ),
    schema="public",
)
