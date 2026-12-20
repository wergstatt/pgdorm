"""Dedicated PostgreSQL 18 query planner `.ambr` snapshot suite for Elephant Dormitory queries.

Behavioral integration tests stay clean of `EXPLAIN` noise; structural planner guarantees
(index usage, partial index selection, partition pruning, temporal exclusion indexes, and
STI/CTI plans) are snapshot-pinned here under `disable_seqscan=True`.
"""

from datetime import UTC, datetime
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    CardPayment,
    CleaningTask,
    DoorEvent,
    Dormitory,
    Guest,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
)
from tests.test_support.factories import DormSeededEnv


@pytest.mark.pg("==19")
async def test_keyset_pagination_uses_guest_directory_index(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = (
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 1))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(10)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await dorm_seeded.pool.explain(q, pg.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_mixed_direction_keyset_seek_warm_generic_plan_uses_index_scan(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    pq = pg.prepare(
        pg.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.asc())
        .seek_after(pg.param("ln", str), pg.param("gid", int))
        .limit(10)
    )
    # Warm the prepared statement across 6 executions (5 custom plans + execution #6 generic).
    for i in range(6):
        await dorm_seeded.pool.all(pq.bind("Kalahari", i + 1))

    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    with pytest.raises(ValueError, match="generic_plan=True"):
        await dorm_seeded.pool.explain(
            pq.bind("Kalahari", 6),
            pg.ExplainOptions(disable_seqscan=True, analyze=True, generic_plan=True),
        )
    plan = await dorm_seeded.pool.explain(
        pq.bind("Kalahari", 6), pg.ExplainOptions(disable_seqscan=True, generic_plan=True)
    )
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    assert "Index Scan" in plan.node_types
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_partial_index_used_for_available_rooms(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    lis = dorm_seeded.seed.dormitories[0]
    q = pg.select(Room).where(
        (Room.dormitory_id == lis.dormitory_id)
        & (Room.room_category_type_id == RoomCategory.PRIVATE)
        & Room.out_of_service.is_false()
    )
    partial_idx = next(i.name for i in Room.__pg_resolved_indexes__ if i.where_sql is not None)
    plan = await dorm_seeded.pool.explain(q, pg.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_uses_index(partial_idx)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_fk_using_join_uses_auto_fk_index(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = (
        pg.select(Dormitory)
        .join(Room)
        .columns(Dormitory.code, Room.number)
        .where(Dormitory.code == "LIS")
    )
    plan = await dorm_seeded.pool.explain(q, pg.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_temporal_primary_key_index_lookup(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    room = dorm_seeded.seed.rooms[2]
    q = pg.select(RoomAssignment).where(RoomAssignment.room_id == room.room_id)
    plan = await dorm_seeded.pool.explain(q, pg.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_sti_and_cti_subtype_plans(dorm_seeded: DormSeededEnv, pg_snapshot: Any) -> None:
    b1 = dorm_seeded.seed.bookings[0]
    plan_sti = await dorm_seeded.pool.explain(
        pg.select(CardPayment).where(CardPayment.booking_id == b1.booking_id),
        pg.ExplainOptions(disable_seqscan=True),
    )
    plan_sti.assert_no_seq_scan()
    assert plan_sti == pg_snapshot(name="sti_card_payment")

    plan_cti = await dorm_seeded.pool.explain(
        pg.select(CleaningTask).where(CleaningTask.room_id == dorm_seeded.seed.rooms[2].room_id),
        pg.ExplainOptions(disable_seqscan=True),
    )
    plan_cti.assert_no_seq_scan()
    assert plan_cti == pg_snapshot(name="cti_cleaning_task")


@pytest.mark.pg("==19")
async def test_door_event_partition_pruning(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(SpeciesType, Region, Dormitory, RoomCategoryType, Room, DoorEvent)
    await pg_db.create_partition(
        DoorEvent,
        name="door_event_2026_05",
        bounds=pg.PartitionBounds.range(
            datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
        ),
    )
    await pg_db.create_partition(
        DoorEvent,
        name="door_event_2026_06",
        bounds=pg.PartitionBounds.range(
            datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
        ),
    )
    await pg_db.create_partition(
        DoorEvent, name="door_event_default", bounds=pg.PartitionBounds.default()
    )

    q = pg.select(DoorEvent).where(
        (DoorEvent.scanned_at >= datetime(2026, 5, 10, tzinfo=UTC))
        & (DoorEvent.scanned_at < datetime(2026, 5, 20, tzinfo=UTC))
    )
    plan = await pg_db.explain(q, pg.ExplainOptions(disable_seqscan=True))
    # Only the May partition should appear in the pruned plan — never June or default!
    text = plan.format_structure()
    assert "door_event_2026_05" in text
    assert "door_event_2026_06" not in text
    assert "door_event_default" not in text
    assert plan == pg_snapshot
