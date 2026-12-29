"""Dedicated PostgreSQL 18 query planner `.ambr` snapshot suite for Elephant Dormitory queries.

Behavioral integration tests stay clean of `EXPLAIN` noise; structural planner guarantees
(index usage, partial index selection, partition pruning, temporal exclusion indexes, and
STI/CTI plans) are snapshot-pinned here under `disable_seqscan=True`.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB, vet_plans
from tests.test_support.dorm import (
    ACT1_TABLES,
    CardPayment,
    CleaningTask,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomCategoryType,
    Species,
    SpeciesType,
    StageGuestFeed,
)
from tests.test_support.factories import DormSeededEnv


@pytest.mark.pg("==19")
async def test_keyset_pagination_uses_guest_directory_index(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = (
        pgd.select(Guest)
        .where(pgd.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 1))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(10)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_mixed_direction_keyset_seek_warm_generic_plan_uses_index_scan(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    pq = pgd.prepare(
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.asc())
        .seek_after(pgd.param("ln", str), pgd.param("gid", int))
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
            pgd.ExplainOptions(disable_seqscan=True, analyze=True, generic_plan=True),
        )
    plan = await dorm_seeded.pool.explain(
        pq.bind("Kalahari", 6), pgd.ExplainOptions(disable_seqscan=True, generic_plan=True)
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
    q = pgd.select(Room).where(
        (Room.dormitory_id == lis.dormitory_id)
        & (Room.room_category_type_id == RoomCategory.PRIVATE)
        & Room.out_of_service.is_false()
    )
    partial_idx = next(i.name for i in Room.__pg_resolved_indexes__ if i.where_sql is not None)
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_uses_index(partial_idx)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_fk_using_join_uses_auto_fk_index(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = (
        pgd.select(Dormitory)
        .join(Room)
        .columns(Dormitory.code, Room.number)
        .where(Dormitory.code == "LIS")
    )
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_temporal_primary_key_index_lookup(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    room = dorm_seeded.seed.rooms[2]
    q = pgd.select(RoomAssignment).where(RoomAssignment.room_id == room.room_id)
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_sti_and_cti_subtype_plans(dorm_seeded: DormSeededEnv, pg_snapshot: Any) -> None:
    b1 = dorm_seeded.seed.bookings[0]
    plan_sti = await dorm_seeded.pool.explain(
        pgd.select(CardPayment).where(CardPayment.booking_id == b1.booking_id),
        pgd.ExplainOptions(disable_seqscan=True),
    )
    plan_sti.assert_no_seq_scan()
    assert plan_sti == pg_snapshot(name="sti_card_payment")

    plan_cti = await dorm_seeded.pool.explain(
        pgd.select(CleaningTask).where(CleaningTask.room_id == dorm_seeded.seed.rooms[2].room_id),
        pgd.ExplainOptions(disable_seqscan=True),
    )
    plan_cti.assert_no_seq_scan()
    assert plan_cti == pg_snapshot(name="cti_cleaning_task")


@pytest.mark.pg("==19")
async def test_door_event_partition_pruning(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(SpeciesType, Region, Dormitory, RoomCategoryType, Room, DoorEvent)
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
    await pg_db.create_partition(
        DoorEvent, name="door_event_default", bounds=pgd.PartitionBounds.default()
    )

    q = pgd.select(DoorEvent).where(
        (DoorEvent.scanned_at >= datetime(2026, 5, 10, tzinfo=UTC))
        & (DoorEvent.scanned_at < datetime(2026, 5, 20, tzinfo=UTC))
    )
    plan = await pg_db.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    # Only the May partition should appear in the pruned plan — never June or default!
    text = plan.format_structure()
    assert "door_event_2026_05" in text
    assert "door_event_2026_06" not in text
    assert "door_event_default" not in text
    assert plan == pg_snapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomBrief:
    number: str
    floor: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormWithRooms:
    code: str
    rooms: list[_RoomBrief]


@pytest.mark.pg("==19")
async def test_select_include_lateral_uses_child_fk_index(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .where(Dormitory.code == "LIS")
        .into(_DormWithRooms)
    )
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_in_any_array_uses_unique_btree_index(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = pgd.select(Guest).where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    assert any(idx.startswith("uq__guest__email__") for idx in plan.index_names)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_covering_index_uses_index_only_scan(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    q = (
        pgd.select(Guest)
        .columns(Guest.last_name, Guest.guest_id)
        .where(pgd.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )
    plan = await dorm_seeded.pool.explain(q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_index_only_scan(dir_idx)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_rls_scoped_query_uses_tenant_index(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(*ACT1_TABLES, FrontDeskNote)
    lis = await pg_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="Lisbon Dorm",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    await pg_db.execute(
        pgd.insert(FrontDeskNote).values(
            FrontDeskNote(dormitory_id=lis.dormitory_id, message="Extra peanuts")
        )
    )
    dorm_setting = pgd.setting("app.dormitory_id", int)
    tenant_pred = FrontDeskNote.dormitory_id == dorm_setting.current()
    await pgdm.apply_ddl(
        pg_db,
        pgdm.EnableRls(table=FrontDeskNote, force=True),
        pgdm.CreatePolicy(
            table=FrontDeskNote,
            name="dorm_isolation",
            cmd=pgdm.enums.PolicyCmd.ALL,
            using=tenant_pred,
            with_check=tenant_pred,
        ),
        schema=FrontDeskNote.__pg_schema__ or "public",
    )
    fk_idx = next(
        i.name for i in FrontDeskNote.__pg_resolved_indexes__ if i.columns[0] == "dormitory_id"
    )
    plan = await pg_db.explain(
        pgd.select(FrontDeskNote),
        pgd.ExplainOptions(
            disable_seqscan=True,
            role=pgd.Role("pgdorm_rls_user"),
            local_settings={dorm_setting: lis.dormitory_id},
        ),
    )
    plan.assert_no_seq_scan()
    plan.assert_uses_index(fk_idx)
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_merge_with_indexed_temp_staging_uses_target_unique_index(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(*ACT1_TABLES)
    await pg_db.execute(
        pgd.insert(Guest).values(
            Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari")
        )
    )
    merge_stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name)
        .when_not_matched_insert(by_name=True)
    )
    async with pg_db.transaction() as tx:
        await tx.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari-Updated",
                    species_type_id=Species.SAVANNA,
                )
            ],
            pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        plan = await tx.explain(merge_stmt, pgd.ExplainOptions(disable_seqscan=True))
    assert any(idx.startswith("uq__guest__email__") for idx in plan.index_names)
    assert plan.root.node_type == "ModifyTable"
    assert plan.root.operation == "Merge"
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_explain_analyze_buffers_metrics_and_no_temp_spill(
    dorm_seeded: DormSeededEnv, pg_snapshot: Any
) -> None:
    q = pgd.select(Guest).where(Guest.email == "jumbo@savanna.org")
    plan = await dorm_seeded.pool.explain(
        q, pgd.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True)
    )
    plan.assert_no_seq_scan()
    plan.assert_no_temp_spill()
    assert plan.planning_time_ms is not None
    assert plan.planning_time_ms >= 0.0
    assert plan.execution_time_ms is not None
    assert plan.execution_time_ms >= 0.0
    assert plan.actual_rows == 1.0
    assert plan.shared_hit_blocks is not None
    assert plan.shared_hit_blocks >= 0
    assert plan.shared_read_blocks is not None
    assert plan.shared_read_blocks >= 0
    # Timing/buffer counters stay out of format_structure() so snapshots remain deterministic.
    assert plan == pg_snapshot


@pytest.mark.pg("==19")
async def test_explain_policy_planning_buffers_and_vet_plans(
    dorm_seeded: DormSeededEnv,
) -> None:
    q_indexed = pgd.select(Guest).where(Guest.email == "jumbo@savanna.org").tag("guest.by_email")
    q_scan_allowed = (
        pgd.select(Guest)
        .where(Guest.first_name == "Jumbo")
        .allow_seq_scan(reason="small fixture table full scan")
        .tag("guest.by_first_name_allowed")
    )
    q_scan_unindexed = pgd.select(Guest).where(Guest.first_name == "Jumbo").tag("guest.unindexed")

    plan = await dorm_seeded.pool.explain(
        q_indexed, pgd.ExplainOptions(disable_seqscan=True, generic_plan=True, buffers=True)
    )
    assert plan.root.startup_cost >= 0.0
    assert plan.root.plan_rows is not None
    assert plan.root.plan_rows >= 1
    assert plan.root.plan_width is not None
    assert plan.root.plan_width > 0
    assert plan.planning_shared_hit_blocks is not None
    assert plan.planning_shared_hit_blocks >= 0
    plan.assert_policy(pgd.ExplainPolicy(max_total_cost=1000.0, forbid_seq_scan=True))

    ok_report = await vet_plans(
        dorm_seeded.pool,
        [q_indexed, q_scan_allowed],
        policy=pgd.ExplainPolicy(max_total_cost=10_000.0, forbid_seq_scan=True),
    )
    assert ok_report.ok is True
    assert ok_report.checked == 2
    assert ok_report.skipped_allow_seq_scan == 1
    ok_report.assert_ok()

    bad_report = await vet_plans(
        dorm_seeded.pool,
        [q_indexed, q_scan_unindexed],
        policy=pgd.ExplainPolicy(forbid_seq_scan=True),
    )
    assert bad_report.ok is False
    assert len(bad_report.violations) == 1
    assert bad_report.violations[0].op_tag == "guest.unindexed"
    assert "Seq Scan" in bad_report.violations[0].reasons[0]
