# Cookbook: 1-RTT set-oriented bulk reconciliation with pg_temp staging, MERGE, and NOT ENFORCED.

import asyncio
from datetime import date

from pydantic import BaseModel

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.typing as pgt
from _seed import seed_lisbon_dorm
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Dormitory,
    Guest,
    Species,
    StageGuestFeed,
)

SCHEMA = "ex_cookbook_bulk_reconciliation_staging"


class ReconciliationBatch(pg.Table, schema="desk"):
    reconciliation_batch_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int] = pg.fk(
        Dormitory, on_delete=pg.enums.OnDelete.CASCADE, options=pg.FkOptions(enforced=False)
    )
    batch_code: pg.Col[str] = pg.col(unique=True)
    row_count: pg.Col[int] = pg.col(default=0)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Check(cls.row_count >= 0, enforced=False),)


class ReconciliationDelta(BaseModel):
    merge_action: str
    email: str
    last_name: str | None
    peanut_points: int


async def reconcile_guest_feed(pool: pg.Pool) -> int:
    # Build the inbound OTA batch and stage it for 1-RTT MERGE + point clamping.
    feed_rows = [
        StageGuestFeed(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari-Okavango",
            species_type_id=Species.SAVANNA,
            country="BW",
            peanut_points=1500,
        ),
        StageGuestFeed(
            email="nala@serengeti.org",
            first_name="Nala",
            last_name="Serengeti",
            species_type_id=Species.SAVANNA,
            country="TZ",
            peanut_points=250,
        ),
    ]

    # Hydrate MERGE ... RETURNING deltas directly into typed ReconciliationDelta Pydantic models.
    merge_stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            last_name=StageGuestFeed.last_name,
            peanut_points=StageGuestFeed.peanut_points,
        )
        .when_not_matched_insert(by_name=True)
        .returning(
            pg.merge_action(),
            Guest.email,
            pg.old(Guest.last_name),
            pg.new(Guest.peanut_points),
        )
        .into(ReconciliationDelta)
        .tag("cookbook.reconcile_guest_feed")
    )

    # Clamp all guest peanut_points to [0, 1000] with least/greatest in the same 1-RTT pipeline.
    clamp_stmt = (
        pg.update(Guest)
        .set(peanut_points=pg.least(pg.greatest(Guest.peanut_points, pg.lit(0)), pg.lit(1000)))
        .where(Guest.peanut_points > 1000)
        .returning(Guest.email, Guest.peanut_points)
    )

    # Fuse pg_temp staging (TEMP + UNNEST + INDEX + ANALYZE), MERGE, clamp, and COMMIT into 1 RTT.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageGuestFeed,
            feed_rows,
            pg.StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        h_deltas = pipe.add(merge_stmt)
        h_clamped = pipe.add(clamp_stmt)

    deltas = sorted(h_deltas.all(), key=lambda d: d.email)
    clamped = h_clamped.all()
    assert tr.rtts == 1
    print(f"reconciled {len(deltas)} rows in {tr.rtts} RTT ({tr.statement_count} stmts):")
    # => reconciled 2 rows in 1 RTT (8 stmts):
    for d in deltas:
        print(f"  {d.merge_action} {d.email}: prev_last={d.last_name} pts={d.peanut_points}")
        # =>   UPDATE jumbo@savanna.org: prev_last=Kalahari pts=1500
        # =>   INSERT nala@serengeti.org: prev_last=None pts=250
    print(f"clamped over-cap guests: {[(email, pts) for email, pts in clamped]}")
    # => clamped over-cap guests: [('jumbo@savanna.org', 1000)]
    return len(deltas)


async def record_batch_and_enforce_fk(pool: pg.Pool, dorm: Dormitory, processed_rows: int) -> None:
    # Upsert the batch audit row with typed Assign, excluded, and greatest for a high-water mark.
    keep_high_water: pgt.Assign[ReconciliationBatch] = ReconciliationBatch.row_count.to(
        pg.greatest(
            ReconciliationBatch.row_count,
            pg.excluded(ReconciliationBatch.row_count),
        )
    )
    batch_code = f"OTA-{date(2026, 9, 1).isoformat()}"
    upsert_q = (
        pg.insert(ReconciliationBatch)
        .values(
            ReconciliationBatch(
                dormitory_id=dorm.dormitory_id,
                batch_code=batch_code,
                row_count=processed_rows,
            )
        )
        .on_conflict_do_update(ReconciliationBatch.batch_code, assignments=keep_high_water)
        .returning(ReconciliationBatch.batch_code, ReconciliationBatch.row_count)
    )
    code, count = await pool.one(upsert_q)
    print(f"batch recorded: {code} rows={count}")
    # => batch recorded: OTA-2026-09-01 rows=2

    # Promote the PG 18 NOT ENFORCED foreign key to ENFORCED once the batch is verified clean.
    desired = pgm.snapshot_from_tables(ReconciliationBatch, schema="desk")
    fk_name = desired.tables["reconciliation_batch"].foreign_keys[0].name
    enforce_mig = pgm.Migration(
        version="20260901_aaaaaa",
        title="enforce_reconciliation_batch_fk",
        ops=(pgm.AlterConstraintEnforced(table=ReconciliationBatch, name=fk_name, enforced=True),),
    )
    await pgm.upgrade_schema(
        pool,
        (enforce_mig,),
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops")),
    )

    # Confirm the promoted FK now rejects orphan dormitory_id references.
    try:
        await pool.execute(
            pg.insert(ReconciliationBatch).values(
                ReconciliationBatch(
                    dormitory_id=999_999,
                    batch_code="OTA-ORPHAN",
                    row_count=1,
                )
            )
        )
    except pg.ForeignKeyViolationError as exc:
        print(f"enforced FK rejected orphan batch: {exc.sqlstate}")
        # => enforced FK rejected orphan batch: 23503


async def setup(pool: pg.Pool) -> Dormitory:
    await pgm.ensure_pgdorm_schema(pool)
    await pool.create_all(*ACT1_TABLES, ReconciliationBatch)
    lisbon, _, _ = await seed_lisbon_dorm(pool)
    return lisbon


async def run(pool: pg.Pool, dorm: Dormitory) -> None:
    processed = await reconcile_guest_feed(pool)
    await record_batch_and_enforce_fk(pool, dorm, processed)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        dorm = await setup(pool)
        await run(pool, dorm)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
