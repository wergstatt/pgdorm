from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.runtime import ExplainOptions
from pgdorm.testing import (
    TestDB,
)
from pgdorm.types import Range
from schema_guardrails import AccessZoneType, Keycard, KeycardBatch
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTierType,
    Rate,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
)
from tests.test_support.factories import seed_full_dorm


async def test_uuidv7_virtual_generated_and_returning_old_new(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)

    # Client-generated UUIDv7 via Rust (zero RTT dependency!)
    client_uid = pgd.new_uuidv7()
    assert client_uid.version == 7

    draft = Guest(
        email="jumbo@savanna.org",
        first_name="Jumbo",
        last_name="Kalahari",
        peanut_points=100,
    )
    created = await pg_db.one(
        pgd.insert(Guest).values(draft).returning(Guest).tag("pg18.insert_guest")
    )
    assert created.public_id.version == 7
    assert created.full_name == "Jumbo Kalahari"
    assert created == pg_snapshot(name="created_guest")

    # Attempting to write to a VIRTUAL generated column fails fast in Python
    with pytest.raises(ValueError, match="generated column"):
        pgd.update(Guest).set(full_name="Override Attempt")

    # PG 18 RETURNING OLD & NEW computes before/after deltas in 1 statement with zero triggers!
    delta = await pg_db.one(
        pgd.update(Guest)
        .set(last_name="Okavango", peanut_points=250)
        .where(Guest.guest_id == created.guest_id)
        .returning(
            Guest.public_id,
            pgd.old(Guest.last_name),
            pgd.new(Guest.last_name),
            pgd.old(Guest.full_name),
            pgd.new(Guest.full_name),
            pgd.old(Guest.peanut_points),
            pgd.new(Guest.peanut_points),
        )
        .tag("pg18.update_guest_returning_old_new")
    )
    assert delta == pg_snapshot(name="guest_update_old_new")

    q_upd_old_new = (
        pgd.update(Guest)
        .set(last_name="Okavango")
        .where(Guest.public_id == pgd.new_uuidv7())
        .returning(pgd.old(Guest.full_name), pgd.new(Guest.full_name))
        .tag("pg18.update_guest_returning_old_new")
    )
    assert await pg_db.explain(q_upd_old_new, ExplainOptions(disable_seqscan=True)) is not None


async def test_temporal_without_overlaps_and_range_codec(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    room = seed.rooms[2]  # seeded stay: 2026-05-01 .. 2026-05-04 for the first Lisbon booking
    second_booking = seed.bookings[1]
    adjacent = Range(lower=date(2026, 5, 4), upper=date(2026, 5, 7))
    overlapping = Range(lower=date(2026, 5, 3), upper=date(2026, 5, 5))

    # Adjacent (non-overlapping) half-open range succeeds!
    await dorm_db.execute(
        pgd.insert(RoomAssignment).values(
            RoomAssignment(
                room_id=room.room_id, stay=adjacent, booking_id=second_booking.booking_id
            )
        )
    )

    # Overlapping range for the same room is rejected natively by PG 18 WITHOUT OVERLAPS PK!
    with pytest.raises(pgd.errors.ExclusionViolationError) as exc_info:
        await dorm_db.execute(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=room.room_id, stay=overlapping, booking_id=second_booking.booking_id
                )
            )
        )
    tpk_name = RoomAssignment.__pg_resolved_temporal__[0].name
    assert tpk_name is not None
    assert exc_info.value.sqlstate == "23P01"
    assert exc_info.value.constraint_name == tpk_name

    # Range overlap query (`&&`) hits the PG 18 temporal GiST PK index!
    q_overlap = (
        pgd.select(RoomAssignment)
        .where((RoomAssignment.room_id == room.room_id) & RoomAssignment.stay.overlaps(overlapping))
        .order_by(RoomAssignment.stay.asc())
        .tag("pg18.find_overlapping_assignments")
    )
    hits = await dorm_db.all(q_overlap)
    assert [h.stay for h in hits] == [
        Range(lower=date(2026, 5, 1), upper=date(2026, 5, 4)),
        adjacent,
    ]

    plan_overlap = await dorm_db.explain(q_overlap, ExplainOptions(disable_seqscan=True))
    plan_overlap.assert_no_seq_scan()
    plan_overlap.assert_uses_index(tpk_name)


