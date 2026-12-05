from datetime import datetime
from decimal import Decimal
from typing import Annotated

import pgdorm as pg
import pgdorm.migrate as pgm


class OrderStatusType(pg.TypeTable, schema="public"):
    DRAFT = 1
    OPEN = 2


OrderStatus = OrderStatusType


class Account(pg.Table, schema="public"):
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
    full_name: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CustomerOrder(pg.Table, schema="public"):
    customer_order_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account.account_id, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(
        OrderStatusType, on_delete=pg.enums.OnDelete.RESTRICT
    )
    amount: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
    tax: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
        mode=pg.enums.GeneratedMode.VIRTUAL
    )

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.tax, cls.amount * Decimal("0.1")),)


Order = CustomerOrder


class RoomBooking(pg.Table, schema="public"):
    room_id: pg.Col[int] = pg.col()
    during: pg.Col[pg.Range[datetime]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.during),)


class V2:
    class OrderStatusType(pg.TypeTable, schema="public"):
        DRAFT = 1
        OPEN = 2
        SHIPPED = 3

    class Account(pg.Table, schema="public"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
        full_name: pg.Col[str] = pg.col()
        active: pg.Col[bool] = pg.col(default=True)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        nickname: pg.Col[str | None] = pg.col(default=None)
        updated_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.full_name, cls.active),)


OrderStatusV2 = V2.OrderStatusType


class _V2OrderScope:
    class CustomerOrder(pg.Table, schema="public"):
        customer_order_id: pg.Col[int] = pg.pk(default=pg.identity())
        account_id: pg.Col[int] = pg.fk(V2.Account.account_id, on_delete=pg.enums.OnDelete.CASCADE)
        order_status_type_id: pg.Col[OrderStatusV2] = pg.fk(
            V2.OrderStatusType, on_delete=pg.enums.OnDelete.RESTRICT
        )
        amount: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
        tax: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
            mode=pg.enums.GeneratedMode.VIRTUAL
        )
        note: pg.Col[str | None] = pg.col(default=None)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.tax, cls.amount * Decimal("0.1")),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.amount >= Decimal(0)),)


OrderStatusTypeV2 = V2.OrderStatusType
AccountV2 = V2.Account
OrderV2 = _V2OrderScope.CustomerOrder


class AuditLog(pg.Table, schema="public"):
    audit_log_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int | None] = pg.fk(
        AccountV2.account_id, on_delete=pg.enums.OnDelete.SET_NULL
    )
    action: pg.Col[str] = pg.col()


CLI_APP = pgm.MigrationApp(
    schemas=("public",),
    tables=(OrderStatusType, Account, Order),
    schema="public",
)

CLI_MIGRATION_APP = pgm.MigrationApp(
    schemas=("public",),
    tables=(OrderStatusType, Account, Order),
    migrations=(
        pgm.Migration(
            version="20990101_aaaaaa",
            title="add_account_bio",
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
