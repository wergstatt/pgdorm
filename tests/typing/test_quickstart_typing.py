"""Static typing verification specs checked by `ty`."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import assert_type
from uuid import UUID, uuid4

import pgdorm as pg
from tests.quickstart.schema import Post, User


def verify_col_and_instance_types() -> None:
    # Class attributes are typed `Col[T]` SQL expression handles
    assert_type(User.email, pg.Col[str])
    assert_type(User.balance, pg.Col[Decimal])
    assert_type(Post.author_id, pg.Col[int])

    # Comparisons produce `Expr`, NOT `bool`!
    pred = (User.email == "alice@example.com") & User.bio.is_null()
    assert_type(pred, pg.Expr)

    # Instances expose plain Python field types
    u = User(external_id=uuid4(), email="alice@example.com", display_name="Alice")
    assert_type(u.id, int)
    assert_type(u.external_id, UUID)
    assert_type(u.email, str)
    assert_type(u.tags, list[str])
    assert_type(u.balance, Decimal)
    assert_type(u.bio, str | None)
    assert_type(u.created_at, datetime)

    # Queries preserve target table type
    q = pg.select(User).where(pred).order_by(User.id.asc()).limit(5)
    assert_type(q, pg.Select[User])
