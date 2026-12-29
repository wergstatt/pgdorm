"""Unit tests for `Select.include(..., through=...)` bridge deduplication."""

import copy
from dataclasses import dataclass, replace

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Booking, BookingGuest, Guest, Room, RoomAssignment


@dataclass(frozen=True, slots=True)
class _BookingWithGuests:
    booking_id: int
    guests: list[Guest]


@dataclass(frozen=True, slots=True)
class _BookingWithRooms:
    booking_id: int
    rooms: list[Room]


def test_through_unique_bridge_emits_no_distinct_subquery() -> None:
    """Unique bridge table (BookingGuest has Unique(booking_id, guest_id)) keeps direct SQL."""
    q = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .include(
            pgd.include(Guest, through=BookingGuest, alias="guests", order_by=Guest.guest_id.asc())
        )
        .into(_BookingWithGuests)
    )
    compiled = pgd.compile(q)
    assert "SELECT DISTINCT" not in compiled.sql
    assert "SELECT DISTINCT" not in compiled.wrap_server_json(False).sql


def test_through_non_unique_bridge_deduplicates_before_join_and_limit() -> None:
    """Non-unique bridge table (RoomAssignment) deduplicates parent/child keys via DISTINCT."""
    q = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .include(
            pgd.include(Room, through=RoomAssignment, alias="rooms", order_by=Room.room_id.asc())
        )
        .into(_BookingWithRooms)
    )
    sql = pgd.compile(q).sql
    assert "SELECT DISTINCT booking_id, room_id" in sql
    assert "FROM desk.room_assignment" in sql
    assert "SELECT DISTINCT booking_id, room_id" in pgd.compile(q).wrap_server_json(False).sql

    q_lim = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .include(
            pgd.include(
                Room, through=RoomAssignment, alias="rooms", order_by=Room.room_id.asc(), limit=2
            )
        )
        .into(_BookingWithRooms)
    )
    sql_lim = pgd.compile(q_lim).sql
    assert "SELECT DISTINCT booking_id, room_id" in sql_lim
    assert "LIMIT $" in sql_lim
    assert "SELECT DISTINCT booking_id, room_id" in pgd.compile(q_lim).wrap_server_json(False).sql


