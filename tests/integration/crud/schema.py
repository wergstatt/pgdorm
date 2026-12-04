from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col


class Account(pg.Table):
    account_id: Col[int] = pg.pk(default=pg.identity())
    external_id: Col[UUID] = pg.col(unique=True)
    email: Col[str] = pg.col(unique=True)
    display_name: Col[Annotated[str, pg.MaxLen(length=80)]] = pg.col()
    tags: Col[list[str]] = pg.col(default_factory=list)
    balance: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col(
        default=Decimal("0.00")
    )
    bio: Col[str | None] = pg.col(default=None)
    created_at: Col[datetime] = pg.col(default=pg.now())


class Post(pg.Table):
    post_id: Col[int] = pg.pk(default=pg.identity())
    author_account_id: Col[int] = pg.fk(Account.account_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    published: Col[bool] = pg.col(default=False)
    views: Col[pg.Int4] = pg.col(default=0)
