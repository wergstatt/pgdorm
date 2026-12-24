from dataclasses import dataclass
from enum import IntEnum

import pgdorm as pgd
from pgdorm.query._internal import hydration_target
from tests.test_support.dorm import (
    Booking,
    BookingStatusType,
    Guest,
    Room,
    RoomAssignment,
)


def test_type_table_enum_and_decorator_hydration_targets() -> None:
    class _LocalFlag(IntEnum):
        LOW = 1
        HIGH = 2

    @dataclass(frozen=True, slots=True)
    class _PlainGuestDto:
        guest_id: int
        first_name: str

    @dataclass(frozen=True, slots=True)
    class _StatusDto:
        booking_id: int
        booking_status_type_id: BookingStatusType | None

    @dataclass(frozen=True, slots=True)
    class _RawIntStatusDto:
        booking_id: int
        booking_status_type_id: int

    @dataclass(frozen=True, slots=True)
    class _FlagDto:
        booking_id: int
        flag: _LocalFlag

    # Flat DTO with non-optional scalar fields enforces runtime non-null hydration checks
    t_plain = hydration_target(pgd.select(Guest).into(_PlainGuestDto))
    assert getattr(t_plain, "__pg_into_plan__", None) == (
        _PlainGuestDto,
        {
            "guest_id": (None, None, True, False, None, "_PlainGuestDto.guest_id"),
            "first_name": (None, None, True, False, None, "_PlainGuestDto.first_name"),
        },
    )

    # Flat .into(Dto) attaches BookingStatusType post-process from both Col.enum_type and DTO hint
    t_opt = hydration_target(pgd.select(Booking).into(_StatusDto))
    assert getattr(t_opt, "__pg_into_plan__", None) == (
        _StatusDto,
        {
            "booking_id": (None, None, True, False, None, "_StatusDto.booking_id"),
            "booking_status_type_id": (
                BookingStatusType,
                None,
                False,
                False,
                None,
                "_StatusDto.booking_status_type_id",
            ),
        },
    )
    t_raw = hydration_target(pgd.select(Booking).into(_RawIntStatusDto))
    assert getattr(t_raw, "__pg_into_plan__", None) == (
        _RawIntStatusDto,
        {
            "booking_id": (None, None, True, False, None, "_RawIntStatusDto.booking_id"),
            "booking_status_type_id": (
                BookingStatusType,
                None,
                True,
                False,
                None,
                "_RawIntStatusDto.booking_status_type_id",
            ),
        },
    )

    # CTE / expression column hydrated from DTO IntEnum annotation (both projected & unprojected)
    b_cte = pgd.cte(
        "b_cte", pgd.select(Booking).columns(Booking.booking_id, pgd.lit(1).alias("flag"))
    )
    flag_posts = {
        "booking_id": (None, None, True, False, None, "_FlagDto.booking_id"),
        "flag": (_LocalFlag, None, True, False, None, "_FlagDto.flag"),
    }
    t_flag = hydration_target(
        pgd.select(b_cte)
        .columns(b_cte[Booking.booking_id], b_cte[pgd.lit(1).alias("flag")])
        .into(_FlagDto)
    )
    assert getattr(t_flag, "__pg_into_plan__", None) == (_FlagDto, flag_posts)
    t_flag_unproj = hydration_target(pgd.select(b_cte).into(_FlagDto))
    assert getattr(t_flag_unproj, "__pg_into_plan__", None) == (_FlagDto, flag_posts)

    # Tuple hydration for .columns(...), aliased columns, select_except, and DML RETURNING
    status_tuple_post = (
        BookingStatusType,
        None,
        False,
        False,
        None,
        "booking.booking_status_type_id",
    )
    t_cols = hydration_target(
        pgd.select(Booking).columns(Booking.booking_id, Booking.booking_status_type_id)
    )
    assert getattr(t_cols, "__pg_tuple_post__", None) == (None, status_tuple_post)

    b_alias = Booking.alias("bk")
    t_aliased = hydration_target(
        pgd.select(b_alias).columns(
            b_alias.booking_id,
            b_alias.booking_status_type_id.alias("st"),
            pgd.lit(1).alias("one"),
        )
    )
    assert getattr(t_aliased, "__pg_tuple_post__", None) == (
        None,
        status_tuple_post,
        None,
    )

    t_except = hydration_target(pgd.select(Booking).select_except(Booking.reference_code))
    assert status_tuple_post in getattr(t_except, "__pg_tuple_post__", ())

    assert hydration_target(pgd.select_expr(pgd.lit(1).alias("x"))) is None

    upd_ret = (
        pgd.update(Booking)
        .set(reference_code="R2")
        .where(Booking.booking_id == 1)
        .returning(
            Booking.booking_id,
            pgd.old(Booking.booking_status_type_id),
            pgd.new(Booking.booking_status_type_id),
            Booking.booking_status_type_id.alias("st"),
        )
    )
    assert getattr(hydration_target(upd_ret), "__pg_tuple_post__", None) == (
        None,
        status_tuple_post,
        status_tuple_post,
        status_tuple_post,
    )

    # Returning(Table).into(Dto) and WriteWithQuery wrapping Returning
    status_posts = {
        "booking_id": (None, None, True, False, None, "_StatusDto.booking_id"),
        "booking_status_type_id": (
            BookingStatusType,
            None,
            False,
            False,
            None,
            "_StatusDto.booking_status_type_id",
        ),
    }
    ret_into = (
        pgd.update(Booking)
        .set(reference_code="R2")
        .where(Booking.booking_id == 1)
        .returning(Booking)
        .into(_StatusDto)
    )
    assert getattr(hydration_target(ret_into), "__pg_into_plan__", None) == (
        _StatusDto,
        status_posts,
    )
    w_cte = pgd.cte(
        "upd_b",
        pgd.update(Booking)
        .set(reference_code="R2")
        .where(Booking.booking_id == 1)
        .returning(Booking.booking_id),
    )
    wwq_ret = pgd.with_(
        w_cte,
        query=pgd.delete(Booking)
        .where(Booking.booking_id == 1)
        .returning(Booking.booking_status_type_id),
    )
    assert getattr(hydration_target(wwq_ret), "__pg_tuple_post__", None) == (status_tuple_post,)
    wwq_into = wwq_ret.into(_StatusDto)
    assert getattr(hydration_target(wwq_into), "__pg_into_plan__", None) == (
        _StatusDto,
        status_posts,
    )

    # SetOp preserves matching tuple and flat-into hydration targets and drops mismatches
    q_s1 = pgd.select(Booking).columns(Booking.booking_status_type_id)
    q_s2 = pgd.select(Booking).columns(Booking.booking_status_type_id)
    q_s3 = pgd.select(Booking).columns(Booking.booking_id)
    assert getattr(hydration_target(pgd.union(q_s1, q_s2)), "__pg_tuple_post__", None) == (
        status_tuple_post,
    )
    assert hydration_target(pgd.union(q_s1, q_s3)) is None
    assert hydration_target(pgd.union(q_s3, q_s1)) is None

    # Nested join with root-level scalar TypeTable column from joined table
    @dataclass(frozen=True, slots=True)
    class _RoomWithBookingStatus:
        room_id: int
        booking_status_type_id: BookingStatusType | None

    q_join_tt = (
        pgd.select(Room)
        .left_join(RoomAssignment)
        .left_join(Booking, via=RoomAssignment.booking_id)
        .into(_RoomWithBookingStatus)
    )
    j_plan = getattr(hydration_target(q_join_tt), "__pg_nested_plan__", None)
    assert j_plan is not None
    assert j_plan[5][1] == (
        "booking_status_type_id",
        (
            1,
            BookingStatusType,
            None,
            False,
            False,
            None,
            "_RoomWithBookingStatus.booking_status_type_id",
        ),
    )

    # Nested child model where TypeTable field belongs to non-root joined source
    @dataclass(frozen=True, slots=True)
    class _BookingStatusNested:
        booking_id: int
        booking_status_type_id: BookingStatusType

    @dataclass(frozen=True, slots=True)
    class _GuestWithBookingStatus:
        guest_id: int
        booking: _BookingStatusNested

    q_child_tt = pgd.select(Guest).join(Booking).into(_GuestWithBookingStatus)
    c_plan = getattr(hydration_target(q_child_tt), "__pg_nested_plan__", None)
    assert c_plan is not None
    assert c_plan[5][1][1][5][1] == (
        "booking_status_type_id",
        (
            2,
            BookingStatusType,
            None,
            True,
            False,
            None,
            "_BookingStatusNested.booking_status_type_id",
        ),
    )

    # Non-root child model containing an actual joined TypeTable field (alias & table name)
    @dataclass(frozen=True, slots=True)
    class _BookingWithStatusObj:
        booking_id: int
        status: BookingStatusType

    @dataclass(frozen=True, slots=True)
    class _GuestWithStatusObj:
        guest_id: int
        booking: _BookingWithStatusObj

    q_nested_tt_obj = (
        pgd.select(Guest)
        .join(Booking)
        .join(BookingStatusType, via=Booking.booking_status_type_id)
        .into(_GuestWithStatusObj)
    )
    assert getattr(hydration_target(q_nested_tt_obj), "__pg_nested_plan__", None) is not None

    @dataclass(frozen=True, slots=True)
    class _BookingNamedStatus:
        booking_id: int
        booking_status_type: BookingStatusType

    q_named_tt = (
        pgd.select(Booking)
        .join(BookingStatusType, via=Booking.booking_status_type_id)
        .into(_BookingNamedStatus)
    )
    assert getattr(hydration_target(q_named_tt), "__pg_nested_plan__", None) is not None
