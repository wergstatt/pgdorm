# Cookbook: Deep-dive SQL AST branch coverage on CTEs, MERGE, and pgdorm.migrate internals.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm
from _seed import seed_lisbon_dorm
from pgdorm.query import WithQuery
from pgdorm.testing import sql_coverage
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Booking,
    BookingChannel,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    Dormitory,
    Guest,
    Room,
    RoomCategory,
    Species,
    StageGuestFeed,
)

SCHEMA = "ex_cookbook_probing_complex_and_migration_sql"

RECIPE_TABLES: tuple[pg.AnyTable, ...] = (
    *ACT1_TABLES,
    BookingStatusType,
    BookingChannelType,
    Booking,
)


def _build_occupancy_health_query(min_rooms: int) -> WithQuery[tuple[str, int, int, str]]:
    dorm_stays = pg.cte(
        "dorm_stays",
        pg.select(Booking)
        .columns(
            Booking.dormitory_id.alias("dormitory_id"),
            pg.count().alias("total_stays"),
            pg.count()
            .filter(Booking.booking_status_type_id == BookingStatus.CONFIRMED)
            .alias("confirmed_stays"),
        )
        .where(Booking.reference_code != "BK-VOID")
        .group_by(Booking.dormitory_id),
    )
    room_total = pg.count(Room.room_id)
    confirmed_col = dorm_stays.col("confirmed_stays", int)
    scale_tier = pg.case(
        (room_total >= 4, pg.lit("hub")),
        (room_total >= 1, pg.lit("boutique")),
        else_=pg.lit("planned"),
    )
    return pg.with_(
        dorm_stays,
        query=(
            pg.select(Dormitory)
            .left_join(Room)
            .join_cte(
                dorm_stays,
                Dormitory.dormitory_id,
                dorm_stays.col("dormitory_id", int),
                kind=pg.enums.JoinKind.LEFT,
            )
            .columns(
                Dormitory.code,
                room_total,
                pg.coalesce(confirmed_col, pg.lit(0)),
                scale_tier,
            )
            .where(Dormitory.country.in_any(["PT", "ES"]))
            .group_by(Dormitory.dormitory_id, Dormitory.code, confirmed_col)
            .having(room_total >= min_rooms)
            .order_by(Dormitory.code.asc())
            .tag("cookbook.dorm_occupancy_health")
        ),
    )


async def probe_cte_aggregates_and_having(pool: pg.Pool) -> None:
    # Measure an elaborate CTE + LEFT JOIN + FILTER + HAVING + CASE query before and after seeding.
    with sql_coverage() as sparse_cov:
        sparse_rows = await pool.all(_build_occupancy_health_query(0))
    sparse_q = sparse_cov.report().queries[0]
    print(
        f"sparse seed: rows={len(sparse_rows)} "
        f"branches={sparse_q.covered_count}/{sparse_q.total_count} ({sparse_q.coverage_pct:.1f}%)"
    )
    # => sparse seed: rows=1 branches=8/17 (47.1%)

    # Add an empty planned dorm (OPO), a 1-room boutique dorm (MAD), and a non-Iberian dorm (PAR).
    (guest_id,) = await pool.one(
        pg.select(Guest).columns(Guest.guest_id).where(Guest.email == "jumbo@savanna.org")
    )
    async with pool.transaction() as tx:
        added_dorms = await tx.all(
            pg.insert_many(
                Dormitory,
                [
                    Dormitory(
                        code="OPO",
                        name="Douro Planned House",
                        city="Porto",
                        country="PT",
                        timezone="Europe/Lisbon",
                        city_tax=Decimal("3.00"),
                        opened_on=date(2026, 9, 1),
                    ),
                    Dormitory(
                        code="MAD",
                        name="Retiro Boutique House",
                        city="Madrid",
                        country="ES",
                        timezone="Europe/Madrid",
                        city_tax=Decimal("3.50"),
                        opened_on=date(2025, 6, 1),
                    ),
                    Dormitory(
                        code="PAR",
                        name="Seine House",
                        city="Paris",
                        country="FR",
                        timezone="Europe/Paris",
                        city_tax=Decimal("5.00"),
                        opened_on=date(2025, 1, 1),
                    ),
                ],
            ).returning(Dormitory)
        )
        mad_dorm = next(d for d in added_dorms if d.code == "MAD")
        await tx.execute(
            pg.insert(Room).values(
                Room(
                    dormitory_id=mad_dorm.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_weight_kg=6_000,
                    max_guests=2,
                )
            )
        )
        await tx.execute(
            pg.insert_many(
                Booking,
                [
                    Booking(
                        dormitory_id=mad_dorm.dormitory_id,
                        primary_guest_id=guest_id,
                        booking_status_type_id=BookingStatus.CANCELLED,
                        booking_channel_type_id=BookingChannel.DIRECT,
                        stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 3)),
                        reference_code="BK-MAD-CANCEL",
                    ),
                    Booking(
                        dormitory_id=mad_dorm.dormitory_id,
                        primary_guest_id=guest_id,
                        booking_status_type_id=BookingStatus.CONFIRMED,
                        booking_channel_type_id=BookingChannel.DIRECT,
                        stay=pg.Range(lower=date(2026, 8, 4), upper=date(2026, 8, 6)),
                        reference_code="BK-VOID",
                    ),
                ],
            )
        )

    # Re-run the exact same ShapeHash with min_rooms=0 and min_rooms=2 to close every SQL branch.
    with sql_coverage() as full_cov:
        all_iberian = await pool.all(_build_occupancy_health_query(0))
        hubs_only = await pool.all(_build_occupancy_health_query(2))
    full_q = full_cov.report().queries[0]
    assert full_q.covered_count == full_q.total_count
    print(
        f"full seed: rows={len(all_iberian)} hubs={[r[0] for r in hubs_only]} "
        f"branches={full_q.covered_count}/{full_q.total_count} ({full_q.coverage_pct:.1f}%)"
    )
    # => full seed: rows=3 hubs=['LIS'] branches=17/17 (100.0%)


