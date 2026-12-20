from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema


@pytest.mark.integration
async def test_sync_schema_time_numeric_and_quoted_enum_idempotent(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """V7, V9: sync_schema twice with default flags must be a 0-op noop for time/numeric(p)/Role."""
    load_sql_schema(pg_db, pg_info, """CREATE TYPE "Role" AS ENUM ('ADMIN', 'USER');""")

    class ShiftSlot(pg.Table, schema="public"):
        shift_slot_id: pg.Col[int] = pg.pk()
        starts_at: pg.Col[time] = pg.col()
        points: pg.Col[Annotated[Decimal, pg.Numeric(precision=10)]] = pg.col()
        fixed_tag: pg.Col[Annotated[str, pg.CustomType(pg_type="character(5)")]] = pg.col()
        role: pg.Col[Annotated[str, pg.CustomType(pg_type='"Role"')]] = pg.col(default="USER")

    rec1 = await pgm.sync_schema(pg_db, (ShiftSlot,), title="init_shift", schema=pg_db.schema)
    assert rec1 is not None

    # Second sync with default safety flags (no allow_destructive) must be a clean noop.
    rec2 = await pgm.sync_schema(pg_db, (ShiftSlot,), title="noop_shift", schema=pg_db.schema)
    assert rec2 is None


@pytest.mark.integration
async def test_transaction_pooled_catalog_and_ddl_resolve_like_direct_mode(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Poolers drop the `search_path` startup option; enums still resolve and stay unqualified."""
    load_sql_schema(pg_db, pg_info, "CREATE TYPE mood AS ENUM ('calm', 'grumpy');")

    class KeeperShift(pg.Table, schema="public"):
        keeper_shift_id: pg.Col[int] = pg.pk()
        temper: pg.Col[Annotated[str, pg.CustomType(pg_type="mood")]] = pg.col(default="calm")

    # A transaction-mode pool against any server reproduces the pooler's `"$user", public` path.
    pooled = await pg.Pool.connect(
        pg_db.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg.enums.PoolMode.TRANSACTION
    )
    try:
        assert (
            await pgm.sync_schema(pooled, (KeeperShift,), title="init_keeper", schema=pg_db.schema)
            is not None
        )
        assert (
            await pgm.sync_schema(pooled, (KeeperShift,), title="noop_keeper", schema=pg_db.schema)
            is None
        )

        async with pooled.trace() as tr:
            live = await pgm.introspect_schema(pooled, pg_db.schema)
        assert tr.rtts == 2
        assert {c.name: c.pg_type for c in live.tables["keeper_shift"].columns}["temper"] in (
            "mood",
            "public.mood",
        )
    finally:
        await pooled.close()


@pytest.mark.integration
async def test_multiline_literals_survive_ddl_layout_without_drift(pg_db: TestDB) -> None:
    """Line-broken DDL must keep the bytes of a multi-line CHECK literal and column default."""
    house_rule = "No peanuts\nafter midnight"

    @dataclass(frozen=True, kw_only=True, slots=True)
    class RuleMeta:
        kind: str

    class HouseRule(pg.Table, schema="public"):
        house_rule_id: pg.Col[int] = pg.pk()
        rule: pg.Col[str] = pg.col(default=house_rule)
        meta: pg.Col[RuleMeta] = pg.jsonb(default=pg.ServerDefault(sql='\'{"kind":"srv"}\'::jsonb'))

        @classmethod
        def __constraints__(cls) -> tuple[pg.Check, ...]:
            return (pg.Check(cls.rule != f"{house_rule}!"),)

    assert await pgm.sync_schema(pg_db, (HouseRule,), title="init_rule", schema=pg_db.schema)
    assert (
        await pgm.sync_schema(pg_db, (HouseRule,), title="noop_rule", schema=pg_db.schema) is None
    )
    assert (await pgm.plan_migration(pg_db, (HouseRule,), schema=pg_db.schema)).is_empty
    assert (await pgm.check_drift(pg_db, tables=(HouseRule,), schema=pg_db.schema)).in_sync

    row = await pg_db.one(pg.insert(HouseRule).returning(HouseRule))
    assert row.rule == house_rule
    assert row.meta == RuleMeta(kind="srv")
    with pytest.raises(pg.CheckViolationError):
        await pg_db.execute(pg.insert(HouseRule).values(HouseRule(rule=f"{house_rule}!")))


@pytest.mark.integration
async def test_unique_nulls_and_keyword_like_columns_round_trip_without_drift(
    pg_db: TestDB,
) -> None:
    """Both NULLS modes and unquoted unreserved-keyword columns survive create -> introspect."""

    class LockerSlot(pg.Table, schema="public"):
        locker_slot_id: pg.Col[int] = pg.pk()
        name: pg.Col[str]
        type: pg.Col[str]
        key: pg.Col[str | None] = pg.col(unique=pg.enums.UniqueNulls.NOT_DISTINCT, default=None)
        value: pg.Col[str | None] = pg.col(unique=pg.enums.UniqueNulls.DISTINCT, default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Unique(cls.name, cls.value, nulls=pg.enums.UniqueNulls.NOT_DISTINCT),
                pg.Index(cls.type, cls.key, unique=pg.enums.UniqueNulls.NOT_DISTINCT),
            )

    await pg_db.create_all(LockerSlot)
    plan = await pgm.plan_migration(pg_db, (LockerSlot,), schema=pg_db.schema)
    assert plan.ops == ()
    assert await pgm.sync_schema(pg_db, (LockerSlot,), title="noop", schema=pg_db.schema) is None

    first = await pg_db.one(
        pg.insert(LockerSlot)
        .values(LockerSlot(name="tusk", type="locker", key=None, value=None))
        .returning(LockerSlot)
    )
    assert (first.name, first.type) == ("tusk", "locker")
    # NULLS NOT DISTINCT on `key`: a second NULL key collides.
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute(
            pg.insert(LockerSlot).values(LockerSlot(name="trunk", type="hook", key=None))
        )
    updated = await pg_db.one(
        pg.update(LockerSlot)
        .set(value="peanuts")
        .where(LockerSlot.type == "locker")
        .returning(LockerSlot)
    )
    assert updated.value == "peanuts"
