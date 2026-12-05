from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col


class Account(pg.Table, schema="public"):
    account_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()
    created_at: Col[datetime] = pg.col(default=pg.now())


class LedgerEntry(pg.Table, schema="public"):
    ledger_entry_id: Col[int] = pg.pk(default=pg.identity())
    account_id: Col[int] = pg.fk(Account.account_id, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    memo: Col[str] = pg.col()


class AuditEvent(pg.Table, schema="public"):
    audit_event_id: Col[UUID] = pg.pk(default=pg.uuidv7(client_generated=True))
    entity_code: Col[str] = pg.col()
    action: Col[str] = pg.col()
