"""Pipelining & Transaction executable spec schema."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col


class Account(pg.Table, name="accounts"):
    """Multi-tenant ledger account protected by PostgreSQL Row-Level Security."""

    id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str] = pg.col()
    code: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()
    created_at: Col[datetime] = pg.col(default=pg.now())


class LedgerEntry(pg.Table, name="ledger_entries"):
    """Child ledger line referencing `Account` (auto-indexed FK)."""

    id: Col[int] = pg.pk(default=pg.identity())
    account_id: Col[int] = pg.fk(Account.id, on_delete="cascade")
    amount: Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.col()
    memo: Col[str] = pg.col()


class AuditEvent(pg.Table, name="audit_events"):
    """Client-side UUIDv7 audit log written in the same 1-RTT pipeline."""

    id: Col[UUID] = pg.pk(default=pg.uuidv7(client_generated=True))
    entity_code: Col[str] = pg.col()
    action: Col[str] = pg.col()
