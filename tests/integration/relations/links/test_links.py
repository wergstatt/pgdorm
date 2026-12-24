from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    Dormitory,
    FrontDeskNote,
    Guest,
    RatePlan,
    Region,
    StayQuote,
)
from tests.test_support.factories import seed_full_dorm, seed_lisbon


async def test_ternary_link_auto_index_dedup_and_chained_using_joins(
    dorm_db: TestDB,
    pg_snapshot: Any,
) -> None:
    # Verify leftmost-prefix dedup in live PG 18 `pg_indexes`:
    # Own PK `stay_quote_id` + composite FK `(dormitory_id, rate_plan_id)` covers
    # `dormitory_id` so NO redundant single-column `dormitory_id` index is created,
    # while `guest_id` and `(dormitory_id, rate_plan_id)` ARE auto-indexed!
    idx_cls = pgm_catalog.PgClass.alias("i")
    tbl_cls = pgm_catalog.PgClass.alias("t")
    idx_rows = await dorm_db.all(
        pgd.select(pgm_catalog.PgIndex)
        .join(idx_cls, on=pgm_catalog.PgIndex.indexrelid == idx_cls.oid)
        .join(tbl_cls, on=pgm_catalog.PgIndex.indrelid == tbl_cls.oid)
        .join(pgm_catalog.PgNamespace, on=tbl_cls.relnamespace == pgm_catalog.PgNamespace.oid)
        .columns(idx_cls.relname)
        .where((pgm_catalog.PgNamespace.nspname == "desk") & (tbl_cls.relname == "stay_quote"))
        .order_by(idx_cls.relname.asc())
    )
    idx_names = [r[0] for r in idx_rows]
    sq_snap = pgdm.snapshot_from_tables(
        Dormitory, Guest, RatePlan, StayQuote, schema="desk"
    ).tables["desk.stay_quote"]
    assert sq_snap.primary_key_name is not None
    expected_idx_names = sorted(
        [
            sq_snap.primary_key_name,
            *(u.name for u in sq_snap.unique_constraints),
            *(i.name for i in sq_snap.indexes),
        ]
    )
    assert idx_names == expected_idx_names

    dorm, _rooms, guests = await seed_lisbon(dorm_db)
    plan = await dorm_db.one(
        pgd.insert(RatePlan)
        .values(RatePlan(dormitory_id=dorm.dormitory_id, name="Summer Saver"))
        .returning(RatePlan)
    )
    await dorm_db.all(
        pgd.insert_many(
            StayQuote,
            [
                StayQuote(
                    dormitory_id=dorm.dormitory_id,
                    guest_id=guests[0].guest_id,
                    rate_plan_id=plan.rate_plan_id,
                    nightly_price=Decimal("180.00"),
                ),
                StayQuote(
                    dormitory_id=dorm.dormitory_id,
                    guest_id=guests[1].guest_id,
                    rate_plan_id=plan.rate_plan_id,
                    nightly_price=Decimal("160.00"),
                ),
            ],
        ).returning(StayQuote)
    )

    # Chained 4-table `JOIN ... USING (...)` (single + composite) with `require_using=True`!
    q_roster = (
        pgd.select(StayQuote)
        .join(RatePlan, require_using=True)
        .join(Guest, require_using=True)
        .join(Dormitory, via=StayQuote.dormitory_id, require_using=True)
        .columns(Dormitory.code, Guest.email, RatePlan.name)
        .where(
            (StayQuote.dormitory_id == dorm.dormitory_id)
            & (StayQuote.rate_plan_id == plan.rate_plan_id)
        )
        .order_by(Guest.guest_id.asc())
        .tag("links.project_roster")
    )
    roster = await dorm_db.all(q_roster)
    assert roster == pg_snapshot(name="ternary_project_roster")

    plan_roster = await dorm_db.explain(q_roster, pgd.ExplainOptions(disable_seqscan=True))
    plan_roster.assert_no_seq_scan()
    # Every table in the 4-way USING join uses an index (zero Seq Scans!)
    rp_uq = RatePlan.__pg_resolved_uniques__[0].name
    assert rp_uq is not None
    plan_roster.assert_uses_index(rp_uq)

    # Querying by the composite FK `(dormitory_id, rate_plan_id)` directly:
    q_by_plan = (
        pgd.select(StayQuote)
        .where(
            (StayQuote.dormitory_id == dorm.dormitory_id)
            & (StayQuote.rate_plan_id == plan.rate_plan_id)
        )
        .tag("links.stay_quotes_by_plan")
    )
    plan_by_plan = await dorm_db.explain(q_by_plan, pgd.ExplainOptions(disable_seqscan=True))
    plan_by_plan.assert_no_seq_scan()
    plan_fk_idx = next(
        i.name for i in sq_snap.indexes if i.columns == ("dormitory_id", "rate_plan_id")
    )
    plan_by_plan.assert_uses_index(plan_fk_idx)


