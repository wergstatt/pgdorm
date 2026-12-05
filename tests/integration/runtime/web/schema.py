from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

import pgdorm as pg
from pgdorm import Col, Jsonb, Range


class InvoiceStatusType(pg.TypeTable, schema="public"):
    DRAFT = 1
    OPEN = 2
    PAID = 3


InvoiceStatus = InvoiceStatusType


class Invoice(pg.Table, schema="public"):
    invoice_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[Annotated[str, pg.MaxLen(length=32)]] = pg.col(unique=True)
    invoice_status_type_id: Col[InvoiceStatusType] = pg.fk(
        InvoiceStatusType,
        default=InvoiceStatusType.DRAFT,
        on_delete=pg.enums.OnDelete.NO_ACTION,
    )
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    discount: Col[int] = pg.col(default=0)
    tax_exempt: Col[bool] = pg.col(default=False)
    note: Col[str | None] = pg.col(default=None)
    billing_window: Col[Range[datetime] | None] = pg.col(default=None)
    meta: Col[Jsonb[dict[str, Any]]] = pg.col(default_factory=dict)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)
    net_amount: Col[Decimal] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.net_amount, cls.amount - cls.discount),)
