"""Quickstart domain schema: `User` and `Post` with pure Python types and auto-indexed FK."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col


class User(pg.Table, name="users"):
    id: Col[int] = pg.pk(default=pg.identity())
    external_id: Col[UUID] = pg.col(unique=True)
    email: Col[str] = pg.col(unique=True)
    display_name: Col[Annotated[str, pg.MaxLen(80)]] = pg.col()
    tags: Col[list[str]] = pg.col(default_factory=list)
    balance: Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.col(default=Decimal("0.00"))
    bio: Col[str | None] = pg.col(default=None)
    created_at: Col[datetime] = pg.col(default=pg.now())


class Post(pg.Table, name="posts"):
    id: Col[int] = pg.pk(default=pg.identity())
    author_id: Col[int] = pg.fk(User.id, on_delete="cascade")
    title: Col[str] = pg.col()
    published: Col[bool] = pg.col(default=False)
    views: Col[pg.Int4] = pg.col(default=0)
