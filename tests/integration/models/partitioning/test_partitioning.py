from datetime import UTC, datetime
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    TestDB,
)
from tests.test_support.dorm import (
    ACT4_TABLES,
    DoorEvent,
    DoorEventDefault,
    KeycardIssue,
    SecurityAlert,
    Species,
)
from tests.test_support.factories import seed_full_dorm, seed_lisbon


async def test_declarative_range_partitioning_and_pg18_partition_pruning(pg_db: TestDB) -> None:
    await pg_db.create_all(*ACT4_TABLES)
    dorm, rooms, _guests = await seed_lisbon(pg_db)
    await pg_db.create_partition(
        DoorEvent,
        name="door_event_2026_05",
        bounds=pgd.PartitionBounds.range(
            datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
        ),
    )
    await pg_db.create_partition(
        DoorEvent,
        name="door_event_2026_06",
        bounds=pgd.PartitionBounds.range(
            datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
        ),
    )

    def scan(at: datetime, badge: str) -> DoorEvent:
        return DoorEvent(
            scanned_at=at,
            dormitory_id=dorm.dormitory_id,
            room_id=rooms[0].room_id,
            badge_code=badge,
            species_type_id=Species.SAVANNA,
            granted=True,
            weight_kg=5400.0,
            tariff_eur=Decimal("0.00"),
        )

    await pg_db.execute(
        pgd.insert_many(
            DoorEvent,
            [
                scan(datetime(2026, 5, 18, 21, 0, tzinfo=UTC), "MAY-1"),
                scan(datetime(2026, 6, 2, 7, 30, tzinfo=UTC), "JUN-1"),
            ],
        )
    )

    q_may = (
        pgd.select(DoorEvent)
        .columns(DoorEvent.badge_code)
        .where(
            (DoorEvent.scanned_at >= datetime(2026, 5, 1, tzinfo=UTC))
            & (DoorEvent.scanned_at < datetime(2026, 6, 1, tzinfo=UTC))
        )
        .tag("partitioning.may_scans")
    )
    assert await pg_db.all(q_may) == [("MAY-1",)]

    # Live PostgreSQL 18 partition pruning: ONLY `door_event_2026_05` appears in EXPLAIN!
    plan_may = await pg_db.explain(q_may, pgd.ExplainOptions(disable_seqscan=True))
    plan_may.assert_no_seq_scan()
    assert "door_event_2026_05" in plan_may.raw_json
    assert "door_event_2026_06" not in plan_may.raw_json


async def test_list_and_hash_partitions_and_the_read_only_catch_all(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    lisbon = seed.dormitories[0]
    await dorm_db.execute(
        pgd.insert(SecurityAlert).values(
            SecurityAlert(
                wing="east",
                dormitory_id=lisbon.dormitory_id,
                message="Trunk stuck in the revolving door",
                logged_by="Oskar",
                shift_code="NIGHT",
            )
        )
    )
    alerts = await dorm_db.all(
        pgd.select(SecurityAlert).columns(SecurityAlert.wing, SecurityAlert.logged_by)
    )
    assert alerts == [("east", "Oskar")]  # routed into the LIST default partition

    keycards = [
        KeycardIssue(
            guest_id=g.guest_id, badge_code=f"KC-{g.guest_id}", logged_by="Maya", shift_code="DAY"
        )
        for g in seed.guests
    ]
    await dorm_db.execute(pgd.insert_many(KeycardIssue, keycards))
    first = seed.guests[0].guest_id
    mine = pgd.select(KeycardIssue).where(KeycardIssue.guest_id == first)
    assert [k.badge_code for k in await dorm_db.all(mine)] == [f"KC-{first}"]
    plan = (await dorm_db.explain(mine)).summary()
    assert ("keycard_issue_0" in plan) != ("keycard_issue_1" in plan)  # one hash partition

    # The catch-all DoorEvent partition is readable through its read-only model, never writable.
    await dorm_db.execute(
        pgd.insert(DoorEvent).values(
            DoorEvent(
                scanned_at=datetime(2026, 8, 1, 14, 0, tzinfo=UTC),
                dormitory_id=lisbon.dormitory_id,
                room_id=seed.rooms[0].room_id,
                badge_code="AUG-DEF",
                species_type_id=Species.SAVANNA,
                granted=True,
                weight_kg=5400.0,
                tariff_eur=Decimal("120.00"),
            )
        )
    )
    late = await dorm_db.all(pgd.select(DoorEventDefault).columns(DoorEventDefault.badge_code))
    assert late == [("AUG-DEF",)]
    with pytest.raises(pgd.errors.UnsafeDmlError):
        pgd.delete(DoorEventDefault)
