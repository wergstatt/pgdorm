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
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.update(ada, pgd.Patch(FrontDeskNote, message="Stale write"))

    # Freshly loaded `ada_fresh` has updated `xmin`; update succeeds in 1 RTT!
    ada_fresh = await dorm_db.one(
        pgd.select(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == ada.front_desk_note_id)
    )
    assert ada_fresh.xmin is not None
    assert ada_fresh.xmin != ada.xmin
    async with dorm_db.trace() as tr_ver:
        ada_v2 = await dorm_db.update(ada_fresh, pgd.Patch(FrontDeskNote, message="Analyst"))
    assert tr_ver.rtts == 1
    assert ada_v2.message == "Analyst"
    assert ada_v2.xmin is not None
    assert ada_v2.xmin != ada_fresh.xmin

    # Guardrails: unsaved instance (xmin=None) and version= on non-locked table
    with pytest.raises(pgd.errors.OptimisticLockError, match="without a hydrated xmin"):
        await dorm_db.update(
            FrontDeskNote(dormitory_id=dorm_id, message="Unsaved"),
            pgd.Patch(FrontDeskNote, message="x"),
        )
    with pytest.raises(pgd.errors.SchemaLintError, match="optimistic_lock=True"):
        await dorm_db.update(1, pgd.Patch(Region, name="Updated"), version=1)

    # Symmetric delete(instance): stale xmin fails, current xmin deletes in 1 RTT
    with pytest.raises(pgd.errors.OptimisticLockError, match="without a hydrated xmin"):
        await dorm_db.delete(FrontDeskNote(dormitory_id=dorm_id, message="Unsaved"))
    with pytest.raises(pgd.errors.SchemaLintError, match="optimistic_lock=True"):
        await dorm_db.delete(Region, 1, version=1)
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.delete(ada_fresh)
    async with dorm_db.trace() as tr_del:
        assert await dorm_db.delete(ada_v2) is True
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
    await dorm_db.update(first, pgd.Patch(FrontDeskNote, message="Extra hay + peanuts"))
    with pytest.raises(pgd.errors.OptimisticLockError):
        await dorm_db.update(stale, pgd.Patch(FrontDeskNote, message="Quiet floor"))
    assert (await dorm_db.one(by_id)).message == "Extra hay + peanuts"


