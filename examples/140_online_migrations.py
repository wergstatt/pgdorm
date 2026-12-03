# Zero-downtime online schema evolution with plan_migration, hazards, sync_schema, and drift checks.

import asyncio
from datetime import date, datetime
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from schema import (
    DATABASE_URL,
    Country,
    Email,
    Guest,
    LoyaltyTier,
    LoyaltyTierType,
    Species,
    SpeciesType,
    StayPreferences,
)

SCHEMA = "ex_online_migrations"

V1_TABLES: tuple[type[pg.Table], ...] = (SpeciesType, LoyaltyTierType, Guest)


class V2:
    class Guest(pg.Table):
        guest_id: Col[int] = pg.pk(default=pg.identity())
        public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: Col[Email] = pg.col(unique=True)
        first_name: Col[str]
        last_name: Col[str]
        full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species: Col[Species] = pg.fk(SpeciesType, default=Species.SAVANNA)
        phone: Col[str | None] = pg.col(default=None)
        country: Col[Country | None] = pg.col(default=None)
        birth_date: Col[date | None] = pg.col(default=None)
        loyalty_tier: Col[LoyaltyTier] = pg.fk(LoyaltyTierType, default=LoyaltyTier.CALF)
        peanut_points: Col[int] = pg.col(default=0)
        preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
        marketing_opt_in: Col[bool] = pg.col(default=False)
        created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        badge_code: Col[str | None] = pg.col(default=None, unique=True)
        tusk_span_cm: Col[int | None] = pg.col(default=None)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Check(cls.tusk_span_cm.is_null() | (cls.tusk_span_cm > 0)),
            )


V2_TABLES: tuple[type[pg.Table], ...] = (SpeciesType, LoyaltyTierType, V2.Guest)


async def evolve_schema_online(pool: pg.Pool) -> None:
    # 1. Initial schema sync creates canonical `guest` (+ lookup tables) and records in `_pgdorm`.
    rec1 = await pgm.sync_schema(pool, V1_TABLES, name="init_guests", version="0001_init")
    assert rec1 is not None
    print(f"applied {rec1.version}: status={rec1.migration_status_id.name}")
    # => applied 0001_init: status=APPLIED

    # Golden rule of schema diffing: immediate re-plan produces zero ops and zero drift.
    replan = await pgm.plan_migration(pool, V1_TABLES)
    drift1 = await pgm.check_drift(pool, tables=V1_TABLES)
    print(f"v1 idempotent={replan.is_empty} in_sync={drift1.in_sync}")
    # => v1 idempotent=True in_sync=True

    # Seed live production data before evolving v1 -> v2.
    await pool.execute(
        pg.insert(Guest).values(
            Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari")
        )
    )

    # 2. Plan v1 -> v2 online: inspects hazards and expands into online-safe steps
    #    (CREATE UNIQUE INDEX CONCURRENTLY + ADD CHECK NOT VALID + VALIDATE CONSTRAINT).
    plan_v2 = await pgm.plan_migration(
        pool,
        V2_TABLES,
        name="add_badge_and_tusk",
        version="0002_v2_online",
    )
    sqls = [step.sql for step in plan_v2.steps if step.sql]
    has_concurrent_idx = any("CREATE UNIQUE INDEX CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"v2 plan: destructive={plan_v2.has_destructive}, "
        f"concurrent_idx={has_concurrent_idx}, not_valid={has_not_valid}, validate={has_validate}"
    )
    # => v2 plan: destructive=False, concurrent_idx=True, not_valid=True, validate=True

    rec2 = await pgm.sync_schema(
        pool,
        V2_TABLES,
        name="add_badge_and_tusk",
        version="0002_v2_online",
    )
    assert rec2 is not None
    drift2 = await pgm.check_drift(pool, tables=V2_TABLES)
    print(f"applied {rec2.version}: in_sync={drift2.in_sync}")
    # => applied 0002_v2_online: in_sync=True

    # Existing row survived the online migration intact and accepts the new columns.
    upgraded = await pool.one(
        pg.update(V2.Guest)
        .set(badge_code="BADGE-JUMBO", tusk_span_cm=185)
        .where(V2.Guest.email == "jumbo@savanna.org")
        .returning(V2.Guest)
    )
    print(
        f"live row preserved: {upgraded.full_name} "
        f"({upgraded.badge_code}, {upgraded.tusk_span_cm}cm)"
    )
    # => live row preserved: Jumbo Kalahari (BADGE-JUMBO, 185cm)


async def run(pool: pg.Pool) -> None:
    await evolve_schema_online(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