@pytest.mark.negative_guardrail
async def test_create_all_gist_extension_hint_and_error_passthrough(pg_db: TestDB) -> None:
    # A column type without a GiST opclass (text[] has none in btree_gist) triggers PG 42704
    # on `access method "gist"`, exercising the actionable btree_gist hint in create_all().
    class ArrayTemporalSlot(pgd.Table, schema="public"):
        array_temporal_slot_id: pgd.Col[int] = pgd.pk()
        tags: pgd.Col[list[str]] = pgd.col()
        during: pgd.Col[Range[datetime]] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.TemporalUnique(cls.tags, cls.during),)

    with pytest.raises(pgd.errors.SchemaLintError, match="btree_gist") as exc_info:
        await pg_db.create_all(ArrayTemporalSlot)
    assert isinstance(exc_info.value.__cause__, pgd.errors.PostgresError)
    assert exc_info.value.__cause__.sqlstate == "42704"

    # Unrelated DDL PostgresErrors still propagate directly as PostgresError.
    class BadGeneratedExpr(pgd.Table, schema="public"):
        bad_generated_expr_id: pgd.Col[int] = pgd.pk()
        broken: pgd.Col[int] = pgd.generated()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (
                pgd.Generated(
                    cls.broken,
                    pgd.func("nonexistent_fn", cls.bad_generated_expr_id, returns=int),
                ),
            )

    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.create_all(BadGeneratedExpr)


async def test_unique_nulls_distinct_and_not_distinct_roundtrip(pg_db: TestDB) -> None:
    await pg_db.create_all(AccessZoneType, KeycardBatch, Keycard)
    batch = await pg_db.one(pgd.insert(KeycardBatch).returning(KeycardBatch))

    # First NULL row succeeds for both NOT_DISTINCT (`nfc_uid`) and DISTINCT (`printed_label`).
    await pg_db.execute(
        pgd.insert(Keycard).values(
            Keycard(
                keycard_batch_id=batch.keycard_batch_id,
                nfc_uid=None,
                printed_label=None,
                backup_access_zone_type_id=None,
            )
        )
    )

    # Second NULL in `nfc_uid` (UNIQUE NULLS NOT DISTINCT) is rejected by Postgres.
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(Keycard).values(
                Keycard(
                    keycard_batch_id=batch.keycard_batch_id,
                    nfc_uid=None,
                    printed_label=None,
                    backup_access_zone_type_id=AccessZoneType.SPA,
                )
            )
        )

    # Second NULL in `printed_label` (UNIQUE NULLS DISTINCT) succeeds cleanly.
    await pg_db.execute(
        pgd.insert(Keycard).values(
            Keycard(
                keycard_batch_id=batch.keycard_batch_id,
                nfc_uid="NFC-001",
                printed_label=None,
                backup_access_zone_type_id=AccessZoneType.SPA,
            )
        )
    )

    # Catalog introspection preserves `nulls_not_distinct` with zero migration drift.
    live = await pgdm.introspect_schema(pg_db, "ops")
    desired = pgdm.snapshot_from_tables(KeycardBatch, Keycard, schema="ops")
    assert pgdm.diff_snapshots(live, desired) == ()
    tbl = live.tables["keycard"]
    uq_by_cols = {u.columns: u.nulls_not_distinct for u in tbl.unique_constraints}
    assert uq_by_cols[("nfc_uid",)] is True
    assert uq_by_cols[("printed_label",)] is False

    # Standalone unique index with NULLS NOT DISTINCT also rejects duplicate NULLs and introspects.
    idx_snap = pgdm.IndexSnapshot(
        name="ix_keycard_backup_nulls_nd",
        columns=("backup_access_zone_type_id",),
        unique=True,
        nulls_not_distinct=True,
    )
    await pgdm.upgrade_schema(
        pg_db,
        (
            pgdm.Migration(
                version="20261206_nullnd",
                title="add_backup_zone_unique_nulls_nd",
                ops=(pgdm.CreateIndex(table="keycard", index=idx_snap),),
            ),
        ),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "ops")),
    )
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(Keycard).values(
                Keycard(
                    keycard_batch_id=batch.keycard_batch_id,
                    nfc_uid="NFC-002",
                    printed_label=None,
                    backup_access_zone_type_id=None,
                )
            )
        )
    live_with_idx = await pgdm.introspect_schema(pg_db, "ops")
    idx_by_name = {i.name: i.nulls_not_distinct for i in live_with_idx.tables["keycard"].indexes}
    assert idx_by_name["ix_keycard_backup_nulls_nd"] is True


