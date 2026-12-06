from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from examples.schema_guardrails import AccessZoneType, Keycard

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm import Col
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Bath,
    Booking,
    CleaningTask,
    Guest,
    MaintenanceTask,
    Room,
    RoomFixture,
    Task,
    TaskKind,
    TaskKindType,
    TrunkShower,
)
from tests.test_support.factories import create_dorm_schema, seed_lisbon


def test_cti_schema_lint_rules() -> None:
    # Subclassing a concrete Table without `joined=True` or `variant=...` fails loudly
    with pytest.raises(pg.SchemaLintError, match="joined=True"):

        class AmbiguousChild(RoomFixture):
            extra: Col[str] = pg.col()

    # Re-declaring an inherited parent column on a CTI subtype fails loudly
    with pytest.raises(pg.SchemaLintError, match="cannot re-declare inherited column"):

        class ShadowingChild(RoomFixture, joined=True):
            installed_on: Col[date] = pg.col()

    # Passing `variant=...` with `joined=True` requires parent to declare `pg.discriminator(...)`
    with pytest.raises(pg.SchemaLintError, match="discriminator"):

        class UndiscriminatedVariant(RoomFixture, joined=True, variant=TaskKind.CLEANING):
            extra: Col[str] = pg.col()

    # Discriminated parent requires typed `variant=<EnumMember>` on `joined=True` subtypes
    with pytest.raises(pg.SchemaLintError, match="variant="):

        class MissingVariant(Task, joined=True):
            extra: Col[str] = pg.col()


