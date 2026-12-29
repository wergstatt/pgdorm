from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from examples.schema_guardrails import AccessZoneType, Keycard

import pgdorm as pgd
import pgdorm.migrate as pgdm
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


def test_sti_schema_lint_rules() -> None:
    # Subclassing a concrete Table without `variant=...` fails loudly
    with pytest.raises(pgd.errors.SchemaLintError, match="variant="):

        class AmbiguousChild(RoomFixture):
            extra: Col[str] = pgd.col()

    # Passing `variant=...` requires parent to declare `pg.discriminator(...)`
    with pytest.raises(pgd.errors.SchemaLintError, match="discriminator"):

        class UndiscriminatedVariant(RoomFixture, variant=TaskKind.CLEANING):
            extra: Col[str] = pgd.col()

    # Discriminated parent requires typed `variant=<EnumMember>` on subtypes
    with pytest.raises(pgd.errors.SchemaLintError, match="variant="):

        class MissingVariant(Task):
            extra: Col[str] = pgd.col()


async def test_fixture_composition_and_sti_tasks(
    pg_db: TestDB,
    pg_snapshot: Any,
) -> None:
    await create_dorm_schema(pg_db)
    dorm, rooms, guests = await seed_lisbon(pg_db)

    # Verify physical DDL normalization via read-only pg_catalog ORM:
    # `ops.bath` stores ONLY (bath_id, room_fixture_id, capacity_liters)
    bath_cols = await pg_db.all(
        pgd.select(pgm_catalog.PgAttribute)
        .columns(pgm_catalog.PgAttribute.attname)
        .join(pgdm.PgClass)
        .join(pgdm.PgNamespace)
        .where(
            (pgdm.PgNamespace.nspname == "ops")
            & (pgdm.PgClass.relname == "bath")
            & (pgm_catalog.PgAttribute.attnum > 0)
            & ~pgm_catalog.PgAttribute.attisdropped
        )
        .order_by(pgm_catalog.PgAttribute.attnum.asc())
    )
    assert [r[0] for r in bath_cols] == ["bath_id", "room_fixture_id", "capacity_liters"]

    # 1-RTT pipelined parent + 1:1 unique-FK role inserts via pg.currval!
    async with pg_db.trace() as tr_ins, pg_db.pipeline() as pipe:
        h_fix1 = pipe.add(
            pgd.insert(RoomFixture)
            .values(RoomFixture(room_id=rooms[0].room_id, installed_on=date(2026, 4, 1)))
            .returning(RoomFixture)
            .tag("grid.insert_fixture_bath")
        )
        h_bath = pipe.add(
            pgd.insert(Bath)
            .values(
                Bath(
                    room_fixture_id=pgd.fn.currval(RoomFixture.room_fixture_id),
                    capacity_liters=900,
                )
            )
            .returning(Bath)
            .tag("grid.insert_bath")
        )
        h_fix2 = pipe.add(
            pgd.insert(RoomFixture)
            .values(RoomFixture(room_id=rooms[1].room_id, installed_on=date(2026, 4, 2)))
            .returning(RoomFixture)
            .tag("grid.insert_fixture_shower")
        )
        h_shower = pipe.add(
            pgd.insert(TrunkShower)
            .values(
                TrunkShower(
                    room_fixture_id=pgd.fn.currval(RoomFixture.room_fixture_id),
                    nozzle_count=6,
                )
            )
            .returning(TrunkShower)
            .tag("grid.insert_shower")
        )
    assert tr_ins.rtts == 1
    fix1 = h_fix1.one()
    bath = h_bath.one()
    _fix2 = h_fix2.one()
    shower = h_shower.one()
    assert isinstance(bath, Bath)
    assert not hasattr(bath, "__dict__")
    assert bath.room_fixture_id == fix1.room_fixture_id
    assert bath.capacity_liters == 900
    assert shower.nozzle_count == 6

    # Composable 1:1 roles: promote an existing RoomFixture (`fix1`) to ALSO carry a TrunkShower!
    async with pg_db.trace() as tr_promote:
        co_located = await pg_db.one(
            pgd.insert(TrunkShower)
            .values(TrunkShower(room_fixture_id=fix1.room_fixture_id, nozzle_count=4))
            .returning(TrunkShower)
            .tag("grid.promote_fixture_to_shower")
        )
    assert tr_promote.rtts == 1
    assert co_located.room_fixture_id == fix1.room_fixture_id

    # STI Task subtypes backed by `TaskKindType` (`INT4` PK)
    async with (
        pg_db.trace() as tr_tasks,
        pg_db.transaction() as tx,
        tx.pipeline(commit=True) as p,
    ):
        h_clean = p.add(
            pgd.insert(CleaningTask)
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
            pgd.insert(MaintenanceTask)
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
        pgd.select(Task)
        .join(TaskKindType, require_using=True)
        .columns(Task.summary, TaskKindType.code)
        .order_by(Task.task_id.asc())
    )
    assert task_catalog == [("Deep scrub", "cleaning"), ("Weld rail", "maintenance")]

    # DB-enforced 1:1 unique FK prevents duplicate Bath role on the same RoomFixture
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(Bath).values(Bath(room_fixture_id=fix1.room_fixture_id, capacity_liters=500))
        )

    # Bare STI root inserts are rejected at query-build time (use concrete variant tables)
    with pytest.raises(pgd.errors.QueryBuildError, match="Cannot INSERT STI root"):
        pgd.insert(Task).values(
            Task(
                room_id=rooms[0].room_id,
                summary="Bad kind",
                task_kind_type_id=99,
            )
        )

    # Explicit JOIN on 1:1 composition filtering on BOTH RoomFixture and Bath cols
    q_big_baths = (
        pgd.select(Bath)
        .join(RoomFixture, require_using=True)
        .where((RoomFixture.room_id == rooms[0].room_id) & (Bath.capacity_liters >= 500))
        .order_by(RoomFixture.installed_on.asc())
        .tag("grid.large_baths")
    )
    big_baths = await pg_db.all(q_big_baths)
    assert big_baths == [bath]

    # Graph traversal: multiple FKs to same target are ambiguous without `via=`;
    # STI subtype joins cleanly via its inherited FK!
    with pytest.raises(pgd.errors.JoinLintError, match="ambiguous join"):
        pgd.select(Keycard).join(AccessZoneType)

    q_clean_room = (
        pgd.select(CleaningTask)
        .join(Room, via=CleaningTask.room_id)
        .columns(CleaningTask.summary, CleaningTask.extra_towels, Room.number, Room.floor)
        .where(CleaningTask.task_id == clean.task_id)
        .tag("grid.cleaning_with_room")
    )
    assert await pg_db.all(q_clean_room) == [("Deep scrub", 4, rooms[0].number, rooms[0].floor)]

    # Updating Bath column works directly
    await pg_db.execute(
        pgd.update(Bath)
        .set(capacity_liters=1000)
        .where(Bath.room_fixture_id == bath.room_fixture_id)
    )
    assert (await pg_db.one(q_big_baths)).capacity_liters == 1000

    # RESTRICT (23001) blocks deleting a referenced Guest; deleting Task / RoomFixture cascades!
    booking = await pg_db.one(
        pgd.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guests[0].guest_id,
                stay=pgd.types.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 3)),
                reference_code="GRID-RESTRICT-1",
            )
        )
        .returning(Booking)
    )
    with pytest.raises(pgd.errors.RestrictViolationError) as rest_exc:
        await pg_db.execute(pgd.delete(Guest).where(Guest.guest_id == guests[0].guest_id))
    assert rest_exc.value.sqlstate == "23001"
    await pg_db.execute(pgd.delete(Booking).where(Booking.booking_id == booking.booking_id))

    await pg_db.execute(pgd.delete(Task).where(Task.task_id.in_any([clean.task_id, maint.task_id])))
    assert await pg_db.all(pgd.select(CleaningTask)) == []
    assert await pg_db.all(pgd.select(MaintenanceTask)) == []

    await pg_db.execute(
        pgd.delete(RoomFixture).where(RoomFixture.room_fixture_id == fix1.room_fixture_id)
    )
    assert await pg_db.all(pgd.select(Bath)) == []

    plan_baths = await pg_db.explain(q_big_baths, pgd.ExplainOptions(disable_seqscan=True))
    plan_baths.assert_no_seq_scan()
    plan_clean = await pg_db.explain(q_clean_room, pgd.ExplainOptions(disable_seqscan=True))
    plan_clean.assert_no_seq_scan()
    assert any(name.startswith("pk_") for name in plan_clean.index_names)


