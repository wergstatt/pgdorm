from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from examples.asof_and_knn_joins import TariffQuote

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    Species,
    SpeciesType,
)


async def _setup_asof_tables(pg_db: TestDB) -> tuple[Dormitory, Room]:
    await pg_db.create_all(
        SpeciesType,
        RoomCategoryType,
        Region,
        Dormitory,
        Room,
        DoorEvent,
        TariffQuote,
    )
    await pg_db.create_partition(
        DoorEvent, name="door_event_default", bounds=pg.PartitionBounds.default()
    )
    dorm = await pg_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    room = await pg_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=2,
            )
        )
        .returning(Room)
    )
    return dorm, room


def _scan(dorm: Dormitory, room: Room, code: str, at: datetime) -> DoorEvent:
    return DoorEvent(
        scanned_at=at,
        dormitory_id=dorm.dormitory_id,
        room_id=room.room_id,
        badge_code=code,
        species_type_id=Species.SAVANNA,
        granted=True,
        weight_kg=5400.0,
        tariff_eur=Decimal("0.00"),
    )


@pytest.mark.integration
async def test_asof_join_live_execution_tolerance_and_explain(pg_db: TestDB) -> None:
    dorm, room = await _setup_asof_tables(pg_db)

    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    await pg_db.execute(
        pg.insert_many(
            TariffQuote,
            [
                TariffQuote(
                    dormitory_id=dorm.dormitory_id,
                    effective_at=t0,
                    nightly_rate=Decimal("100.00"),
                ),
                TariffQuote(
                    dormitory_id=dorm.dormitory_id,
                    effective_at=t0 + timedelta(days=10),
                    nightly_rate=Decimal("150.00"),
                ),
            ],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            DoorEvent,
            [
                # Before first quote -> NULL rate
                _scan(dorm, room, "S-0", t0 - timedelta(days=1)),
                # Between day 0 and day 10 -> 100.00
                _scan(dorm, room, "S-1", t0 + timedelta(days=5)),
                # On/after day 10 -> 150.00
                _scan(dorm, room, "S-2", t0 + timedelta(days=12)),
            ],
        )
    )

    q = (
        pg.select(DoorEvent)
        .asof_join(
            TariffQuote,
            by=(DoorEvent.dormitory_id, TariffQuote.dormitory_id),
            on_at=(DoorEvent.scanned_at, TariffQuote.effective_at),
        )
        .columns(DoorEvent.badge_code, TariffQuote.nightly_rate)
        .order_by(DoorEvent.badge_code.asc())
    )
    rows = await pg_db.all(q)
    assert rows == [
        ("S-0", None),
        ("S-1", Decimal("100.00")),
        ("S-2", Decimal("150.00")),
    ]

    # Tolerance=timedelta(days=3) filters out S-1 (5 days after t0) while keeping S-2 (2 days).
    q_tol = (
        pg.select(DoorEvent)
        .asof_join(
            TariffQuote,
            by=(DoorEvent.dormitory_id, TariffQuote.dormitory_id),
            on_at=(DoorEvent.scanned_at, TariffQuote.effective_at),
            tolerance=timedelta(days=3),
        )
        .columns(DoorEvent.badge_code, TariffQuote.nightly_rate)
        .order_by(DoorEvent.badge_code.asc())
    )
    rows_tol = await pg_db.all(q_tol)
    assert rows_tol == [
        ("S-0", None),
        ("S-1", None),
        ("S-2", Decimal("150.00")),
    ]

    # Planner proof: B-tree Index Scan Backward with Limit 1 (zero Sort node!).
    q_explain = (
        pg.select(DoorEvent)
        .asof_join(
            TariffQuote,
            by=(DoorEvent.dormitory_id, TariffQuote.dormitory_id),
            on_at=(DoorEvent.scanned_at, TariffQuote.effective_at),
        )
        .columns(DoorEvent.badge_code, TariffQuote.nightly_rate)
    )
    plan = await pg_db.explain(q_explain)
    assert '"Node Type": "Limit"' in plan.raw_json
    assert '"Node Type": "Sort"' not in plan.raw_json


@pytest.mark.integration
async def test_knn_join_live_two_way_btree_closest_k_and_max_distance(pg_db: TestDB) -> None:
    dorm, room = await _setup_asof_tables(pg_db)

    t0 = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    await pg_db.execute(
        pg.insert_many(
            TariffQuote,
            [
                TariffQuote(
                    dormitory_id=dorm.dormitory_id,
                    effective_at=t0 - timedelta(hours=10),
                    nightly_rate=Decimal("80.00"),
                ),
                TariffQuote(
                    dormitory_id=dorm.dormitory_id,
                    effective_at=t0 - timedelta(hours=2),
                    nightly_rate=Decimal("100.00"),
                ),
                TariffQuote(
                    dormitory_id=dorm.dormitory_id,
                    effective_at=t0 + timedelta(hours=1),
                    nightly_rate=Decimal("120.00"),
                ),
                TariffQuote(
                    dormitory_id=dorm.dormitory_id,
                    effective_at=t0 + timedelta(hours=8),
                    nightly_rate=Decimal("140.00"),
                ),
            ],
        )
    )
    await pg_db.execute(pg.insert(DoorEvent).values(_scan(dorm, room, "P-1", t0)))

    # Closest k=2 quotes around t0: +1h (120.00) and -2h (100.00), skipping -10h and +8h!
    q = (
        pg.select(DoorEvent)
        .knn_join(
            TariffQuote,
            by=(DoorEvent.dormitory_id, TariffQuote.dormitory_id),
            on_at=(DoorEvent.scanned_at, TariffQuote.effective_at),
            k=2,
        )
        .columns(DoorEvent.badge_code, TariffQuote.nightly_rate)
    )
    rows = await pg_db.all(q)
    assert rows == [("P-1", Decimal("120.00")), ("P-1", Decimal("100.00"))]

    # max_distance=90m keeps only +1h (120.00), dropping -2h.
    q_max = (
        pg.select(DoorEvent)
        .knn_join(
            TariffQuote,
            by=(DoorEvent.dormitory_id, TariffQuote.dormitory_id),
            on_at=(DoorEvent.scanned_at, TariffQuote.effective_at),
            k=2,
            max_distance=timedelta(minutes=90),
        )
        .columns(DoorEvent.badge_code, TariffQuote.nightly_rate)
    )
    assert await pg_db.all(q_max) == [("P-1", Decimal("120.00"))]

    # Planner proof: 2-way Append (UNION ALL) with two Limit sub-arms on the B-tree index.
    plan = await pg_db.explain(q)
    assert '"Node Type": "Append"' in plan.raw_json
    assert plan.raw_json.count('"Node Type": "Limit"') >= 3