async def test_typed_projections_and_xmin_optimistic_locking(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    dorm_id = seed.dormitories[0].dormitory_id

    # E9: INSERT RETURNING hydrates PostgreSQL system `xmin`
    ada = await dorm_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm_id, message="Ada"))
        .returning(FrontDeskNote)
    )
    grace = await dorm_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm_id, message="Grace"))
        .returning(FrontDeskNote)
    )
    assert isinstance(ada.xmin, int)
    assert ada.xmin > 0

    # E8: ty statically infers exact tuple element types for .columns(...) and .returning(...)
    proj_2: list[tuple[int, str]] = await dorm_db.all(
        pgd.select(FrontDeskNote)
        .columns(FrontDeskNote.front_desk_note_id, FrontDeskNote.message)
        .where(
            FrontDeskNote.front_desk_note_id.in_any(
                [ada.front_desk_note_id, grace.front_desk_note_id]
            )
        )
        .order_by(FrontDeskNote.message.asc())
    )
    assert proj_2 == [(ada.front_desk_note_id, "Ada"), (grace.front_desk_note_id, "Grace")]

    ret_2: tuple[int, str] = await dorm_db.one(
        pgd.update(FrontDeskNote)
        .set(message="Mathematician")
        .where(FrontDeskNote.front_desk_note_id == ada.front_desk_note_id)
        .returning(FrontDeskNote.front_desk_note_id, FrontDeskNote.message)
    )
    assert ret_2 == (ada.front_desk_note_id, "Mathematician")

    # E9: Stale `ada.xmin` after the concurrent UPDATE above MUST raise OptimisticLockError!
    with pytest.raises(pgd.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.update_versioned(ada, pgd.Patch(FrontDeskNote, message="Stale write"))

    # Freshly loaded `ada_fresh` has updated `xmin`; update_versioned succeeds in 1 RTT!
    ada_fresh = await dorm_db.one(
        pgd.select(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == ada.front_desk_note_id)
    )
    assert ada_fresh.xmin is not None
    assert ada_fresh.xmin != ada.xmin
    async with dorm_db.trace() as tr_ver:
        ada_v2 = await dorm_db.update_versioned(
            ada_fresh, pgd.Patch(FrontDeskNote, message="Analyst")
        )
    assert tr_ver.rtts == 1
    assert ada_v2.message == "Analyst"
    assert ada_v2.xmin is not None
    assert ada_v2.xmin != ada_fresh.xmin

    # E9 guardrails: unsaved instance (xmin=None) and non-locked table
    with pytest.raises(pgd.OptimisticLockError, match="without a hydrated xmin"):
        await dorm_db.update_versioned(
            FrontDeskNote(dormitory_id=dorm_id, message="Unsaved"),
            pgd.Patch(FrontDeskNote, message="x"),
        )

    with pytest.raises(pgd.SchemaLintError, match="optimistic_lock=True"):
        await dorm_db.update_versioned(
            Region(region_id=1, code="EUR", name="Europe"),
            pgd.Patch(Region, name="Updated"),
        )

    # Symmetric delete_versioned(instance): stale xmin fails, current xmin deletes in 1 RTT
    with pytest.raises(pgd.OptimisticLockError, match="without a hydrated xmin"):
        await dorm_db.delete_versioned(FrontDeskNote(dormitory_id=dorm_id, message="Unsaved"))
    with pytest.raises(pgd.SchemaLintError, match="optimistic_lock=True"):
        await dorm_db.delete_versioned(Region(region_id=1, code="EUR", name="Europe"))
    with pytest.raises(pgd.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.delete_versioned(ada_fresh)
    async with dorm_db.trace() as tr_del:
        await dorm_db.delete_versioned(ada_v2)
    assert tr_del.rtts == 1
    assert await dorm_db.get(FrontDeskNote, ada_v2.front_desk_note_id) is None


async def test_booking_guests_link_many_guests_to_many_bookings(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    async with dorm_db.trace() as tr:
        party = await dorm_db.all(
            pgd.select(Booking)
            .join(BookingGuest)
            .join(Guest, via=BookingGuest.guest_id)
            .columns(Booking.reference_code, Guest.first_name)
            .where(Booking.booking_id == seed.bookings[0].booking_id)
            .order_by(Guest.first_name.asc())
        )
    assert tr.rtts == 1
    assert [name for _, name in party] == ["Jumbo", "Pip"]


async def test_front_desk_note_rejects_stale_xmin_updates(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    note = await dorm_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=seed.dormitories[0].dormitory_id, message="Extra hay"))
        .returning(FrontDeskNote)
    )
    by_id = pgd.select(FrontDeskNote).where(
        FrontDeskNote.front_desk_note_id == note.front_desk_note_id
    )
    first, stale = await dorm_db.one(by_id), await dorm_db.one(by_id)
    await dorm_db.update_versioned(first, pgd.Patch(FrontDeskNote, message="Extra hay + peanuts"))
    with pytest.raises(pgd.OptimisticLockError):
        await dorm_db.update_versioned(stale, pgd.Patch(FrontDeskNote, message="Quiet floor"))
    assert (await dorm_db.one(by_id)).message == "Extra hay + peanuts"


async def test_nested_and_included_optimistic_lock_xmin_hydration(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    dorm_with_note = seed.dormitories[0]
    dorm_without_note = seed.dormitories[1]
    note = await dorm_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm_with_note.dormitory_id, message="Fresh hay"))
        .returning(FrontDeskNote)
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithOptNote:
        code: str
        front_desk_note: FrontDeskNote | None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithNotes:
        code: str
        notes: list[FrontDeskNote]

    # 1. Nested Table field inside .into(Dto) hydrates xmin (and None for outer-join miss)
    joined_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .left_join(FrontDeskNote)
        .where(
            Dormitory.dormitory_id.in_any(
                [dorm_with_note.dormitory_id, dorm_without_note.dormitory_id]
            )
        )
        .order_by(Dormitory.dormitory_id.asc())
        .into(_DormWithOptNote)
    )
    assert len(joined_rows) == 2
    hit_row, miss_row = joined_rows
    assert miss_row.front_desk_note is None
    assert hit_row.front_desk_note is not None
    assert hit_row.front_desk_note.front_desk_note_id == note.front_desk_note_id
    assert hit_row.front_desk_note.xmin == note.xmin

    updated_from_join = await dorm_db.update_versioned(
        hit_row.front_desk_note, pgd.Patch(FrontDeskNote, message="Fresh hay + water")
    )
    assert updated_from_join.message == "Fresh hay + water"
    assert updated_from_join.xmin is not None
    assert updated_from_join.xmin != note.xmin

    # 2. Nested TableCollection inside Select.include().into(Dto) hydrates xmin via JSONB
    included_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .include(
            FrontDeskNote,
            alias="notes",
            order_by=FrontDeskNote.front_desk_note_id.asc(),
        )
        .where(Dormitory.dormitory_id == dorm_with_note.dormitory_id)
        .into(_DormWithNotes)
    )
    assert len(included_rows) == 1
    inc_note = included_rows[0].notes[0]
    assert inc_note.xmin == updated_from_join.xmin

    updated_from_inc = await dorm_db.update_versioned(
        inc_note, pgd.Patch(FrontDeskNote, message="Fresh hay + water + peanuts")
    )
    assert updated_from_inc.message == "Fresh hay + water + peanuts"
    with pytest.raises(pgd.OptimisticLockError):
        await dorm_db.update_versioned(inc_note, pgd.Patch(FrontDeskNote, message="Stale"))