async def probe_pipelined_merge_arms(pool: pg.Pool) -> None:
    # Prove all MERGE arms (matched-update TRUE, matched-update FALSE, not-matched INSERT) in 1 RTT.
    feed_rows = [
        StageGuestFeed(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari",
            species_type_id=Species.SAVANNA,
            country="BW",
            peanut_points=50,
        ),
        StageGuestFeed(
            email="pip@borneo.org",
            first_name="Pip",
            last_name="Kinabatangan",
            species_type_id=Species.PYGMY,
            country="MY",
            peanut_points=250,
        ),
        StageGuestFeed(
            email="nala@serengeti.org",
            first_name="Nala",
            last_name="Serengeti",
            species_type_id=Species.SAVANNA,
            country="TZ",
            peanut_points=180,
        ),
    ]
    merge_q = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            peanut_points=pg.greatest(Guest.peanut_points, StageGuestFeed.peanut_points),
        )
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), Guest.email)
        .tag("cookbook.merge_loyalty_feed")
    )

    with sql_coverage() as merge_cov:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.stage(StageGuestFeed, feed_rows)
            h_merged = pipe.add(merge_q)

    actions = sorted((str(a), str(e).split("@")[0]) for a, e in h_merged.all())
    report = merge_cov.report()
    assert tr.rtts == 1
    assert report.coverage_pct == 100.0
    print(
        f"merge ({tr.rtts} RTT): rows={len(actions)} "
        f"branches={report.covered_branches}/{report.total_branches} ({report.coverage_pct:.1f}%)"
    )
    # => merge (1 RTT): rows=3 branches=2/2 (100.0%)


async def probe_migration_framework_internals(pool: pg.Pool) -> None:
    # Point sql_coverage directly at pgdorm.migrate across baseline, upgrade, and atomic rollback.
    m1 = pgm.Migration(version="20260901_000001", title="baseline_desk", ops=())
    m2 = pgm.Migration(
        version="20260902_000002",
        title="add_booking_audit_note",
        ops=(
            pgm.AddColumn(
                table="booking",
                column=pgm.ColumnSnapshot(name="audit_note", pg_type="TEXT", nullable=True),
            ),
        ),
    )

    with sql_coverage(sources=("pgdorm.migrate",)) as mig_cov:
        await pgm.baseline_schema(
            pool,
            RECIPE_TABLES,
            schema="desk",
            schemas=("core", "desk", "ops"),
            title="baseline_desk",
            as_of=m1,
        )
        await pgm.upgrade_schema(
            pool,
            (m1, m2),
            schema="desk",
            policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops")),
        )
        rolled = await pgm.rollback_schema(
            pool,
            steps=1,
            schema="desk",
            allow_destructive=True,
            options=pgm.RollbackOptions(schemas=("core", "desk", "ops"), tables=RECIPE_TABLES),
        )

    report = mig_cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
    assert len(report.acknowledged_unprobeable_queries) == 1
    print(
        f"pgdorm.migrate: queries={len(report.queries)} "
        f"branches={report.covered_branches}/{report.total_branches} ({report.coverage_pct:.1f}%) "
        f"ack={len(report.acknowledged_unprobeable_queries)} rolled={len(rolled)}"
    )
    # => pgdorm.migrate: queries=32 branches=103/143 (72.0%) ack=1 rolled=1


async def setup(pool: pg.Pool) -> None:
    await pgm.ensure_pgdorm_schema(pool)
    await pool.create_all(*RECIPE_TABLES)
    lisbon, _, guests = await seed_lisbon_dorm(pool)
    await pool.execute(
        pg.update(Guest).set(peanut_points=100).where(Guest.guest_id == guests[0].guest_id)
    )
    await pool.execute(
        pg.insert(Booking).values(
            Booking(
                dormitory_id=lisbon.dormitory_id,
                primary_guest_id=guests[0].guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                reference_code="BK-LIS-1",
            )
        )
    )
    await pool.create_schema("peer_ledger_seed", if_not_exists=True)
    await pgm.baseline_schema(
        pool,
        (),
        schema="peer_ledger_seed",
        title="peer_seed",
        as_of=pgm.Migration(version="20260101_000000", title="peer_seed", ops=()),
    )


async def run(pool: pg.Pool, _: None = None) -> None:
    await probe_cte_aggregates_and_having(pool)
    await probe_pipelined_merge_arms(pool)
    await probe_migration_framework_internals(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