async def test_rate_temporal_unique_rejects_overlapping_prices(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    lisbon = seed.dormitories[0]
    overlapping = Rate(
        dormitory_id=lisbon.dormitory_id,
        room_category_type_id=RoomCategory.PENTHOUSE,
        valid_during=Range(lower=date(2026, 5, 20), upper=date(2026, 6, 10)),
        nightly_price=Decimal("299.00"),
    )
    with pytest.raises(pgd.errors.ExclusionViolationError):
        await dorm_db.execute(pgd.insert(Rate).values(overlapping))

    june = Rate(
        dormitory_id=lisbon.dormitory_id,
        room_category_type_id=RoomCategory.PENTHOUSE,
        valid_during=Range(lower=date(2026, 6, 1), upper=date(2026, 7, 1)),
        nightly_price=Decimal("260.00"),
    )
    await dorm_db.execute(pgd.insert(Rate).values(june))
    prices = await dorm_db.all(
        pgd.select(Rate)
        .columns(Rate.nightly_price)
        .where(
            (Rate.dormitory_id == lisbon.dormitory_id)
            & (Rate.room_category_type_id == RoomCategory.PENTHOUSE)
        )
        .order_by(Rate.valid_during.asc())
    )
    assert prices == [(Decimal("240.00"),), (Decimal("260.00"),)]


async def test_not_enforced_constraints_ddl_introspect_and_alter_roundtrip(pg_db: TestDB) -> None:
    await pg_db.create_all(Region, Dormitory, RoomCategoryType)
    await pg_db.create_schema("ops")

    ops_base = pgdm.snapshot_from_tables(Room, schema="ops")
    room_tbl = ops_base.tables["room"]
    dorm_fk = next(f for f in room_tbl.foreign_keys if f.columns == ("dormitory_id",))
    weight_ck = next(c for c in room_tbl.checks if "max_weight_kg" in c.expr_sql)

    # 1. Create ops.room with NOT ENFORCED CHECK + cross-schema FK via migration on live PG 18.
    un_room = replace(
        room_tbl,
        foreign_keys=tuple(
            replace(f, enforced=False, validated=False) if f.name == dorm_fk.name else f
            for f in room_tbl.foreign_keys
        ),
        checks=tuple(
            replace(c, enforced=False, validated=False) if c.name == weight_ck.name else c
            for c in room_tbl.checks
        ),
    )
    snap_un = pgdm.SchemaSnapshot(schema="ops", tables={"room": un_room})
    empty = pgdm.SchemaSnapshot(schema="ops", tables={})
    m_init = pgdm.Migration(
        version="20261206_aaaaaa",
        title="init_not_enforced",
        ops=pgdm.diff_snapshots(empty, snap_un),
    )
    await pgdm.upgrade_schema(
        pg_db, (m_init,), schema="ops", policy=pgdm.MigrationPolicy(schemas=("core", "ops"))
    )

    # Live introspection reads conenforced=False with zero drift.
    live_un = await pgdm.introspect_schema(pg_db, "ops")
    live_fk = next(f for f in live_un.tables["room"].foreign_keys if f.name == dorm_fk.name)
    live_ck = next(c for c in live_un.tables["room"].checks if c.name == weight_ck.name)
    assert live_fk.enforced is False
    assert live_ck.enforced is False
    canon_un = await pgdm.canonicalize_snapshot_with_pg(pg_db, snap_un)
    assert pgdm.diff_snapshots(live_un, snap_un, canonical_desired=canon_un) == ()

    # Violating both NOT ENFORCED FK (dormitory_id=999999) and CHECK (max_weight_kg=10) succeeds!
    (bad_id,) = await pg_db.one(
        pgd.insert(Room)
        .values(
            Room(
                dormitory_id=999_999,
                room_category_type_id=RoomCategory.BUNK,
                number="UN-1",
                floor=1,
                max_weight_kg=10,
                max_guests=2,
            )
        )
        .returning(Room.room_id)
    )
    await pg_db.execute(pgd.delete(Room).where(Room.room_id == bad_id))

    # Seed a valid parent Region + Dormitory + Room before enabling enforcement.
    (reg_id,) = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region.region_id)
    )
    (dorm_id,) = await pg_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg_id,
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory.dormitory_id)
    )
    await pg_db.execute(
        pgd.insert(Room).values(
            Room(
                dormitory_id=dorm_id,
                room_category_type_id=RoomCategory.BUNK,
                number="OK-1",
                floor=1,
                max_weight_kg=1000,
                max_guests=2,
            )
        )
    )

    # 2. Flip NOT ENFORCED -> ENFORCED via diff_snapshots + AlterConstraintEnforced.
    snap_en = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "room": replace(
                un_room,
                foreign_keys=tuple(
                    replace(f, enforced=True, validated=True) if f.name == dorm_fk.name else f
                    for f in un_room.foreign_keys
                ),
                checks=tuple(
                    replace(c, enforced=True, validated=True) if c.name == weight_ck.name else c
                    for c in un_room.checks
                ),
            )
        },
    )
    canon_en = await pgdm.canonicalize_snapshot_with_pg(pg_db, snap_en)
    ops_en = pgdm.diff_snapshots(live_un, snap_en, canonical_desired=canon_en)
    assert ops_en == (
        pgdm.AlterConstraintEnforced(table="room", name=dorm_fk.name, enforced=True),
        pgdm.DropConstraint(
            table="room", name=weight_ck.name, constraint_kind=pgdm.enums.ConstraintKind.CHECK
        ),
        pgdm.AddCheck(table="room", check=replace(weight_ck, enforced=True, validated=True)),
    )
    m_en = pgdm.Migration(version="20261206_aaaaab", title="enforce_room_constraints", ops=ops_en)
    await pgdm.upgrade_schema(
        pg_db,
        (m_init, m_en),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "ops"), allow_breaking=True),
    )

    live_en = await pgdm.introspect_schema(pg_db, "ops")
    assert pgdm.diff_snapshots(live_en, snap_en, canonical_desired=canon_en) == ()
    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=dorm_id,
                    room_category_type_id=RoomCategory.BUNK,
                    number="BAD-CK",
                    floor=1,
                    max_weight_kg=10,
                    max_guests=2,
                )
            )
        )
    with pytest.raises(pgd.errors.ForeignKeyViolationError):
        await pg_db.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=999_999,
                    room_category_type_id=RoomCategory.BUNK,
                    number="BAD-FK",
                    floor=1,
                    max_weight_kg=1000,
                    max_guests=2,
                )
            )
        )

    # 3. Flip FK ENFORCED -> NOT ENFORCED + AddCheck(..., enforced=False) online=True.
    extra_ck = pgdm.CheckSnapshot(
        name="ck_room_floor_soft", expr_sql="floor >= 0", validated=False, enforced=False
    )
    m_off = pgdm.Migration(
        version="20261206_aaaaac",
        title="relax_fk_and_add_soft_floor",
        ops=(
            pgdm.AlterConstraintEnforced(table="room", name=dorm_fk.name, enforced=False),
            pgdm.AddCheck(table="room", check=extra_ck),
        ),
    )
    await pgdm.upgrade_schema(
        pg_db,
        (m_init, m_en, m_off),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "ops"), online=True, allow_breaking=True),
    )
    live_relaxed = await pgdm.introspect_schema(pg_db, "ops")
    fks = {f.name: f for f in live_relaxed.tables["room"].foreign_keys}
    cks = {c.name: c for c in live_relaxed.tables["room"].checks}
    assert fks[dorm_fk.name].enforced is False
    assert cks["ck_room_floor_soft"].enforced is False
    await pg_db.execute(
        pgd.insert(Room).values(
            Room(
                dormitory_id=999_999,
                room_category_type_id=RoomCategory.BUNK,
                number="SOFT-1",
                floor=-1,
                max_weight_kg=1000,
                max_guests=2,
            )
        )
    )


