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

    from pgdorm.query._internal import FlatIntoTarget, NestedIntoTarget, TuplePostTarget

    # Flat DTO with non-optional scalar fields enforces runtime non-null hydration checks
    t_plain = hydration_target(pgd.select(Guest).into(_PlainGuestDto))
    assert isinstance(t_plain, FlatIntoTarget)
    assert t_plain.model_cls is _PlainGuestDto
    assert dict(t_plain.posts) == {
        "guest_id": (None, None, True, False, None, "_PlainGuestDto.guest_id"),
        "first_name": (None, None, True, False, None, "_PlainGuestDto.first_name"),
    }

    # Flat .into(Dto) attaches BookingStatusType post-process from both Col.enum_type and DTO hint
    t_opt = hydration_target(pgd.select(Booking).into(_StatusDto))
    assert isinstance(t_opt, FlatIntoTarget)
    assert t_opt.model_cls is _StatusDto
    assert dict(t_opt.posts) == {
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
    t_raw = hydration_target(pgd.select(Booking).into(_RawIntStatusDto))
    assert isinstance(t_raw, FlatIntoTarget)
    assert t_raw.model_cls is _RawIntStatusDto
    assert dict(t_raw.posts) == {
        "booking_id": (None, None, True, False, None, "_RawIntStatusDto.booking_id"),
        "booking_status_type_id": (
            BookingStatusType,
            None,
            True,
            False,
            None,
            "_RawIntStatusDto.booking_status_type_id",
        ),
    }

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
    assert isinstance(t_flag, FlatIntoTarget)
    assert (t_flag.model_cls, dict(t_flag.posts)) == (
        _FlagDto,
        flag_posts,
    )
    t_flag_unproj = hydration_target(pgd.select(b_cte).into(_FlagDto))
    assert isinstance(t_flag_unproj, FlatIntoTarget)
    assert (
        t_flag_unproj.model_cls,
        dict(t_flag_unproj.posts),
    ) == (_FlagDto, flag_posts)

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
    assert isinstance(t_cols, TuplePostTarget)
    assert t_cols.posts == (None, status_tuple_post)

    b_alias = Booking.alias("bk")
    t_aliased = hydration_target(
        pgd.select(b_alias).columns(
            b_alias.booking_id,
            b_alias.booking_status_type_id.alias("st"),
            pgd.lit(1).alias("one"),
        )
    )
    assert isinstance(t_aliased, TuplePostTarget)
    assert t_aliased.posts == (
        None,
        status_tuple_post,
        None,
    )

    t_except = hydration_target(pgd.select(Booking).select_except(Booking.reference_code))
    assert isinstance(t_except, TuplePostTarget)
    assert status_tuple_post in t_except.posts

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
    upd_t = hydration_target(upd_ret)
    assert isinstance(upd_t, TuplePostTarget)
    assert upd_t.posts == (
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
    ret_t = hydration_target(ret_into)
    assert isinstance(ret_t, FlatIntoTarget)
    assert (ret_t.model_cls, dict(ret_t.posts)) == (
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
    wwq_t = hydration_target(wwq_ret)
    assert isinstance(wwq_t, TuplePostTarget)
    assert wwq_t.posts == (status_tuple_post,)
    wwq_into = wwq_ret.into(_StatusDto)
    wwq_into_t = hydration_target(wwq_into)
    assert isinstance(wwq_into_t, FlatIntoTarget)
    assert (
        wwq_into_t.model_cls,
        dict(wwq_into_t.posts),
    ) == (_StatusDto, status_posts)

    # SetOp preserves matching tuple and flat-into hydration targets and drops mismatches
    q_s1 = pgd.select(Booking).columns(Booking.booking_status_type_id)
    q_s2 = pgd.select(Booking).columns(Booking.booking_status_type_id)
    q_s3 = pgd.select(Booking).columns(Booking.booking_id)
    u_t = hydration_target(pgd.union(q_s1, q_s2))
    assert isinstance(u_t, TuplePostTarget)
    assert u_t.posts == (status_tuple_post,)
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
    j_target = hydration_target(q_join_tt)
    assert isinstance(j_target, NestedIntoTarget)
    j_scalars = {s.field_name: s for s in j_target.plan.scalars}
    assert j_scalars["booking_status_type_id"].col_index == 1
    assert j_scalars["booking_status_type_id"].post == (
        BookingStatusType,
        None,
        False,
        False,
        None,
        "_RoomWithBookingStatus.booking_status_type_id",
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
    c_target = hydration_target(q_child_tt)
    assert isinstance(c_target, NestedIntoTarget)
    c_child = dict(c_target.plan.children)["booking"]
    c_scalars = {s.field_name: s for s in c_child.scalars}
    assert c_scalars["booking_status_type_id"].col_index == 2
    assert c_scalars["booking_status_type_id"].post == (
        BookingStatusType,
        None,
        True,
        False,
        None,
        "_BookingStatusNested.booking_status_type_id",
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
    assert isinstance(hydration_target(q_nested_tt_obj), NestedIntoTarget)

    @dataclass(frozen=True, slots=True)
    class _BookingNamedStatus:
        booking_id: int
        booking_status_type: BookingStatusType

    q_named_tt = (
        pgd.select(Booking)
        .join(BookingStatusType, via=Booking.booking_status_type_id)
        .into(_BookingNamedStatus)
    )
    assert isinstance(hydration_target(q_named_tt), NestedIntoTarget)
