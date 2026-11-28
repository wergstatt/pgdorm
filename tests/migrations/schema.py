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


class OrderStatusType(pg.TypeTable, name="order_status", enum=OrderStatus):
    order_status_id: pg.Col[OrderStatus] = pg.pk()


class Account(pg.Table, name="account"):
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
    full_name: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class Order(pg.Table, name="customer_order"):
    customer_order_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account.account_id, on_delete="cascade")
    order_status_id: pg.Col[OrderStatus] = pg.fk(
        OrderStatusType.order_status_id, on_delete="restrict"
    )
    amount: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
    tax: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
        "amount * 0.1", mode="virtual"
    )


class RoomBooking(pg.Table, name="room_booking"):
    room_id: pg.Col[int] = pg.col()
    during: pg.Col[pg.Range[datetime]] = pg.col()
    __constraints__ = (pg.TemporalPrimaryKey(room_id, during),)


# V2 additive evolution sharing the same PostgreSQL table names.
class OrderStatusTypeV2(pg.TypeTable, name="order_status", enum=OrderStatusV2):
    order_status_id: pg.Col[OrderStatusV2] = pg.pk()


class AccountV2(pg.Table, name="account"):
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
    full_name: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
    nickname: pg.Col[str | None] = pg.col(default=None)
    updated_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
    __constraints__ = (pg.Unique(full_name, active, name="uq_account_name_active"),)


class OrderV2(pg.Table, name="customer_order"):
    customer_order_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(AccountV2.account_id, on_delete="cascade")
    order_status_id: pg.Col[OrderStatusV2] = pg.fk(
        OrderStatusTypeV2.order_status_id, on_delete="restrict"
    )
    amount: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
    tax: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
        "amount * 0.1", mode="virtual"
    )
    note: pg.Col[str | None] = pg.col(default=None)
    __constraints__ = (pg.Check(expr_sql="amount >= 0", name="chk_order_amount_nonneg"),)


class AuditLog(pg.Table, name="audit_log"):
    audit_log_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int | None] = pg.fk(AccountV2.account_id, on_delete="set_null")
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
