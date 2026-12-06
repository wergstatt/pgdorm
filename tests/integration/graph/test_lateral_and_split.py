from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Booking, DoorEvent, DoorEventDefault, Dormitory, Room, Species
from tests.test_support.factories import DormSeededEnv, seed_lisbon


async def test_lateral_jsonb_60_field_chunking_and_limit(dorm_seeded: DormSeededEnv) -> None:
    sixty_fields: list[tuple[str, str]] = [
        ("number", "number"),
        *((f"k{i}", "number") for i in range(59)),
    ]
    q_lat = (
        pg.lateral_jsonb(
            Dormitory,
            Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=sixty_fields,
            alias="rooms_json",
            parent_cols=(Dormitory.code,),
            child_order_by=(Room.number.asc(),),
        )
        .where(Dormitory.code.in_any(["LIS", "OPO"]))
        .order_by(Dormitory.dormitory_id.asc())
        .tag("graph.lateral_chunked_jsonb")
    )
    compiled_lat = dorm_seeded.pool.compile(q_lat)
    assert compiled_lat.sql.count("jsonb_build_object(") == 2
    assert " || " in compiled_lat.sql

    lat_rows: list[tuple[Any, ...]] = await dorm_seeded.pool.all(q_lat)
    assert len(lat_rows) == 2
    lis_code, lis_rooms = lat_rows[0]
    assert lis_code == "LIS"
    assert len(lis_rooms) == 8
    assert lis_rooms[0]["number"] == "101"
    assert lis_rooms[0]["k58"] == "101"

    # Bare Col field + limit + unfiltered direct SQL path
    lat_bare = (
        pg.lateral_jsonb(
            parent=Dormitory,
            child=Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=[Room.number],
            alias="rooms",
            child_order_by=(Room.number.asc(),),
        )
        .order_by(Dormitory.dormitory_id.asc())
        .limit(1)
        .tag("graph.lat_unfiltered")
    )
    bare_rows = await dorm_seeded.pool.all(lat_bare)
    assert len(bare_rows) == 1
    assert isinstance(bare_rows[0][-1], list)
    assert len(bare_rows[0][-1]) == 8


async def test_split_load_two_rtts_dedup_empty_and_explain_helpers(
    dorm_seeded: DormSeededEnv,
    dorm_db: TestDB,
) -> None:
    lis, opo, _mad = dorm_seeded.seed.dormitories
    rooms_rel = pg.SplitRelation(
        name="rooms",
        child_table=Room,
        child_fk=Room.dormitory_id,
        parent_key=Dormitory.dormitory_id,
        order_by=(Room.number.asc(),),
    )
    bookings_rel = pg.SplitRelation(
        name="bookings",
        child_table=Booking,
        child_fk=Booking.dormitory_id,
        parent_key=Dormitory.dormitory_id,
        order_by=(Booking.booking_id.asc(),),
    )

    async with dorm_seeded.pool.trace() as tr_split:
        split = await dorm_seeded.pool.split_load(
            pg.select(Dormitory)
            .where(Dormitory.code.in_any(["LIS", "OPO"]))
            .order_by(Dormitory.dormitory_id.asc())
            .tag("graph.split_dorms"),
            relations=(rooms_rel, bookings_rel),
            dedup=True,
        )
    assert tr_split.rtts == 2
    assert [d.code for d in split.parents] == ["LIS", "OPO"]
    assert len(split.for_parent(rooms_rel, lis.dormitory_id)) == 8
    assert [b.reference_code for b in split.for_parent(bookings_rel, opo.dormitory_id)] == [
        "DORM-OPO-001"
    ]

    # Filtered child relation + dedup=False + empty-parent short-circuit
    filtered_rel = pg.SplitRelation(
        name="floor1",
        child_table=Room,
        child_fk=Room.dormitory_id,
        parent_key=Dormitory.dormitory_id,
        where=Room.floor == 1,
    )
    f_split = await dorm_seeded.pool.split_load(
        pg.select(Dormitory).where(Dormitory.dormitory_id == lis.dormitory_id),
        relations=(filtered_rel,),
        dedup=False,
    )
    assert len(f_split.for_parent(filtered_rel, lis.dormitory_id)) == 4

    empty_split = await dorm_seeded.pool.split_load(
        pg.select(Dormitory).where(Dormitory.code == "NONE"),
        relations=(rooms_rel,),
    )
    assert empty_split.parents == ()
    assert empty_split.for_parent(rooms_rel, lis.dormitory_id) == []

    # QueryTrace.format_report() + ExplainPlan error / backward-scan / Delete structure checks
    async with dorm_seeded.pool.trace() as tr_rep:
        await dorm_seeded.pool.all(pg.select(Dormitory).order_by(Dormitory.dormitory_id.desc()))
    report_txt = tr_rep.format_report()
    assert "pgdorm Trace" in report_txt
    assert "Flush 1" in report_txt

    plan_desc = await dorm_seeded.pool.explain(
        pg.select(Dormitory).order_by(Dormitory.dormitory_id.desc()), disable_seqscan=True
    )
    assert plan_desc.total_cost >= 0.0
    assert len(plan_desc.node_types) >= 1
    assert "Backward" in plan_desc.format_structure()
    with pytest.raises(AssertionError, match="Expected index"):
        plan_desc.assert_uses_index("nonexistent_idx_xyz")

    plan_seq = await dorm_seeded.pool.explain(pg.select(Dormitory), disable_seqscan=False)
    with pytest.raises(AssertionError, match="Unexpected Seq Scan"):
        plan_seq.assert_no_seq_scan()

    # No-PK read-only child table dedup (`DoorEventDefault`) + Delete plan structure
    seeded_dorm, seeded_rooms, _ = await seed_lisbon(dorm_db)
    target_room = seeded_rooms[0]
    await dorm_db.execute(
        pg.insert_many(
            DoorEvent,
            [
                DoorEvent(
                    scanned_at=datetime(2026, 5, 1, 10, 0, tzinfo=UTC),
                    dormitory_id=seeded_dorm.dormitory_id,
                    room_id=target_room.room_id,
                    badge_code="BADGE-A",
                    species_type_id=Species.SAVANNA,
                    granted=True,
                    weight_kg=5200.0,
                    tariff_eur=Decimal("90.00"),
                ),
                DoorEvent(
                    scanned_at=datetime(2026, 5, 1, 10, 5, tzinfo=UTC),
                    dormitory_id=seeded_dorm.dormitory_id,
                    room_id=target_room.room_id,
                    badge_code="BADGE-B",
                    species_type_id=Species.PYGMY,
                    granted=True,
                    weight_kg=1800.0,
                    tariff_eur=Decimal("45.00"),
                ),
            ],
        )
    )
    no_pk_rel = pg.SplitRelation(
        name="door_events_no_pk",
        child_table=DoorEventDefault,
        child_fk=DoorEventDefault.room_id,
        parent_key=Room.room_id,
        order_by=(DoorEventDefault.badge_code.asc(),),
    )
    no_pk_split = await dorm_db.split_load(
        pg.select(Room).where(Room.room_id == target_room.room_id),
        relations=(no_pk_rel,),
        dedup=True,
    )
    assert [e.badge_code for e in no_pk_split.for_parent(no_pk_rel, target_room.room_id)] == [
        "BADGE-A",
        "BADGE-B",
    ]

    plan_del = await dorm_db.explain(
        pg.delete(Dormitory).where(Dormitory.dormitory_id == -999), disable_seqscan=True
    )
    assert "(Delete)" in plan_del.format_structure()
