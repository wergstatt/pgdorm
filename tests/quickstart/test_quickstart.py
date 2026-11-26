"""Quickstart executable spec: CRUD, UNNEST bulk insert, ANY($1), 1-RTT pipelining, & EXPLAIN."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from testcontainers.community.postgres import PostgresContainer

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.quickstart.schema import Post, User


async def test_insert_and_select_binary_roundtrip(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(User, Post)
    assert pg_db.server_version_num >= 180_000

    alice = await pg_db.one(
        pg.insert(User)
        .values(
            User(
                external_id=uuid4(),
                email="alice@example.com",
                display_name="Alice",
                tags=["rust", "postgres"],
                balance=Decimal("1234.56"),
                bio=None,
            )
        )
        .returning(User)
    )
    assert alice == pg_snapshot
    # Verify true C-level __slots__ (zero per-instance __dict__) and hashable Col descriptors
    assert not hasattr(alice, "__dict__")
    assert len({User.id, User.email}) == 2

    fetched = await pg_db.one_or_none(
        pg.select(User).where((User.email == "alice@example.com") & User.bio.is_null())
    )
    assert fetched == alice


async def test_bulk_unnest_insert_in_any_update_and_delete(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(User, Post)

    alice = await pg_db.one(
        pg.insert(User)
        .values(User(external_id=uuid4(), email="a@example.com", display_name="Alice"))
        .returning(User)
    )

    # Bulk insert via PostgreSQL `UNNEST(...) WITH ORDINALITY` (1 fixed SQL & ordered RETURNING!)
    created = await pg_db.all(
        pg.insert_many(
            Post,
            [
                Post(author_id=alice.id, title="Intro", published=True, views=10),
                Post(author_id=alice.id, title="Draft", published=False, views=0),
                Post(author_id=alice.id, title="Pipelining", published=True, views=250),
                Post(author_id=alice.id, title="PG18", published=True, views=95),
            ],
        )
        .returning(Post)
        .tag("quickstart.bulk_insert_posts")
    )
    assert created == pg_snapshot(name="created_posts")

    # Filter with `= ANY($1::int8[])` (never variable-length `IN (...)`)
    selected = await pg_db.all(
        pg.select(Post)
        .where(Post.id.in_any([created[0].id, created[2].id]))
        .order_by(Post.views.desc())
        .tag("quickstart.posts_by_ids")
    )
    assert selected == pg_snapshot(name="selected_posts")

    # UPDATE ... RETURNING
    updated = await pg_db.one(
        pg.update(Post)
        .set(published=True, views=42)
        .where(Post.id == created[1].id)
        .returning(Post)
        .tag("quickstart.publish_draft")
    )
    assert updated == pg_snapshot(name="updated_post")

    # DELETE ... RETURNING
    deleted = await pg_db.one(
        pg.delete(Post)
        .where(Post.id == created[0].id)
        .returning(Post)
        .tag("quickstart.delete_post")
    )
    assert deleted == pg_snapshot(name="deleted_post")
    remaining = await pg_db.all(pg.select(Post).order_by(Post.id.asc()))
    assert [p.id for p in remaining] == [2, 3, 4]


async def test_single_rtt_pipeline_and_warm_prepared_cache(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(User, Post)

    alice = await pg_db.one(
        pg.insert(User)
        .values(User(external_id=uuid4(), email="pipe@example.com", display_name="Piper"))
        .returning(User)
    )
    await pg_db.all(
        pg.insert_many(
            Post,
            [
                Post(author_id=alice.id, title="One", published=True, views=100),
                Post(author_id=alice.id, title="Two", published=True, views=200),
            ],
        ).returning(Post)
    )

    # Cold pipeline: 2 separate statements flushed in ONE PostgreSQL network round-trip!
    async with pg_db.trace() as cold, pg_db.pipeline() as pipe:
        user_h = pipe.add(pg.select(User).where(User.id == alice.id).tag("quickstart.get_user"))
        posts_h = pipe.add(
            pg.select(Post)
            .where(Post.author_id == alice.id)
            .order_by(Post.views.desc())
            .tag("quickstart.posts_by_author")
        )

    assert user_h.one() == pg_snapshot(name="pipelined_user")
    assert posts_h.all() == pg_snapshot(name="pipelined_posts")
    assert cold == pg_snapshot(name="pipeline_trace")
    # Critical invariants remain explicit assertions (never hidden only in snapshots!)
    assert cold.rtts == 1
    assert cold.statement_count == 2

    # Warm pipeline: 1 RTT AND 100% prepared-statement cache hits (zero Parse messages!)
    async with pg_db.trace() as warm, pg_db.pipeline() as pipe:
        pipe.add(pg.select(User).where(User.id == alice.id).tag("quickstart.get_user"))
        pipe.add(
            pg.select(Post)
            .where(Post.author_id == alice.id)
            .order_by(Post.views.desc())
            .tag("quickstart.posts_by_author")
        )

    assert warm.rtts == 1
    assert warm.statement_count == 2
    assert warm.all_prepared_cache_hits


async def test_auto_fk_index_is_used_by_pg_planner(
    pg_db: TestDB,
    pg_container: tuple[PostgresContainer, PgContainerInfo],
    request: pytest.FixtureRequest,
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
    assert "idx_posts_author_id" in set(out.decode().strip().splitlines())

    alice = await pg_db.one(
        pg.insert(User)
        .values(User(external_id=uuid4(), email="plan@example.com", display_name="Planner"))
        .returning(User)
    )
    await pg_db.all(
        pg.insert_many(
            Post,
            [Post(author_id=alice.id, title="Indexed", published=True, views=10)],
        ).returning(Post)
    )

    q_by_author = (
        pg.select(Post)
        .where(Post.author_id == alice.id)
        .order_by(Post.views.desc())
        .tag("quickstart.posts_by_author")
    )
    q_by_ids = pg.select(Post).where(Post.id.in_any([1, 2])).tag("quickstart.posts_by_ids")
    q_bulk = (
        pg.insert_many(
            Post,
            [Post(author_id=alice.id, title="Bulk", published=False, views=1)],
        )
        .returning(Post)
        .tag("quickstart.bulk_insert_posts")
    )

    # `disable_seqscan=True` proves structurally that PG 18 uses our auto-created FK index!
    plan_author = await pg_db.explain(q_by_author, disable_seqscan=True)
    plan_author.assert_no_seq_scan()
    plan_author.assert_uses_index("idx_posts_author_id")

    plan_ids = await pg_db.explain(q_by_ids, disable_seqscan=True)
    plan_ids.assert_no_seq_scan()
    plan_ids.assert_uses_index("posts_pkey")

    plan_bulk = await pg_db.explain(q_bulk, disable_seqscan=True)

    # Sync/verify tests/quickstart/README.md + schema.svg on PG 18 baseline
    if info.major_version == 18:
        readme_md, schema_svg = render_scenario_readme(
            title="Quickstart — Pure Python Types, Binary Wire, `UNNEST` & 1-RTT Pipelining",
            overview=(
                "Defines `User` and `Post` with standard Python types (`str`, `int`, `UUID`, "
                "`Decimal`, `list[str]`, `datetime`), automatic FK indexing "
                "(`idx_posts_author_id`), ordered `UNNEST` bulk inserts, `= ANY($1)` predicates, "
                "and 1-RTT pipelining."
            ),
            tables=[User, Post],
            records=[
                SpecRecord("posts_by_author", plan_author.sql, 1, plan_author.summary()),
                SpecRecord("posts_by_ids", plan_ids.sql, 1, plan_ids.summary()),
                SpecRecord("bulk_insert_posts", plan_bulk.sql, 1, plan_bulk.summary()),
            ],
            test_file="test_quickstart.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