async def test_update_and_delete_instance_auto_enforce_optimistic_lock(dorm_db: TestDB) -> None:
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _NoteView:
        front_desk_note_id: int
        message: str

    seed = await seed_full_dorm(dorm_db)
    dorm_id = seed.dormitories[0].dormitory_id

    # 1. Pool.update(instance, patch) & Pool.delete(instance) auto-enforce xmin
    n1 = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="v1"))
    n1_v2 = await dorm_db.update(n1, pgd.Patch(FrontDeskNote, message="v2"))
    assert n1_v2.message == "v2"
    assert n1_v2.xmin != n1.xmin
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.update(n1, pgd.Patch(FrontDeskNote, message="stale"))
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.delete(n1)
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.delete(n1, into=_NoteView)
    deleted_view = await dorm_db.delete(n1_v2, into=_NoteView)
    assert deleted_view == _NoteView(front_desk_note_id=n1_v2.front_desk_note_id, message="v2")

    n2 = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="del-bool"))
    assert await dorm_db.delete(n2) is True

    # PK-keyed update/delete on optimistic_lock=True require explicit version=<int> or version=None
    n3 = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="pk-escape"))
    assert n3.xmin is not None
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires version="):
        await dorm_db.update(n3.front_desk_note_id, pgd.Patch(FrontDeskNote, message="no-ver"))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires version="):
        await dorm_db.delete(FrontDeskNote, n3.front_desk_note_id)

    # Matching version succeeds in 1 RTT; stale version -> 409; missing key -> 404
    async with dorm_db.trace() as tr_key:
        n3_v2 = await dorm_db.update(
            n3.front_desk_note_id, pgd.Patch(FrontDeskNote, message="pk-v2"), version=n3.xmin
        )
    assert tr_key.rtts == 1
    assert n3_v2.message == "pk-v2"
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.update(
            n3.front_desk_note_id, pgd.Patch(FrontDeskNote, message="pk-stale"), version=n3.xmin
        )
    with pytest.raises(pgd.errors.NoResultError):
        await dorm_db.update(999_999, pgd.Patch(FrontDeskNote, message="pk-miss"), version=n3.xmin)

    # Delete by key distinguishes 409 (stale version) vs 404 (missing key) for bool and into=
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.delete(FrontDeskNote, n3.front_desk_note_id, version=n3.xmin)
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.delete(FrontDeskNote, n3.front_desk_note_id, version=n3.xmin, into=_NoteView)
    assert await dorm_db.delete(FrontDeskNote, 999_999, version=n3.xmin) is False
    with pytest.raises(pgd.errors.NoResultError):
        await dorm_db.delete(FrontDeskNote, 999_999, version=n3.xmin, into=_NoteView)
    n3_del_view = await dorm_db.delete(
        FrontDeskNote, n3.front_desk_note_id, version=n3_v2.xmin, into=_NoteView
    )
    assert n3_del_view.message == "pk-v2"

    # Explicit version=None opt-out skips xmin check on both update and delete
    n3b = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="opt-out"))
    n3b_upd = await dorm_db.update(
        n3b.front_desk_note_id, pgd.Patch(FrontDeskNote, message="opt-out-v2"), version=None
    )
    assert n3b_upd.message == "opt-out-v2"
    with pytest.raises(pgd.errors.NoResultError):
        await dorm_db.update(999_999, pgd.Patch(FrontDeskNote, message="pk-miss"), version=None)
    assert await dorm_db.delete(FrontDeskNote, n3b.front_desk_note_id, version=None) is True
    assert await dorm_db.delete(FrontDeskNote, n3b.front_desk_note_id, version=None) is False

    # 2. Transaction.update(instance, patch) & Transaction.delete(instance) auto-enforce xmin
    n4 = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="tx-v1"))
    async with dorm_db.transaction() as tx:
        n4_v2 = await tx.update(n4, pgd.Patch(FrontDeskNote, message="tx-v2"))
        assert n4_v2.message == "tx-v2"
        with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
            await tx.update(n4, pgd.Patch(FrontDeskNote, message="tx-stale"))
        with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
            await tx.delete(n4)
        with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
            await tx.delete(n4, into=_NoteView)
        tx_view = await tx.delete(n4_v2, into=_NoteView)
        assert tx_view.message == "tx-v2"

        n5 = await tx.insert(FrontDeskNote(dormitory_id=dorm_id, message="tx-del-bool"))
        assert await tx.delete(n5) is True

        # Non-locked table delete(into=...) inside tx still works unversioned
        reg = await tx.insert(Region(code="TXOPT", name="TxOpt"))
        reg_del = await tx.delete(reg, into=Region)
        assert reg_del.code == "TXOPT"
        with pytest.raises(pgd.errors.NoResultError):
            await tx.delete(reg, into=Region)

    # 3. Pipeline.update(instance, patch) & Pipeline.delete(instance) auto-enforce xmin on flush
    n6 = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="pipe-v1"))
    async with dorm_db.pipeline() as pipe:
        h_upd = pipe.update(n6, pgd.Patch(FrontDeskNote, message="pipe-v2"))
    n6_v2 = h_upd.one()
    assert n6_v2.message == "pipe-v2"
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        async with dorm_db.pipeline() as pipe:
            pipe.update(n6, pgd.Patch(FrontDeskNote, message="pipe-stale"))
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        async with dorm_db.pipeline() as pipe:
            pipe.delete(n6)
    async with dorm_db.pipeline() as pipe:
        h_del = pipe.delete(n6_v2)
    assert h_del.rows_affected == 1

    # 4. Pipeline by-key versioned update/delete: 1 RTT with 409 vs 404 distinction
    n7 = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="pipe-key-v1"))
    assert n7.xmin is not None
    async with dorm_db.trace() as tr_pk, dorm_db.pipeline() as pipe:
        h_pk_ok = pipe.update(
            n7.front_desk_note_id, pgd.Patch(FrontDeskNote, message="pipe-key-v2"), version=n7.xmin
        )
    assert tr_pk.rtts == 1
    n7_v2 = h_pk_ok.one()
    assert n7_v2.message == "pipe-key-v2"
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        async with dorm_db.pipeline() as pipe:
            pipe.update(
                n7.front_desk_note_id,
                pgd.Patch(FrontDeskNote, message="pipe-key-stale"),
                version=n7.xmin,
            )
    async with dorm_db.trace() as tr_miss, dorm_db.pipeline() as pipe:
        h_pk_miss = pipe.update(
            999_999, pgd.Patch(FrontDeskNote, message="pipe-key-404"), version=n7.xmin
        )
        h_del_miss = pipe.delete(FrontDeskNote, 999_999, version=n7.xmin)
    assert tr_miss.rtts == 1
    with pytest.raises(pgd.errors.NoResultError):
        h_pk_miss.one()
    assert h_del_miss.rows_affected == 0
    with pytest.raises(pgd.errors.OptimisticLockError, match="Concurrent modification"):
        async with dorm_db.pipeline() as pipe:
            pipe.delete(FrontDeskNote, n7.front_desk_note_id, version=n7.xmin)
    async with dorm_db.pipeline() as pipe:
        h_pk_del = pipe.delete(FrontDeskNote, n7.front_desk_note_id, version=n7_v2.xmin)
    assert h_pk_del.rows_affected == 1