def test_through_pair_uniqueness_checks_pk_col_unique_and_unconditional_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PK, column unique=True, and unconditional unique Index branches all skip DISTINCT."""
    from pgdorm.model import ResolvedIndex

    q = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .include(
            pgd.include(Room, through=RoomAssignment, alias="rooms", order_by=Room.room_id.asc())
        )
        .into(_BookingWithRooms)
    )

    # 1. Unconditional unique index covering (booking_id, room_id) -> skips DISTINCT
    orig_meta = RoomAssignment.__pg_meta__
    uq_idx = ResolvedIndex(name="ix_ra_uq", columns=("booking_id", "room_id"), unique=True)
    monkeypatch.setattr(
        RoomAssignment,
        "__pg_meta__",
        replace(orig_meta, resolved_indexes=(*orig_meta.resolved_indexes, uq_idx)),
    )
    assert "SELECT DISTINCT" not in pgd.compile(q).sql

    # 2. Partial unique index does NOT guarantee uniqueness -> keeps DISTINCT
    partial_idx = ResolvedIndex(
        name="ix_ra_part",
        columns=("booking_id", "room_id"),
        unique=True,
        where_sql="booking_id > 0",
    )
    monkeypatch.setattr(
        RoomAssignment,
        "__pg_meta__",
        replace(orig_meta, resolved_indexes=(*orig_meta.resolved_indexes, partial_idx)),
    )
    assert "SELECT DISTINCT" in pgd.compile(q).sql

    # 3. Single-column unique=True on one of the bridge keys -> skips DISTINCT
    uq_col = copy.copy(orig_meta.columns["room_id"])
    uq_col.unique = True
    cols_with_uq = {**orig_meta.columns, "room_id": uq_col}
    monkeypatch.setattr(RoomAssignment, "__pg_meta__", replace(orig_meta, columns=cols_with_uq))
    assert "SELECT DISTINCT" not in pgd.compile(q).sql

    # 4. Composite PK covering (booking_id, room_id) -> skips DISTINCT
    monkeypatch.setattr(
        RoomAssignment, "__pg_meta__", replace(orig_meta, pk_order=("booking_id", "room_id"))
    )
    assert "SELECT DISTINCT" not in pgd.compile(q).sql


@dataclass(frozen=True, slots=True)
class _DistinctRefRooms:
    reference_code: str
    rooms: list[Room]


@dataclass(frozen=True, slots=True)
class _DistinctDormCodeRooms:
    code: str
    rooms: list[Room]


def test_distinct_lateral_fallback_supports_through_on_limit_and_seek_before() -> None:
    """Object-hydration DISTINCT lateral fallback handles through=, on=, limit=, and seek_before."""
    from tests.test_support.dorm import Dormitory

    # 1. through= + limit= when parent PK is omitted from SELECT DISTINCT
    q_through_lim = (
        pgd.select(Booking)
        .distinct()
        .columns(Booking.reference_code)
        .include(
            pgd.include(
                Room, through=RoomAssignment, alias="rooms", order_by=Room.number.asc(), limit=2
            )
        )
        .order_by(Booking.reference_code.asc())
        .into(_DistinctRefRooms)
    )
    sql_tl = pgd.compile(q_through_lim).sql
    assert "CROSS JOIN LATERAL (" in sql_tl
    assert "FROM desk.room_assignment" in sql_tl
    assert "WITH _lim AS (" in sql_tl
    assert "LIMIT $1" in sql_tl

    # 2. Custom on= when parent PK is omitted from SELECT DISTINCT
    q_on = (
        pgd.select(Dormitory)
        .distinct()
        .columns(Dormitory.code)
        .include(
            pgd.include(
                Room,
                alias="rooms",
                on=(Room.dormitory_id == Dormitory.dormitory_id) & (Room.floor >= 1),
                order_by=Room.number.asc(),
            )
        )
        .order_by(Dormitory.code.asc())
        .into(_DistinctDormCodeRooms)
    )
    sql_on = pgd.compile(q_on).sql
    assert "CROSS JOIN LATERAL (" in sql_on
    assert "room.dormitory_id = dormitory.dormitory_id AND room.floor >= $1" in sql_on

    # 3. seek_before(...).limit(...) keeps parent alias in scope inside _pgd_seek
    q_seek = (
        pgd.select(Dormitory)
        .distinct()
        .columns(Dormitory.code)
        .order_by(Dormitory.code.asc())
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc(), limit=1))
        .into(_DistinctDormCodeRooms)
        .seek_before("D05")
        .limit(2)
    )
    sql_seek = pgd.compile(q_seek).sql
    assert ") AS _pgd_seek\nORDER BY _pgd_seek._c0 ASC" in sql_seek
    assert "ORDER BY dormitory.code DESC\n  LIMIT $" in sql_seek
    assert "room.dormitory_id = dormitory.dormitory_id" in sql_seek


def test_include_children_coverage_probes_qualify_cols_and_apply_sti_and_default_filter() -> None:
    from pgdorm.testing import inspect_coverage
    from tests.test_support.dorm import CardPayment, Dormitory, RoomFixture
    from tests.test_support.model_fixtures import SoftDeleteNote

    @dataclass(frozen=True, slots=True)
    class _RoomWithFixtures:
        room_id: int
        fixtures: list[RoomFixture]

    @dataclass(frozen=True, slots=True)
    class _BookingNestedCov:
        booking_id: int
        rooms: list[_RoomWithFixtures]
        cards: list[CardPayment]

    @dataclass(frozen=True, slots=True)
    class _DormNotesCov:
        dormitory_id: int
        notes: list[SoftDeleteNote]

    q_nested = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .include(
            pgd.include(
                Room,
                through=RoomAssignment,
                alias="rooms",
                where=Room.room_id > 0,
            ).include(pgd.include(RoomFixture, alias="fixtures")),
            pgd.include(CardPayment, alias="cards"),
        )
        .into(_BookingNestedCov)
    )
    probe_nested = inspect_coverage(q_nested).probe_sql
    assert probe_nested is not None
    # Shared `room_id` in `through=` + `where=` is table-qualified in 1-level & 2-level probes.
    assert "room.room_id > $1" in probe_nested
    assert "room.room_id > $2" in probe_nested
    # STI discriminator is enforced on CardPayment shadow EXISTS probe.
    assert "payment.payment_method_type_id = $3" in probe_nested

    q_notes = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id)
        .include(
            pgd.include(
                SoftDeleteNote,
                alias="notes",
                on=SoftDeleteNote.soft_delete_note_id == Dormitory.dormitory_id,
            )
        )
        .into(_DormNotesCov)
    )
    probe_filtered = inspect_coverage(q_notes).probe_sql
    assert probe_filtered is not None
    assert "soft_delete_note.deleted_at IS NULL" in probe_filtered

    probe_unfiltered = inspect_coverage(q_notes.unfiltered(reason="audit shadow probe")).probe_sql
    assert probe_unfiltered is not None
    assert "deleted_at IS NULL" not in probe_unfiltered