async def test_cti_electrical_grid_open_and_disjoint_subtypes(
    pg_db: TestDB,
    pg_snapshot: Any,
) -> None:
    await create_dorm_schema(pg_db)
    dorm, rooms, guests = await seed_lisbon(pg_db)

    # Verify physical DDL normalization via read-only pg_catalog ORM:
    # `ops.bath` stores ONLY (room_fixture_id, capacity_liters)
    bath_cols = await pg_db.all(
        pg.select(pgm_catalog.PgAttribute)
        .columns(pgm_catalog.PgAttribute.attname)
        .join(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where(
            (pgm.PgNamespace.nspname == "ops")
            & (pgm.PgClass.relname == "bath")
            & (pgm_catalog.PgAttribute.attnum > 0)
            & (pgm_catalog.PgAttribute.attisdropped == False)  # noqa: E712
        )
        .order_by(pgm_catalog.PgAttribute.attnum.asc())
    )
    assert [r[0] for r in bath_cols] == ["room_fixture_id", "capacity_liters"]

    # 1-RTT atomic multi-table CTI inserts (parent + subtype via writable CTE!)
    async with pg_db.trace() as tr_ins:
        bath = await pg_db.one(
            pg.insert(Bath)
            .values(
                Bath(
                    room_id=rooms[0].room_id,
                    installed_on=date(2026, 4, 1),
                    capacity_liters=900,
                )
            )
            .returning(Bath)
            .tag("grid.insert_bath")
        )
        shower = await pg_db.one(
            pg.insert(TrunkShower)
            .values(
                TrunkShower(
                    room_id=rooms[1].room_id,
                    installed_on=date(2026, 4, 2),
                    nozzle_count=6,
                )
            )
            .returning(TrunkShower)
            .tag("grid.insert_shower")
        )
    assert tr_ins.rtts == 2
    assert isinstance(bath, Bath)
    assert isinstance(bath, RoomFixture)
    assert not hasattr(bath, "__dict__")
    assert bath.capacity_liters == 900
    assert shower.nozzle_count == 6

    # Open CTI: promote an existing RoomFixture (`bath`) to ALSO carry a TrunkShower role in 1 RTT!
    async with pg_db.trace() as tr_promote:
        co_located = await pg_db.one(
            pg.insert_subtype(
                TrunkShower,
                room_fixture_id=bath.room_fixture_id,
                nozzle_count=4,
            )
            .returning(TrunkShower)
            .tag("grid.promote_fixture_to_shower")
        )
    assert tr_promote.rtts == 1
    assert co_located.room_fixture_id == bath.room_fixture_id
    assert co_located.room_id == rooms[0].room_id
    assert co_located.installed_on == date(2026, 4, 1)

    # Discriminated CTI: strictly disjoint Task subtypes backed by `TaskKindType` (`INT4` PK)
    async with (
        pg_db.trace() as tr_tasks,
        pg_db.transaction() as tx,
        tx.pipeline(commit=True) as p,
    ):
        h_clean = p.add(
            pg.insert(CleaningTask)
            .values(
                CleaningTask(
                    room_id=rooms[0].room_id,
                    summary="Deep scrub",
                    extra_towels=4,
                    peanut_refill_kg=8,
                )
            )
            .returning(CleaningTask)
            .tag("grid.insert_cleaning_task")
        )
        h_maint = p.add(
            pg.insert(MaintenanceTask)
            .values(
                MaintenanceTask(
                    room_id=rooms[1].room_id,
                    summary="Weld rail",
                    requires_welder=True,
                    parts_cost=Decimal("180.00"),
                )
            )
            .returning(MaintenanceTask)
            .tag("grid.insert_maintenance_task")
        )
    assert tr_tasks.rtts == 1
    clean = h_clean.one()
    maint = h_maint.one()
    assert clean.task_kind_type_id is TaskKind.CLEANING
    assert maint.task_kind_type_id is TaskKind.MAINTENANCE
    assert [bath, shower, clean, maint] == pg_snapshot(name="grid_assets")

    # Join `Task` with its `TaskKindType` lookup table via `USING ("task_kind_type_id")`
    task_catalog = await pg_db.all(
        pg.select(Task)
        .join(TaskKindType, require_using=True)
        .columns(Task.summary, TaskKindType.code)
        .order_by(Task.task_id.asc())
    )
    assert task_catalog == [("Deep scrub", "cleaning"), ("Weld rail", "maintenance")]

    # DB-enforced strict disjointness on discriminated CTI (ZERO triggers):
    # 1. Cannot attach a `cleaning_task` row to a `maintenance` task (composite FK rejects mismatch)
    with pytest.raises(pg.ForeignKeyViolationError) as fk_mismatch:
        await pg_db.execute(
            pg.insert_subtype(
                CleaningTask,
                task_id=maint.task_id,
                extra_towels=1,
                peanut_refill_kg=1,
            )
        )
    assert fk_mismatch.value.sqlstate == "23503"

    # 2. Cannot spoof `task_kind_type_id=2` (MAINTENANCE) inside `cleaning_task` (CHECK rejects)
    with pytest.raises(pg.CheckViolationError) as chk_kind:
        await pg_db.execute(
            pg.update(CleaningTask)
            .set(task_kind_type_id=2)
            .where(CleaningTask.task_id == clean.task_id)
        )
    assert chk_kind.value.sqlstate == "23514"
    assert chk_kind.value.constraint == CleaningTask.__pg_resolved_checks__[0].name

    # 3. Cannot insert unknown `task_kind_type_id=99` into `Task`
    with pytest.raises((pg.CheckViolationError, pg.ForeignKeyViolationError)):
        await pg_db.execute(
            pg.insert(Task).values(
                Task(
                    room_id=rooms[0].room_id,
                    summary="Bad kind",
                    task_kind_type_id=99,
                )
            )
        )

    # Auto-joined CTI SELECT filtering on BOTH inherited parent cols and child cols!
    q_big_baths = (
        pg.select(Bath)
        .where((Bath.room_id == rooms[0].room_id) & (Bath.capacity_liters >= 500))
        .order_by(Bath.installed_on.asc())
        .tag("grid.large_baths")
    )
    big_baths = await pg_db.all(q_big_baths)
    assert big_baths == [bath]

    # Graph traversal: multiple FKs to same target are ambiguous without `via=`;
    # CTI subtype joins cleanly via its inherited FK!
    with pytest.raises(pg.JoinLintError, match="ambiguous join"):
        pg.select(Keycard).join(AccessZoneType)

    q_clean_room = (
        pg.select(CleaningTask)
        .join(Room, via=CleaningTask.room_id)
        .columns(CleaningTask.summary, CleaningTask.extra_towels, Room.number, Room.floor)
        .where(CleaningTask.task_id == clean.task_id)
        .tag("grid.cleaning_with_room")
    )
    assert await pg_db.all(q_clean_room) == [("Deep scrub", 4, rooms[0].number, rooms[0].floor)]

    # Updating subtype column works; attempting to update parent column via subtype fails clearly
    await pg_db.execute(
        pg.update(Bath)
        .set(capacity_liters=1000)
        .where(Bath.room_fixture_id == bath.room_fixture_id)
    )
    assert (await pg_db.one(q_big_baths)).capacity_liters == 1000
    with pytest.raises(ValueError, match="owned by parent table"):
        pg_db._compile(
            pg.update(Bath)
            .set(installed_on=date(2026, 5, 1))
            .where(Bath.room_fixture_id == bath.room_fixture_id)
        )

    # RESTRICT (23001) blocks deleting a referenced Guest; deleting Task / RoomFixture cascades!
    booking = await pg_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guests[0].guest_id,
                stay=pg.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 3)),
                reference_code="GRID-RESTRICT-1",
            )
        )
        .returning(Booking)
    )
    with pytest.raises(pg.RestrictViolationError) as rest_exc:
        await pg_db.execute(pg.delete(Guest).where(Guest.guest_id == guests[0].guest_id))
    assert rest_exc.value.sqlstate == "23001"
    await pg_db.execute(pg.delete(Booking).where(Booking.booking_id == booking.booking_id))

    await pg_db.execute(pg.delete(Task).where(Task.task_id.in_any([clean.task_id, maint.task_id])))
    assert await pg_db.all(pg.select(CleaningTask)) == []
    assert await pg_db.all(pg.select(MaintenanceTask)) == []

    await pg_db.execute(
        pg.delete(RoomFixture).where(RoomFixture.room_fixture_id == bath.room_fixture_id)
    )
    assert await pg_db.all(pg.select(Bath)) == []

    plan_baths = await pg_db.explain(q_big_baths, disable_seqscan=True)
    plan_baths.assert_no_seq_scan()
    plan_clean = await pg_db.explain(q_clean_room, disable_seqscan=True)
    plan_clean.assert_no_seq_scan()
    assert any(name.startswith("pk_") for name in plan_clean.index_names)