async def test_unified_insert_single_and_bulk_rows_live_pg(dorm_db: TestDB) -> None:
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RegionSummary:
        region_id: int
        code: str

    # 1. Query-builder unified pgd.insert(T).values(rows) & pgd.insert(rows)
    qb_rows = await dorm_db.all(
        pgd.insert(Region)
        .values(
            [Region(code="UQB1", name="Unified QB 1"), Region(code="UQB2", name="Unified QB 2")]
        )
        .returning(Region)
    )
    assert [r.code for r in qb_rows] == ["UQB1", "UQB2"]
    short_rows = await dorm_db.all(
        pgd.insert([Region(code="USH1", name="Unified Short 1")]).returning(Region)
    )
    assert [r.code for r in short_rows] == ["USH1"]

    # 2. Pool.insert(rows) — empty, Table sequence, Create sequence with into= and tag=
    assert await dorm_db.insert([]) == []
    pool_rows = await dorm_db.insert(
        [
            pgd.Create(Region, code="UPL1", name="Pool Bulk 1"),
            pgd.Create(Region, code="UPL2", name="Pool Bulk 2"),
        ],
        into=_RegionSummary,
        tag="links.pool_bulk_ins",
    )
    assert [r.code for r in pool_rows] == ["UPL1", "UPL2"]

    # 3. Transaction.insert(rows) & Pipeline.insert(rows) in 1 RTT
    async with dorm_db.transaction() as tx:
        assert await tx.insert([]) == []
        tx_rows = await tx.insert([Region(code="UTX1", name="Tx Bulk 1")])
        assert [r.code for r in tx_rows] == ["UTX1"]

    async with dorm_db.trace() as tr, dorm_db.pipeline() as pipe:
        h_empty = pipe.insert([])
        h_bulk = pipe.insert(
            [Region(code="UPP1", name="Pipe Bulk 1"), Region(code="UPP2", name="Pipe Bulk 2")],
            into=_RegionSummary,
            tag="links.pipe_bulk_ins",
        )
    assert tr.rtts == 1
    assert h_empty.all() == []
    assert [r.code for r in h_bulk.all()] == ["UPP1", "UPP2"]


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

    updated_from_join = await dorm_db.update(
        hit_row.front_desk_note, pgd.Patch(FrontDeskNote, message="Fresh hay + water")
    )
    assert updated_from_join.message == "Fresh hay + water"
    assert updated_from_join.xmin is not None
    assert updated_from_join.xmin != note.xmin

    # 2. Nested TableCollection inside Select.include().into(Dto) hydrates xmin via JSONB
    included_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .include(
            pgd.include(
                FrontDeskNote,
                alias="notes",
                order_by=FrontDeskNote.front_desk_note_id.asc(),
            )
        )
        .where(Dormitory.dormitory_id == dorm_with_note.dormitory_id)
        .into(_DormWithNotes)
    )
    assert len(included_rows) == 1
    inc_note = included_rows[0].notes[0]
    assert inc_note.xmin == updated_from_join.xmin

    updated_from_inc = await dorm_db.update(
        inc_note, pgd.Patch(FrontDeskNote, message="Fresh hay + water + peanuts")
    )
    assert updated_from_inc.message == "Fresh hay + water + peanuts"
    with pytest.raises(pgd.errors.OptimisticLockError):
        await dorm_db.update(inc_note, pgd.Patch(FrontDeskNote, message="Stale"))


