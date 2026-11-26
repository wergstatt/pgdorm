"""PostgreSQL 19 executable spec: `ON CONFLICT DO SELECT` (and clean PG 18 capability guard)."""

from __future__ import annotations

from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.pg19.schema import Tag


async def test_on_conflict_do_select_or_pg18_capability_guard(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(Tag)

    stmt = (
        pg.insert(Tag)
        .values(Tag(name="postgres"))
        .on_conflict_do_select(Tag.name, for_lock="update")
        .returning(Tag)
        .tag("pg19.get_or_create_tag")
    )

    if not pg_db.is_pg19:
        # On PG 18, pgdorm fails fast before touching the network with a clear capability error!
        with pytest.raises(RuntimeError, match="requires PostgreSQL 19"):
            await pg_db.one(stmt)
        # Meanwhile `ON CONFLICT DO NOTHING` works cleanly on PG 18+:
        first = await pg_db.one(
            pg.insert(Tag)
            .values(Tag(name="postgres"))
            .on_conflict_do_nothing(Tag.name)
            .returning(Tag)
        )
        dup = await pg_db.one_or_none(
            pg.insert(Tag)
            .values(Tag(name="postgres"))
            .on_conflict_do_nothing(Tag.name)
            .returning(Tag)
        )
        assert first == pg_snapshot(name="tag_get_or_create")
        assert dup is None
        return

    # On PostgreSQL 19+: atomic get-or-create in 1 RTT with ZERO dead tuples!
    created = await pg_db.one(stmt)
    existing = await pg_db.one(stmt)
    assert created == existing
    assert created == pg_snapshot(name="tag_get_or_create")
