# Self-healing invalid index / unvalidated constraint recovery and PgBouncer-safe lease locks.

import asyncio
from datetime import UTC, datetime, timedelta

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_locks_pgbouncer_recovery"


class V1:
    class DormTag(pg.Table):
        dorm_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str] = pg.col()
        label: pg.Col[str | None] = pg.col(default=None)


class V2:
    class DormTag(pg.Table):
        dorm_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str] = pg.col()
        label: pg.Col[str] = pg.col()


class V3:
    class DormTag(pg.Table):
        dorm_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str] = pg.col()
        label: pg.Col[str] = pg.col()
        color: pg.Col[str | None] = pg.col(default=None)


async def recover_invalid_index_and_constraint(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, (V1.DormTag,), version="0001_init", name="init_tags")
    await pool.execute(
        pg.insert_many(
            V1.DormTag,
            [
                V1.DormTag(slug="quiet", label="Quiet Wing"),
                V1.DormTag(slug="quiet", label="Duplicate Wing"),
            ],
        )
    )

    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgm.apply_ddl(
            pool,
            pgm.create_index(
                V1.DormTag, V1.DormTag.slug, name="idx_dorm_tag_slug_bad", unique=True
            ),
            online=True,
        )
    except pg.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    nn_plan = pgm.compile_plan(
        [pgm.set_not_null(V1.DormTag.label, constraint_name="dorm_tag_label_not_null")],
        schema=schema_name,
        online=True,
    )
    await pgm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgm.check_drift(pool, tables=(V1.DormTag,))
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('dorm_tag', 'idx_dorm_tag_slug_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('dorm_tag', 'dorm_tag_label_not_null'),)

    # Fix duplicate data, then plan + sync: pgdorm drops the invalid index and validates NOT NULL!
    await pool.execute(pg.delete(V1.DormTag).where(V1.DormTag.dorm_tag_id == 2))
    plan = await pgm.plan_migration(pool, (V2.DormTag,), version="0002_recover", name="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint']

    await pgm.sync_schema(
        pool, (V2.DormTag,), version="0002_recover", name="recover", allow_drift=True
    )
    clean = await pgm.check_drift(pool, tables=(V2.DormTag,))
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()


async def pgbouncer_lease_lock_and_reclaim(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdorm.migration.
    await pool.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=schema_name,
                version="0003_active_lease",
                name="other_runner",
                migration_mode_id=pgm.MigrationModeEnum.SYNC,
                migration_status_id=pgm.MigrationStatusEnum.RUNNING,
                checksum="lease-demo",
                ops_json=[],
                schema_snapshot={},
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgm.sync_schema(pool, (V3.DormTag,), version="0003_contend")
    except pgm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == schema_name)
            & (pgm.MigrationRecord.version == "0003_active_lease")
        )
    )
    rec = await pgm.sync_schema(pool, (V3.DormTag,), version="0003_reclaimed", name="add_color")
    assert rec is not None
    print(f"lease reclaimed -> {rec.version} status={rec.migration_status_id.name}")
    # => lease reclaimed -> 0003_reclaimed status=APPLIED


async def run(pool: pg.Pool) -> None:
    await recover_invalid_index_and_constraint(pool)
    await pgbouncer_lease_lock_and_reclaim(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