async def test_sti_and_composition_currval_pipeline(
    dorm_db: TestDB,
) -> None:
    dorm, rooms, _guests = await seed_lisbon(dorm_db)

    # 1-RTT pipelined STI insert using pg.currval(Room.room_id) for FK column!
    async with dorm_db.pipeline() as pipe:
        h_room = pipe.add(
            pgd.insert(Room)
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
            pgd.insert(CleaningTask).values(
                CleaningTask(
                    room_id=pgd.fn.currval(Room.room_id),
                    summary="Currval room prep",
                    extra_towels=3,
                    peanut_refill_kg=6,
                )
            )
        )
    new_room = h_room.one()

    # 1:1 role inserts with column .returning(...) and without .returning(...)
    f1 = await dorm_db.one(
        pgd.insert(RoomFixture)
        .values(RoomFixture(room_id=new_room.room_id, installed_on=date(2026, 4, 11)))
        .returning(RoomFixture)
    )
    (cap_out,) = await dorm_db.one(
        pgd.insert(Bath)
        .values(Bath(room_fixture_id=f1.room_fixture_id, capacity_liters=800))
        .returning(Bath.capacity_liters)
    )
    assert cap_out == 800

    f2 = await dorm_db.one(
        pgd.insert(RoomFixture)
        .values(RoomFixture(room_id=new_room.room_id, installed_on=date(2026, 4, 12)))
        .returning(RoomFixture)
    )
    await dorm_db.execute(
        pgd.insert(TrunkShower).values(
            TrunkShower(room_fixture_id=f2.room_fixture_id, nozzle_count=8)
        )
    )
    showers = await dorm_db.all(
        pgd.select(TrunkShower).where(TrunkShower.room_fixture_id == f2.room_fixture_id)
    )
    assert len(showers) == 1
    assert showers[0].nozzle_count == 8
