# Zero-downtime online schema evolution with plan_migration, sync_schema, CONCURRENTLY & NOT VALID.

import asyncio

import pgdorm as pgd
import pgdorm.migrate as pgdm
from schema import (
    DATABASE_URL,
    Guest,
    LoyaltyTierType,
    SpeciesType,
)

SCHEMA = "ex_online_migrations"

BASE_TABLES: tuple[pgd.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


async def evolve_schema_online(pool: pgd.Pool) -> None:
    # 1. Initial schema sync creates canonical `guest` (+ lookup tables) and records in `_pgdorm`.
    target = pgdm.MigrationTarget(tables=BASE_TABLES, schema="desk", schemas=("core", "desk"))
    rec1 = await pgdm.sync_schema(pool, target, title="init_guests")
    assert rec1 is not None
    print(f"applied {rec1.slug}: status={rec1.migration_status_type_id.name}")
    # => applied <UTC_VER>_init_guests: status=APPLIED

    # Golden rule of schema diffing: immediate re-plan produces zero ops and zero drift.
    replan = await pgdm.plan_migration(pool, target)
    drift1 = await pgdm.check_drift(pool, tables=target, schema="desk")
    print(f"v1 idempotent={replan.is_empty} in_sync={drift1.in_sync}")
    # => v1 idempotent=True in_sync=True

    # Seed live production data before evolving `desk.guest` online.
    await pool.execute(
        pgd.insert(Guest).values(
            Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari")
        )
    )

    # 2. Author a self-contained online migration (the exact shape `pgdorm migration render` emits
    #    after editing `Guest` in `models.py` — no duplicated `V2` model wrapper required).
    m_evolve = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_badge_and_tusk",
        ops=(
            pgdm.AddColumn(
                table="desk.guest",
                column=pgdm.ColumnSnapshot(name="badge_code", pg_type="TEXT", nullable=True),
            ),
            pgdm.AddColumn(
                table="desk.guest",
                column=pgdm.ColumnSnapshot(name="tusk_span_cm", pg_type="BIGINT", nullable=True),
            ),
            pgdm.CreateIndex(
                table="desk.guest",
                index=pgdm.IndexSnapshot(
                    name="uq__guest__badge_code",
                    columns=("badge_code",),
                    unique=True,
                    nulls_not_distinct=False,
                ),
            ),
            pgdm.AddCheck(
                table="desk.guest",
                check=pgdm.CheckSnapshot(
                    name="ck__guest__tusk_positive",
                    expr_sql="tusk_span_cm IS NULL OR tusk_span_cm > 0",
                ),
            ),
        ),
    )

    # Compile online plan: expands into CONCURRENTLY index + NOT VALID check + VALIDATE CONSTRAINT.
    plan_v2 = pgdm.compile_plan(m_evolve.ops, schema="desk", title=m_evolve.title, online=True)
    sqls = [step.sql for step in plan_v2.steps if step.sql]
    has_concurrent_idx = any("CREATE UNIQUE INDEX CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"online plan: destructive={plan_v2.has_destructive}, "
        f"concurrent_idx={has_concurrent_idx}, not_valid={has_not_valid}, validate={has_validate}"
    )
    # => online plan: destructive=False, concurrent_idx=True, not_valid=True, validate=True

    # Apply online with lock-timeout retries so brief ACCESS EXCLUSIVE locks never stall traffic.
    applied = await pgdm.upgrade_schema(
        pool,
        (m_evolve,),
        schema="desk",
        policy=pgdm.MigrationPolicy(
            schemas=("core", "desk"),
            lock_policy=pgdm.LockPolicy(lock_timeout="2s", lock_retries=3),
        ),
    )
    assert len(applied) == 1
    print(f"applied {applied[0].slug}: status={applied[0].migration_status_type_id.name}")
    # => applied <UTC_VER>_add_badge_and_tusk: status=APPLIED

    # Query the evolved table using SnapshotTables built from live catalog introspection
    # (no copy-pasted V2 Table class needed).
    live = await pgdm.introspect_schema(pool, "desk")
    hist = pgdm.SnapshotTables(live)
    guest_tbl = hist.table("guest", schema="desk")
    full_name, badge_code, tusk_span_cm = await pool.one(
        pgd.update(guest_tbl)
        .set(badge_code="BADGE-JUMBO", tusk_span_cm=185)
        .where(hist.col("guest", "email", schema="desk") == "jumbo@savanna.org")
        .returning(
            hist.col("guest", "full_name", schema="desk"),
            hist.col("guest", "badge_code", schema="desk"),
            hist.col("guest", "tusk_span_cm", schema="desk"),
        )
    )
    print(f"live row preserved: {full_name} ({badge_code}, {tusk_span_cm}cm)")
    # => live row preserved: Jumbo Kalahari (BADGE-JUMBO, 185cm)


async def run(pool: pgd.Pool) -> None:
    await evolve_schema_online(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
