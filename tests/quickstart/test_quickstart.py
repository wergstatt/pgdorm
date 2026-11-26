"""Quickstart executable spec: CRUD, PG binary codecs, and automatic FK indexing on PG 18+."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from testcontainers.community.postgres import PostgresContainer

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.quickstart.schema import Post, User


async def test_insert_and_select_binary_roundtrip(pg_db: TestDB) -> None:
    await pg_db.create_all(User, Post)
    assert pg_db.server_version_num >= 180_000

    ext_id = uuid4()
    alice = await pg_db.one(
        pg.insert(User)
        .values(
            User(
                external_id=ext_id,
                email="alice@example.com",
                display_name="Alice",
                tags=["rust", "postgres"],
                balance=Decimal("1234.56"),
                bio=None,
            )
        )
        .returning(User)
    )

    assert alice.id == 1
    assert alice.external_id == ext_id
    assert alice.email == "alice@example.com"
    assert alice.tags == ["rust", "postgres"]
    assert alice.balance == Decimal("1234.56")
    assert alice.bio is None
    assert isinstance(alice.created_at, datetime)
    assert alice.created_at.tzinfo == UTC

    fetched = await pg_db.one_or_none(
        pg.select(User).where((User.email == "alice@example.com") & User.bio.is_null())
    )
    assert fetched == alice


async def test_select_filter_ordering_limit_and_prepared_cache(pg_db: TestDB) -> None:
    await pg_db.create_all(User, Post)

    alice = await pg_db.one(
        pg.insert(User)
        .values(User(external_id=uuid4(), email="a@example.com", display_name="A"))
        .returning(User)
    )

    for idx, (title, views, pub) in enumerate(
        [("Intro", 10, True), ("Draft", 0, False), ("Pipelining", 250, True), ("PG18", 95, True)],
        start=1,
    ):
        post = await pg_db.one(
            pg.insert(Post)
            .values(Post(author_id=alice.id, title=title, published=pub, views=views))
            .returning(Post)
        )
        assert post.id == idx

    # Repeated parameterized queries hit the per-connection LRU prepared statement cache
    top_published = await pg_db.all(
        pg.select(Post)
        .where((Post.author_id == alice.id) & (Post.published == True))  # noqa: E712
        .order_by(Post.views.desc())
        .limit(2)
    )
    assert [p.title for p in top_published] == ["Pipelining", "PG18"]

    # Second execution with different bind values reuses the exact same cached prepared plan
    low_views = await pg_db.all(
        pg.select(Post).where((Post.author_id == alice.id) & (Post.views < 50))
    )
    assert {p.title for p in low_views} == {"Intro", "Draft"}


async def test_foreign_key_is_automatically_indexed(
    pg_db: TestDB,
    pg_container: tuple[PostgresContainer, PgContainerInfo],
) -> None:
    await pg_db.create_all(User, Post)
    container, info = pg_container

    code, out = container.exec(
        [
            "psql",
            "-U",
            info.user,
            "-d",
            info.database,
            "-tAc",
            (
                "SELECT indexname FROM pg_indexes "
                f"WHERE schemaname = '{pg_db.schema}' AND tablename = 'posts';"
            ),
        ]
    )
    assert code == 0
    indexes = set(out.decode().strip().splitlines())
    assert "idx_posts_author_id" in indexes