async def test_decorrelated_columnar_include_edge_cases_and_sql_coverage(dorm_db: TestDB) -> None:
    from datetime import date

    from pydantic import BaseModel

    from pgdorm.testing import SqlBranchKind, sql_coverage
    from tests.test_support.dorm import (
        BookingChannel,
        BookingStatus,
        CardPayment,
        Charge,
        ChargeKind,
        ChargeKindType,
        Payment,
        Room,
        RoomCategory,
    )

    dorm_with_rooms, _rooms, guests = await seed_lisbon(dorm_db)
    dorm_empty = await dorm_db.insert(
        Dormitory(
            code="DEC2",
            name="Decorr Empty",
            city="Faro",
            country="PT",
            timezone="Europe/Lisbon",
            opened_on=date(2025, 1, 1),
        )
    )
    extra_rooms = await dorm_db.insert_many(
        [
            Room(
                dormitory_id=dorm_with_rooms.dormitory_id,
                number="901",
                floor=9,
                room_category_type_id=RoomCategory.PRIVATE,
                max_weight_kg=6_000,
                max_guests=3,
                amenities=["hay", "mud-tub"],
            ),
            Room(
                dormitory_id=dorm_with_rooms.dormitory_id,
                number="902",
                floor=9,
                room_category_type_id=RoomCategory.PRIVATE,
                max_weight_kg=6_000,
                max_guests=3,
                amenities=["peanuts"],
            ),
        ]
    )
    alice, bob, carol = guests[0], guests[1], guests[2]
    b1, b2, b3 = await dorm_db.insert_many(
        [
            Booking(
                dormitory_id=dorm_with_rooms.dormitory_id,
                primary_guest_id=alice.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 3)),
                reference_code="DEC-001",
            ),
            Booking(
                dormitory_id=dorm_with_rooms.dormitory_id,
                primary_guest_id=bob.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pgd.types.Range(lower=date(2026, 7, 4), upper=date(2026, 7, 6)),
                reference_code="DEC-002",
            ),
            Booking(
                dormitory_id=dorm_with_rooms.dormitory_id,
                primary_guest_id=carol.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pgd.types.Range(lower=date(2026, 7, 7), upper=date(2026, 7, 9)),
                reference_code="DEC-003",
            ),
        ]
    )
    await dorm_db.execute(
        pgd.insert_many(
            BookingGuest,
            [
                BookingGuest(booking_id=b1.booking_id, guest_id=bob.guest_id),
                BookingGuest(booking_id=b1.booking_id, guest_id=carol.guest_id),
            ],
        )
    )
    p1, p2 = await dorm_db.insert_many(
        [
            CardPayment(booking_id=b1.booking_id, amount=Decimal("42.50"), card_last4="1111"),
            CardPayment(booking_id=b1.booking_id, amount=Decimal("10.00"), card_last4="2222"),
        ]
    )
    c1, c2, c3 = await dorm_db.insert_many(
        [
            Charge(
                booking_id=b1.booking_id,
                charge_kind_type_id=ChargeKind.PEANUT_BAR,
                description="Item 1",
                quantity=1,
                unit_price=Decimal("20.00"),
            ),
            Charge(
                booking_id=b1.booking_id,
                charge_kind_type_id=ChargeKind.PEANUT_BAR,
                description="Item 2",
                quantity=1,
                unit_price=Decimal("30.00"),
            ),
            Charge(
                booking_id=b1.booking_id,
                charge_kind_type_id=ChargeKind.PEANUT_BAR,
                description="Item 3",
                quantity=1,
                unit_price=Decimal("40.00"),
            ),
        ]
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _PayDto:
        payment_id: int
        amount: Decimal

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingM2mMixed:
        reference_code: str
        companions: list[Guest]
        payments: list[_PayDto]
        top_charges: list[Charge]

    # 1. M:N + 1:N columnar DTO + limit= LATERAL + unprojected ORDER BY + LIMIT/OFFSET
    q_mixed = (
        pgd.select(Booking)
        .where(Booking.booking_id.in_any([b1.booking_id, b2.booking_id, b3.booking_id]))
        .include(
            pgd.include(
                Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc()
            )
        )
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .include(
            pgd.include(Charge, alias="top_charges", order_by=Charge.charge_id.desc(), limit=2)
        )
        .order_by(Booking.booking_id.desc())
        .limit(2)
        .offset(1, reason="verify offset order preservation")
        .into(_BookingM2mMixed)
    )
    mixed_rows = await dorm_db.all(q_mixed)
    assert [r.reference_code for r in mixed_rows] == ["DEC-002", "DEC-001"]
    assert mixed_rows[0].companions == []
    assert mixed_rows[0].payments == []
    assert mixed_rows[0].top_charges == []
    assert [g.first_name for g in mixed_rows[1].companions] == sorted(
        [bob.first_name, carol.first_name]
    )
    assert [(p.payment_id, p.amount) for p in mixed_rows[1].payments] == [
        (p1.payment_id, Decimal("42.50")),
        (p2.payment_id, Decimal("10.00")),
    ]
    assert [c.charge_id for c in mixed_rows[1].top_charges] == [c3.charge_id, c2.charge_id]
    assert c1.charge_id not in [c.charge_id for c in mixed_rows[1].top_charges]

    # 2. Child table with text[] column (Room.amenities) keeps 1-RTT CTE via jsonb fallback
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormRoomsFull:
        code: str
        rooms: list[Room]

    dorm_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .where(
            Dormitory.dormitory_id.in_any([dorm_with_rooms.dormitory_id, dorm_empty.dormitory_id])
        )
        .include(
            pgd.include(
                Room,
                alias="rooms",
                where=Room.room_id.in_any([extra_rooms[0].room_id, extra_rooms[1].room_id]),
                order_by=Room.number.asc(),
            )
        )
        .order_by(Dormitory.code.asc())
        .into(_DormRoomsFull)
    )
    assert [(d.code, [(rm.number, rm.amenities) for rm in d.rooms]) for d in dorm_rows] == [
        ("DEC2", []),
        ("LIS", [("901", ["hay", "mud-tub"]), ("902", ["peanuts"])]),
    ]

    # 3. Outer pgd.with_(user_cte, query=select.include(...)) flattens CTEs cleanly on PG19
    user_cte = pgd.cte(
        "target_bk",
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .where(Booking.booking_id.in_any([b1.booking_id, b2.booking_id])),
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BkWithPay:
        reference_code: str
        payments: tuple[_PayDto, ...]

    with_rows = await dorm_db.all(
        pgd.with_(
            user_cte,
            query=(
                pgd.select(Booking)
                .join_cte(user_cte, Booking.booking_id, user_cte[Booking.booking_id])
                .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
                .order_by(Booking.booking_id.asc())
                .into(_BkWithPay)
            ),
        )
    )
    assert [(r.reference_code, len(r.payments)) for r in with_rows] == [
        ("DEC-001", 2),
        ("DEC-002", 0),
    ]

    # 4. Live SQL coverage hits both INCLUDE_CHILDREN outcomes (has_children + empty) + inner where=
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BkFilteredPay:
        booking_id: int
        payments: list[_PayDto]

    with sql_coverage() as cov:
        cov_rows = await dorm_db.all(
            pgd.select(Booking)
            .where(Booking.booking_id.in_any([b1.booking_id, b2.booking_id]))
            .include(
                pgd.include(
                    Payment,
                    alias="payments",
                    where=Payment.amount > Decimal("20.00"),
                    order_by=Payment.payment_id.asc(),
                )
            )
            .order_by(Booking.booking_id.asc())
            .into(_BkFilteredPay)
        )
    assert [(r.booking_id, [p.payment_id for p in r.payments]) for r in cov_rows] == [
        (b1.booking_id, [p1.payment_id]),
        (b2.booking_id, []),
    ]
    report = cov.report()
    assert not report.probe_error_queries
    inc_branches = [
        b for q in report.queries for b in q.branches if b.kind == SqlBranchKind.INCLUDE_CHILDREN
    ]
    assert {b.outcome for b in inc_branches} == {"has_children", "empty"}
    missed_inc = [
        b
        for q in report.queries
        for b in q.missed_branches
        if b.kind == SqlBranchKind.INCLUDE_CHILDREN
    ]
    assert missed_inc == []

    # 5. Columnar TypeTable collection (`through=Charge`) + Pydantic columnar DTO collection
    class _PayPyd(BaseModel):
        payment_id: int
        amount: Decimal

    class _BookingTypesAndPyd(BaseModel):
        reference_code: str
        charge_kinds: list[ChargeKindType]
        payments: list[_PayPyd]

    typed_rows = await dorm_db.all(
        pgd.select(Booking)
        .where(Booking.booking_id.in_any([b1.booking_id, b2.booking_id]))
        .include(
            pgd.include(
                ChargeKindType,
                through=Charge,
                alias="charge_kinds",
                order_by=ChargeKindType.code.asc(),
            )
        )
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .order_by(Booking.booking_id.asc())
        .into(_BookingTypesAndPyd)
    )
    assert [r.reference_code for r in typed_rows] == ["DEC-001", "DEC-002"]
    assert typed_rows[0].charge_kinds == [ChargeKindType(ChargeKind.PEANUT_BAR)]
    assert typed_rows[1].charge_kinds == []
    assert [p.payment_id for p in typed_rows[0].payments] == [p1.payment_id, p2.payment_id]
    assert typed_rows[1].payments == []