async def test_cti_insert_without_returning_currval_and_insert_subtype_variants(
    dorm_db: TestDB,
) -> None:
    dorm, rooms, _guests = await seed_lisbon(dorm_db)

    # CTI insert without .returning(...)
    await dorm_db.execute(
        pg.insert(Bath).values(
            Bath(
                room_id=rooms[0].room_id,
                installed_on=date(2026, 4, 10),
                capacity_liters=650,
            )
        )
    )
    baths = await dorm_db.all(pg.select(Bath).where(Bath.capacity_liters == 650))
    assert len(baths) == 1

    # 1-RTT pipelined CTI insert using pg.currval(Room.room_id) for FK column!
    async with dorm_db.pipeline() as pipe:
        h_room = pipe.add(
            pg.insert(Room)
            .values(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="301",
                    floor=3,
                    room_category_type_id=rooms[0].room_category_type_id,
                    max_guests=2,
                )
            )
            .returning(Room)
        )
        pipe.add(
            pg.insert(CleaningTask).values(
                CleaningTask(
                    room_id=pg.currval(Room.room_id),
                    summary="Currval room prep",
                    extra_towels=3,
                    peanut_refill_kg=6,
                )
            )
        )
    new_room = h_room.one()

    # insert_subtype with column .returning(...) and without .returning(...)
    f1 = await dorm_db.one(
        pg.insert(RoomFixture)
        .values(RoomFixture(room_id=new_room.room_id, installed_on=date(2026, 4, 11)))
        .returning(RoomFixture)
    )
    (cap_out,) = await dorm_db.one(
        pg.insert_subtype(
            Bath,
            room_fixture_id=f1.room_fixture_id,
            capacity_liters=800,
        ).returning(Bath.capacity_liters)
    )
    assert cap_out == 800

    f2 = await dorm_db.one(
        pg.insert(RoomFixture)
        .values(RoomFixture(room_id=new_room.room_id, installed_on=date(2026, 4, 12)))
        .returning(RoomFixture)
    )
    await dorm_db.execute(
        pg.insert_subtype(
            TrunkShower,
            room_fixture_id=f2.room_fixture_id,
            nozzle_count=8,
        )
    )
    showers = await dorm_db.all(
        pg.select(TrunkShower).where(TrunkShower.room_fixture_id == f2.room_fixture_id)
    )
    assert len(showers) == 1
    assert showers[0].nozzle_count == 8
