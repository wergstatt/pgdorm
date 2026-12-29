# Declarative monthly range partitioning on DoorEvent with default catch-all and EXPLAIN pruning.

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT4_TABLES,
    DATABASE_URL,
    DoorEvent,
    DoorEventDefault,
    KeycardIssue,
    SecurityAlert,
    SecurityShift,
    Species,
)

SCHEMA = "ex_partitioning_door_events"


async def setup_partitions_and_events(
    pool: pgd.Pool, dormitory_id: int, room_ids: list[int]
) -> None:
    await pool.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_05",
                pgd.PartitionBounds.range(
                    datetime(2026, 5, 1, tzinfo=UTC),
                    datetime(2026, 6, 1, tzinfo=UTC),
                ),
            ),
            (
                "door_event_2026_06",
                pgd.PartitionBounds.range(
                    datetime(2026, 6, 1, tzinfo=UTC),
                    datetime(2026, 7, 1, tzinfo=UTC),
                ),
            ),
            ("door_event_default", pgd.PartitionBounds.default()),
        ],
        if_not_exists=True,
    )
    # Re-running with if_not_exists=True is a safe idempotent no-op in 1 RTT.
    await pool.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_05",
                pgd.PartitionBounds.range(
                    datetime(2026, 5, 1, tzinfo=UTC),
                    datetime(2026, 6, 1, tzinfo=UTC),
                ),
            ),
        ],
        if_not_exists=True,
    )

    # PostgreSQL routes each row transparently to May, June, or the default partition.
    await pool.execute(
        pgd.insert_many(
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
    (total,) = await pool.one(pgd.select(DoorEvent).columns(pgd.fn.count()))
    print(f"routed {total} scans across May, June, and default partitions")
    # => routed 3 scans across May, June, and default partitions


async def verify_partition_pruning(pool: pgd.Pool) -> None:
    # Query only June door events so PostgreSQL prunes the May partition at plan time.
    june_q = (
        pgd.select(DoorEvent)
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

    # Inspect EXPLAIN to prove May was pruned and only June was scanned.
    plan = await pool.explain(june_q)
    structure = plan.format_structure()
    assert "door_event_2026_05" not in structure
    assert "door_event_2026_06" in structure
    for line in structure.splitlines():
        if not line.lstrip().startswith(("recheck_cond:", "index_cond:")):
            print(line)
    # => Sort
    # =>   sort_key: door_event.scanned_at
    # =>   -> [Outer] Bitmap Heap Scan on door_event_2026_06
    # =>     -> [Outer] Bitmap Index Scan using door_event_2026_06_pkey


async def night_auditor_reads_the_catch_all(pool: pgd.Pool) -> None:
    # The catch-all partition is a real table. A read-only model lets the night auditor scan
    # just the scans that fell outside every planned month, without touching May or June.
    late = await pool.all(
        pgd.select(DoorEventDefault)
        .columns(DoorEventDefault.badge_code)
        .order_by(DoorEventDefault.scanned_at.asc())
    )
    print("scans outside planned months:", [badge for (badge,) in late])
    # => scans outside planned months: ['AUG-DEF']


async def security_desk_partitions(pool: pgd.Pool, dormitory_id: int, guest_ids: list[int]) -> None:
    # Alerts are LIST-partitioned by wing; keycards are HASH-partitioned by guest to spread
    # busy guests. Both share the abstract `SecurityDeskLog` columns (logged_by, shift_code).
    await pool.create_partitions(
        SecurityAlert,
        [
            ("security_alert_east", pgd.PartitionBounds.list("east")),
            ("security_alert_other", pgd.PartitionBounds.default()),
        ],
    )
    await pool.create_partitions(
        KeycardIssue,
        [
            (f"keycard_issue_{remainder}", pgd.PartitionBounds.hash(modulus=2, remainder=remainder))
            for remainder in (0, 1)
        ],
    )
    await pool.execute(
        pgd.insert_many(
            SecurityAlert,
            [
                SecurityAlert(
                    wing="east",
                    dormitory_id=dormitory_id,
                    message="Trunk stuck in the revolving door",
                    logged_by="Oskar",
                    shift_code="NIGHT",
                ),
                SecurityAlert(
                    wing="west",
                    dormitory_id=dormitory_id,
                    message="Peanut spill on the stairs",
                    logged_by="Maya",
                    shift_code="DAY",
                ),
            ],
        )
    )
    east = await pool.all(
        pgd.select(SecurityAlert)
        .columns(SecurityAlert.message, SecurityAlert.logged_by)
        .where(SecurityAlert.wing == "east")
    )
    print("east wing alerts:", east)
    # => east wing alerts: [('Trunk stuck in the revolving door', 'Oskar')]

    await pool.execute(
        pgd.insert_many(
            KeycardIssue,
            [
                KeycardIssue(
                    guest_id=guest_id,
                    badge_code=f"KC-{guest_id}",
                    logged_by="Oskar",
                    shift_code="NIGHT",
                )
                for guest_id in guest_ids
            ],
        )
    )
    plan = await pool.explain(pgd.select(KeycardIssue).where(KeycardIssue.guest_id == guest_ids[0]))
    scanned = [p for p in ("keycard_issue_0", "keycard_issue_1") if p in plan.summary()]
    print(f"one guest's keycards live in {len(scanned)} of 2 hash partitions")
    # => one guest's keycards live in 1 of 2 hash partitions


async def setup(pool: pgd.Pool) -> tuple[int, list[int], list[int]]:
    await pool.create_all(*ACT4_TABLES)
    await pool.execute(
        pgd.insert_many(
            SecurityShift,
            [SecurityShift(shift_code="NIGHT"), SecurityShift(shift_code="DAY")],
        )
    )
    dorm, rooms, guests = await seed_lisbon_dorm(pool)
    return dorm.dormitory_id, [r.room_id for r in rooms], [g.guest_id for g in guests]


async def run(pool: pgd.Pool, ctx: tuple[int, list[int], list[int]]) -> None:
    dorm_id, room_ids, guest_ids = ctx
    await setup_partitions_and_events(pool, dorm_id, room_ids)
    await verify_partition_pruning(pool)
    await night_auditor_reads_the_catch_all(pool)
    await security_desk_partitions(pool, dorm_id, guest_ids)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
