from datetime import datetime
from decimal import Decimal
from typing import Annotated

import pgdorm as pgd
import pgdorm.migrate as pgdm


class OrderStatusType(pgd.TypeTable, schema="public"):
    DRAFT = 1
    OPEN = 2


OrderStatus = OrderStatusType


class Account(pgd.Table, schema="public"):
    account_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[Annotated[str, pgd.types.MaxLen(length=120)]] = pgd.col(unique=True)
    full_name: pgd.Col[str] = pgd.col()
    active: pgd.Col[bool] = pgd.col(default=True)
    created_at: pgd.Col[datetime] = pgd.col(default=pgd.fn.now(), server_managed=True)


class CustomerOrder(pgd.Table, schema="public"):
    customer_order_id: pgd.Col[int] = pgd.pk()
    account_id: pgd.Col[int] = pgd.fk(Account.account_id, on_delete=pgd.enums.OnDelete.CASCADE)
    order_status_type_id: pgd.Col[OrderStatusType] = pgd.fk(
        OrderStatusType, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    amount: pgd.Col[Annotated[Decimal, pgd.types.Numeric(precision=10, scale=2)]] = pgd.col()
    tax: pgd.Col[Annotated[Decimal, pgd.types.Numeric(precision=10, scale=2)]] = pgd.generated(
        mode=pgd.enums.GeneratedMode.VIRTUAL
    )

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.tax, cls.amount * Decimal("0.1")),)


Order = CustomerOrder


class V2:
    class OrderStatusType(pgd.TypeTable, schema="public"):
        DRAFT = 1
        OPEN = 2
        SHIPPED = 3

    class Account(pgd.Table, schema="public"):
        account_id: pgd.Col[int] = pgd.pk()
        email: pgd.Col[Annotated[str, pgd.types.MaxLen(length=120)]] = pgd.col(unique=True)
        full_name: pgd.Col[str] = pgd.col()
        active: pgd.Col[bool] = pgd.col(default=True)
        created_at: pgd.Col[datetime] = pgd.col(default=pgd.fn.now(), server_managed=True)
        nickname: pgd.Col[str | None] = pgd.col(default=None)
        updated_at: pgd.Col[datetime] = pgd.col(default=pgd.fn.now(), server_managed=True)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Unique(cls.full_name, cls.active),)


OrderStatusV2 = V2.OrderStatusType


class _V2OrderScope:
    class CustomerOrder(pgd.Table, schema="public"):
        customer_order_id: pgd.Col[int] = pgd.pk()
        account_id: pgd.Col[int] = pgd.fk(
            V2.Account.account_id, on_delete=pgd.enums.OnDelete.CASCADE
        )
        order_status_type_id: pgd.Col[OrderStatusV2] = pgd.fk(
            V2.OrderStatusType, on_delete=pgd.enums.OnDelete.RESTRICT
        )
        amount: pgd.Col[Annotated[Decimal, pgd.types.Numeric(precision=10, scale=2)]] = pgd.col()
        tax: pgd.Col[Annotated[Decimal, pgd.types.Numeric(precision=10, scale=2)]] = pgd.generated(
            mode=pgd.enums.GeneratedMode.VIRTUAL
        )
        note: pgd.Col[str | None] = pgd.col(default=None)

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.tax, cls.amount * Decimal("0.1")),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Check(cls.amount >= Decimal(0)),)


OrderStatusTypeV2 = V2.OrderStatusType
AccountV2 = V2.Account
OrderV2 = _V2OrderScope.CustomerOrder


class AuditLog(pgd.Table, schema="public"):
    audit_log_id: pgd.Col[int] = pgd.pk()
    account_id: pgd.Col[int | None] = pgd.fk(
        AccountV2.account_id, on_delete=pgd.enums.OnDelete.SET_NULL
    )
    action: pgd.Col[str] = pgd.col()


CLI_APP = pgdm.MigrationApp(
    schemas=("public",),
    tables=(OrderStatusType, Account, Order),
    schema="public",
)

CLI_MIGRATION_APP = pgdm.MigrationApp(
    schemas=("public",),
    tables=(OrderStatusType, Account, Order),
    migrations=(
        pgdm.Migration(
            version="20990101_aaaaaa",
            title="add_account_bio",
            ops=(
                pgdm.AddColumn(
                    table="account",
                    column=pgdm.ColumnSnapshot(name="bio", pg_type="text", nullable=True),
                ),
            ),
        ),
    ),
    schema="public",
)
