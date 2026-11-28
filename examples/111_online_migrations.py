# Zero-downtime online schema evolution with plan_migration, hazards, sync_schema, and drift checks.

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_online_migrations"


class V1:
    class DormBadge(pg.Table):
        dorm_badge_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)
        holder_name: pg.Col[str] = pg.col()


class V2:
    class DormBadge(pg.Table):
        dorm_badge_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)
        holder_name: pg.Col[str] = pg.col()
        rfid_tag: pg.Col[str | None] = pg.col(default=None, unique=True)
        tusk_span_cm: pg.Col[int | None] = pg.col(default=None)

        __constraints__ = (
            pg.Check(
                expr_sql="tusk_span_cm IS NULL OR tusk_span_cm > 0",
                name="badge_tusk_positive",
            ),
        )


async def evolve_schema_online(pool: pg.Pool) -> None:
    # 1. Initial schema sync creates `dorm_badge` and records the migration in `_pgdorm`.
    rec1 = await pgm.sync_schema(pool, (V1.DormBadge,), name="init_badges", version="0001_init")
    assert rec1 is not None
    print(f"applied {rec1.version}: status={rec1.migration_status_id.name}")
    # => applied 0001_init: status=APPLIED

    # Golden rule of schema diffing: immediate re-plan produces zero ops and zero drift.
    replan = await pgm.plan_migration(pool, (V1.DormBadge,))
    drift1 = await pgm.check_drift(pool, tables=(V1.DormBadge,))
    print(f"v1 idempotent={replan.is_empty} in_sync={drift1.in_sync}")
    # => v1 idempotent=True in_sync=True

    # Seed live production data before evolving v1 -> v2.
    await pool.execute(
        pg.insert(V1.DormBadge).values(V1.DormBadge(code="BADGE-01", holder_name="Jumbo Kalahari"))
    )

    # 2. Plan v1 -> v2 online: inspects hazards and expands into online-safe PG 18 steps
    #    (CREATE UNIQUE INDEX CONCURRENTLY + ADD CHECK NOT VALID + VALIDATE CONSTRAINT).
    plan_v2 = await pgm.plan_migration(
        pool,
        (V2.DormBadge,),
        name="add_rfid_and_tusk",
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
        (V2.DormBadge,),
        name="add_rfid_and_tusk",
        version="0002_v2_online",
    )
    assert rec2 is not None
    drift2 = await pgm.check_drift(pool, tables=(V2.DormBadge,))
    print(f"applied {rec2.version}: in_sync={drift2.in_sync}")
    # => applied 0002_v2_online: in_sync=True

    # Existing row survived the online migration intact and accepts the new columns.
    upgraded = await pool.one(
        pg.update(V2.DormBadge)
        .set(rfid_tag="RFID-JUMBO", tusk_span_cm=185)
        .where(V2.DormBadge.code == "BADGE-01")
        .returning(V2.DormBadge)
    )
    print(
        f"live row preserved: {upgraded.holder_name} "
        f"({upgraded.rfid_tag}, {upgraded.tusk_span_cm}cm)"
    )
    # => live row preserved: Jumbo Kalahari (RFID-JUMBO, 185cm)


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
