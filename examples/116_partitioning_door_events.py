# Declarative monthly range partitioning on DoorEvent with default catch-all and EXPLAIN pruning.

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT4_TABLES, DATABASE_URL, DoorEvent, Species

SCHEMA = "ex_partitioning_door_events"


async def setup_partitions_and_events(
    pool: pg.Pool, dormitory_id: int, room_ids: list[int]
) -> None:
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_05",
        for_values="FROM ('2026-05-01 00:00:00+00') TO ('2026-06-01 00:00:00+00')",
    )
    await pool.create_partition(
        DoorEvent,
        name="door_event_2026_06",
        for_values="FROM ('2026-06-01 00:00:00+00') TO ('2026-07-01 00:00:00+00')",
    )
    await pool.create_partition(
        DoorEvent,
        name="door_event_default",
        default=True,
    )

    # PostgreSQL routes each row transparently to May, June, or the default partition.
    await pool.execute(
        pg.insert_many(
            DoorEvent,
            [
                DoorEvent(
                    scanned_at=datetime(2026, 5, 18, 21, 0, tzinfo=UTC),
                    dormitory_id=dormitory_id,
                    room_id=room_ids[0],
                    badge_code="MAY-01",
                    species_type_id=Species.PYGMY,
                    granted=True,
                    weight_kg=1850.0,
                    tariff_eur=Decimal("45.00"),
                ),
                DoorEvent(
                    scanned_at=datetime(2026, 6, 12, 8, 30, tzinfo=UTC),
                    dormitory_id=dormitory_id,
                    room_id=room_ids[1],
                    badge_code="JUN-01",
                    species_type_id=Species.MAMMOTH,
                    granted=True,
                    weight_kg=8100.0,
                    tariff_eur=Decimal("250.00"),
                ),
                DoorEvent(
                    scanned_at=datetime(2026, 8, 1, 14, 0, tzinfo=UTC),
                    dormitory_id=dormitory_id,
                    room_id=room_ids[2],
                    badge_code="AUG-DEF",
                    species_type_id=Species.SAVANNA,
                    granted=True,
                    weight_kg=5400.0,
                    tariff_eur=Decimal("120.00"),
                ),
            ],
        )
    )
    (total,) = await pool.one(pg.select(DoorEvent).columns(pg.count()))
    print(f"routed {total} scans across May, June, and default partitions")
    # => routed 3 scans across May, June, and default partitions


async def verify_partition_pruning(pool: pg.Pool) -> None:
    june_q = (
        pg.select(DoorEvent)
        .where(
            (DoorEvent.scanned_at >= datetime(2026, 6, 1, tzinfo=UTC))
            & (DoorEvent.scanned_at < datetime(2026, 7, 1, tzinfo=UTC))
        )
        .order_by(DoorEvent.scanned_at.asc())
        .tag("examples.partition_june_only")
    )
    june_rows = await pool.all(june_q)
    print("June scans:", [(r.badge_code, r.species_type_id.name) for r in june_rows])
    # => June scans: [('JUN-01', 'MAMMOTH')]

    plan = await pool.explain(june_q)
    plan_text = plan.summary()
    pruned_may = "door_event_2026_05" not in plan_text
    hit_june = "door_event_2026_06" in plan_text
    print(f"EXPLAIN pruned May={pruned_may}, scanned June={hit_june}")
    # => EXPLAIN pruned May=True, scanned June=True


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT4_TABLES)
    dorm, rooms, _ = await seed_lisbon_dorm(pool)
    await setup_partitions_and_events(pool, dorm.dormitory_id, [r.room_id for r in rooms])
    await verify_partition_pruning(pool)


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
