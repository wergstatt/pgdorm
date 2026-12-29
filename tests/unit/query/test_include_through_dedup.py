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
