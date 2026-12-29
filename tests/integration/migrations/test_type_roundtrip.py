from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema


@pytest.mark.integration
async def test_sync_schema_time_numeric_and_quoted_enum_idempotent(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """V7, V9: sync_schema twice with default flags must be a 0-op noop for time/numeric(p)/Role."""
    load_sql_schema(pg_db, pg_info, """CREATE TYPE "Role" AS ENUM ('ADMIN', 'USER');""")

    class ShiftSlot(pgd.Table, schema="public"):
        shift_slot_id: pgd.Col[int] = pgd.pk()
        starts_at: pgd.Col[time] = pgd.col()
        points: pgd.Col[Annotated[Decimal, pgd.types.Numeric(precision=10)]] = pgd.col()
        fixed_tag: pgd.Col[Annotated[str, pgd.types.CustomType(pg_type="character(5)")]] = pgd.col()
        role: pgd.Col[Annotated[str, pgd.types.CustomType(pg_type='"Role"')]] = pgd.col(
            default="USER"
        )

    rec1 = await pgdm.sync_schema(pg_db, (ShiftSlot,), title="init_shift", schema=pg_db.schema)
    assert rec1 is not None

    # Second sync with default safety flags (no allow_destructive) must be a clean noop.
    rec2 = await pgdm.sync_schema(pg_db, (ShiftSlot,), title="noop_shift", schema=pg_db.schema)
    assert rec2 is None


@pytest.mark.integration
async def test_transaction_pooled_catalog_and_ddl_resolve_like_direct_mode(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Poolers drop the `search_path` startup option; enums still resolve and stay unqualified."""
    load_sql_schema(pg_db, pg_info, "CREATE TYPE mood AS ENUM ('calm', 'grumpy');")

    class KeeperShift(pgd.Table, schema="public"):
        keeper_shift_id: pgd.Col[int] = pgd.pk()
        temper: pgd.Col[Annotated[str, pgd.types.CustomType(pg_type="mood")]] = pgd.col(
            default="calm"
        )

    # A transaction-mode pool against any server reproduces the pooler's `"$user", public` path.
    pooled = await pgd.Pool.connect(
        pg_db.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pgd.enums.PoolMode.TRANSACTION
    )
    try:
        assert (
            await pgdm.sync_schema(pooled, (KeeperShift,), title="init_keeper", schema=pg_db.schema)
            is not None
        )
        assert (
            await pgdm.sync_schema(pooled, (KeeperShift,), title="noop_keeper", schema=pg_db.schema)
            is None
        )

        async with pooled.trace() as tr:
            live = await pgdm.introspect_schema(pooled, pg_db.schema)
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

    class HouseRule(pgd.Table, schema="public"):
        house_rule_id: pgd.Col[int] = pgd.pk()
        rule: pgd.Col[str] = pgd.col(default=house_rule)
        meta: pgd.Col[RuleMeta] = pgd.jsonb(
            default=pgd.ServerDefault(sql='\'{"kind":"srv"}\'::jsonb')
        )

        @classmethod
        def __constraints__(cls) -> tuple[pgd.Check, ...]:
            return (pgd.Check(cls.rule != f"{house_rule}!"),)

    assert await pgdm.sync_schema(pg_db, (HouseRule,), title="init_rule", schema=pg_db.schema)
    assert (
        await pgdm.sync_schema(pg_db, (HouseRule,), title="noop_rule", schema=pg_db.schema) is None
    )
    assert (await pgdm.plan_migration(pg_db, (HouseRule,), schema=pg_db.schema)).is_empty
    assert (await pgdm.check_drift(pg_db, tables=(HouseRule,), schema=pg_db.schema)).in_sync

    row = await pg_db.one(pgd.insert(HouseRule).returning(HouseRule))
    assert row.rule == house_rule
    assert row.meta == RuleMeta(kind="srv")
    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.execute(pgd.insert(HouseRule).values(HouseRule(rule=f"{house_rule}!")))


@pytest.mark.integration
async def test_unique_nulls_and_keyword_like_columns_round_trip_without_drift(
    pg_db: TestDB,
) -> None:
    """Both NULLS modes and unquoted unreserved-keyword columns survive create -> introspect."""

    class LockerSlot(pgd.Table, schema="public"):
        locker_slot_id: pgd.Col[int] = pgd.pk()
        name: pgd.Col[str]
        type: pgd.Col[str]
        key: pgd.Col[str | None] = pgd.col(unique=pgd.enums.UniqueNulls.NOT_DISTINCT, default=None)
        value: pgd.Col[str | None] = pgd.col(unique=pgd.enums.UniqueNulls.DISTINCT, default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Unique(cls.name, cls.value, nulls=pgd.enums.UniqueNulls.NOT_DISTINCT),
                pgd.Index(cls.type, cls.key, unique=pgd.enums.UniqueNulls.NOT_DISTINCT),
            )

    await pg_db.create_all(LockerSlot)
    plan = await pgdm.plan_migration(pg_db, (LockerSlot,), schema=pg_db.schema)
    assert plan.ops == ()
    assert await pgdm.sync_schema(pg_db, (LockerSlot,), title="noop", schema=pg_db.schema) is None

    first = await pg_db.one(
        pgd.insert(LockerSlot)
        .values(LockerSlot(name="tusk", type="locker", key=None, value=None))
        .returning(LockerSlot)
    )
    assert (first.name, first.type) == ("tusk", "locker")
    # NULLS NOT DISTINCT on `key`: a second NULL key collides.
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(LockerSlot).values(LockerSlot(name="trunk", type="hook", key=None))
        )
    updated = await pg_db.one(
        pgd.update(LockerSlot)
        .set(value="peanuts")
        .where(LockerSlot.type == "locker")
        .returning(LockerSlot)
    )
    assert updated.value == "peanuts"