async def test_single_site_generated_and_partition_key_live_pg_roundtrip(pg_db: TestDB) -> None:
    from tests.test_support.model_fixtures import InlineGeneratedItem, InlineRangePartLog

    await pg_db.create_all(InlineGeneratedItem, InlineRangePartLog)
    await pg_db.create_partition(
        InlineRangePartLog,
        name="inline_range_part_log_2026_q1",
        bounds=pgd.PartitionBounds.range(
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 4, 1, tzinfo=UTC),
        ),
    )

    inserted = await pg_db.insert(
        InlineGeneratedItem(first_name="Jumbo", last_name="Kalahari", qty=3, unit_cents=250)
    )
    assert inserted.label_virtual == "Jumbo Kalahari"
    assert inserted.total_stored == 750

    log_row = await pg_db.insert(
        InlineRangePartLog(
            occurred_at=datetime(2026, 2, 15, 12, 0, tzinfo=UTC),
            message="gate opened",
        )
    )
    assert log_row.message == "gate opened"
    for cutoff, expected in (
        (datetime(2026, 1, 1, tzinfo=UTC), [log_row]),
        (datetime(2026, 3, 1, tzinfo=UTC), []),
    ):
        assert (
            await pg_db.all(
                pgd.select(InlineRangePartLog).where(InlineRangePartLog.occurred_at >= cutoff)
            )
            == expected
        )
