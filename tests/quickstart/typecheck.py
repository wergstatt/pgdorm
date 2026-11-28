from datetime import datetime
from decimal import Decimal
from typing import assert_type
from uuid import UUID, uuid4

import pgdorm as pg
from tests.quickstart.schema import Post, User


def verify_col_and_instance_types() -> None:
    assert_type(User.email, pg.Col[str])
    assert_type(User.balance, pg.Col[Decimal])
    assert_type(Post.author_id, pg.Col[int])

    pred = (User.email == "alice@example.com") & User.bio.is_null() & Post.post_id.in_any([1, 2])
    assert_type(pred, pg.Expr[bool])

    u = User(external_id=uuid4(), email="alice@example.com", display_name="Alice")
    assert_type(u.user_id, int)
    assert_type(u.external_id, UUID)
    assert_type(u.email, str)
    assert_type(u.tags, list[str])
    assert_type(u.balance, Decimal)
    assert_type(u.bio, str | None)
    assert_type(u.created_at, datetime)

    q_sel = pg.select(User).where(pred).order_by(User.user_id.asc()).limit(5).tag("quickstart.sel")
    assert_type(q_sel, pg.Select[User])

    q_ins_raw = pg.insert_many(Post, [Post(author_id=1, title="Hi")])
    assert_type(q_ins_raw, pg.InsertMany[Post])
    q_ins = q_ins_raw.returning(Post)
    assert_type(q_ins, pg.Returning[Post])

    q_upd_raw = pg.update(Post).set(published=True).where(Post.post_id == 1)
    assert_type(q_upd_raw, pg.Update[Post])
    q_upd = q_upd_raw.returning(Post)
    assert_type(q_upd, pg.Returning[Post])

    q_del_raw = pg.delete(Post).where(Post.post_id == 1)
    assert_type(q_del_raw, pg.Delete[Post])
    q_del = q_del_raw.returning(Post)
    assert_type(q_del, pg.Returning[Post])
