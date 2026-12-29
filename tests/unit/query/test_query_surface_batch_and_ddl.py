from datetime import UTC, datetime

import pytest

import pgdorm as pgd
from pgdorm.query import truncate
from pgdorm.query._internal import (
    compile_attach_partition,
    compile_create_partition,
    compile_statement,
    hydration_target,
    target_table_of,
)
from tests.test_support.dorm import (
    ChargeKindType,
    DoorEvent,
    Guest,
    Room,
)
from tests.unit.query.test_query_surface import StageDel


def test_compile_lock_table_batch_rules_and_ordering() -> None:
    from datetime import timedelta

    from pgdorm.query._internal import compile_lock_table_batch
    from tests.test_support.dorm import Booking, CardPayment, SecurityDeskLog

    qs = compile_lock_table_batch(
        (Room, Booking, CardPayment),
        mode=pgd.enums.TableLockMode.SHARE_ROW_EXCLUSIVE,
        timeout=2.0,
    )
    assert len(qs) == 2
    assert "set_config($1, $2, $3)" in qs[0].sql
    assert qs[1].sql == (
        "LOCK TABLE desk.booking, desk.payment, ops.room IN SHARE ROW EXCLUSIVE MODE"
    )

    qs_td = compile_lock_table_batch(
        (Booking, Room),
        mode=pgd.enums.TableLockMode.EXCLUSIVE,
        timeout=timedelta(milliseconds=250),
    )
    assert len(qs_td) == 2
    assert qs_td[1].sql == "LOCK TABLE desk.booking, ops.room IN EXCLUSIVE MODE"

    qs_nw = compile_lock_table_batch(
        (Room,),
        mode=pgd.enums.TableLockMode.ACCESS_EXCLUSIVE,
        nowait=True,
        reason="cut over staging swap",
    )
    assert len(qs_nw) == 1
    assert qs_nw[0].sql == "LOCK TABLE ops.room IN ACCESS EXCLUSIVE MODE NOWAIT"

    with pytest.raises(ValueError, match="at least one"):
        compile_lock_table_batch((), mode=pgd.enums.TableLockMode.SHARE, nowait=True)
    with pytest.raises(TypeError, match=r"concrete pg\.Table"):
        compile_lock_table_batch(
            (SecurityDeskLog,), mode=pgd.enums.TableLockMode.SHARE, nowait=True
        )
    with pytest.raises(ValueError, match="cannot combine timeout= with nowait=True"):
        compile_lock_table_batch(
            (Room,), mode=pgd.enums.TableLockMode.SHARE, timeout=1.0, nowait=True
        )
    with pytest.raises(ValueError, match=r"requires either timeout=.* or nowait=True"):
        compile_lock_table_batch((Room,), mode=pgd.enums.TableLockMode.SHARE)
    with pytest.raises(ValueError, match="ACCESS_EXCLUSIVE requires a non-empty reason"):
        compile_lock_table_batch(
            (Room,), mode=pgd.enums.TableLockMode.ACCESS_EXCLUSIVE, nowait=True
        )
    for bad_dur in (0, -1.0, float("nan"), float("inf"), timedelta(0), timedelta(seconds=-1)):
        with pytest.raises(ValueError, match="positive finite duration"):
            compile_lock_table_batch((Room,), mode=pgd.enums.TableLockMode.SHARE, timeout=bad_dur)
    for bad_type in ("2s", "   ", True, False):
        with pytest.raises(TypeError, match="float seconds or timedelta"):
            compile_lock_table_batch(
                (Room,),
                mode=pgd.enums.TableLockMode.SHARE,
                timeout=bad_type,  # ty: ignore[invalid-argument-type]
            )


def test_truncate_partition_batch_limit_unnest_types_and_guards() -> None:
    trunc = truncate(StageDel).tag("staging.reset")
    compiled = compile_statement(trunc)
    assert compiled.sql == "TRUNCATE TABLE pg_temp.stage_del\n/* op:staging.reset */"
    assert compiled.op_tag == "staging.reset"
    assert hydration_target(trunc) is None
    assert target_table_of(trunc) is StageDel

    with pytest.raises(pgd.errors.QueryBuildError, match=r"temp=OnCommit\.\*"):
        truncate(Guest)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table"):
        truncate(pgd.Table)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table"):
        truncate(ChargeKindType)  # ty: ignore[invalid-argument-type]

    bounds_a = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    )
    assert (
        "door_event_2026_01"
        in compile_create_partition(DoorEvent, name="door_event_2026_01", bounds=bounds_a).sql
    )
    assert (
        "ATTACH PARTITION"
        in compile_attach_partition(DoorEvent, "door_event_2026_01", bounds=bounds_a).sql
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="PartitionBounds"):
        compile_create_partition(
            DoorEvent,
            name="bad",
            bounds="DEFAULT",  # ty: ignore[invalid-argument-type]
        )

    assert pgd.compile(pgd.select(Guest).limit(0)).sql.endswith("LIMIT $1")
    for bad_limit in (-1, True, 1.5):
        with pytest.raises(pgd.errors.QueryBuildError, match="non-negative integer"):
            pgd.select(Guest).limit(bad_limit)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="allow_unordered"):
        pgd.select(Guest).limit(1, allow_unordered="yes")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        pgd.select(Guest).limit(1, allow_unordered=True)
    with pytest.raises(pgd.errors.QueryBuildError, match="requires allow_unordered=True"):
        pgd.select(Guest).limit(1, reason="nope")

    # Unordered LIMIT lint exemptions: fluent .limit().order_by(), scalar, EXISTS, row lock,
    # LIMIT 1 with PK/unique/composite-unique equality, and single-row aggregate without GROUP BY.
    from tests.test_support.dorm import Booking, Room

    assert "ORDER BY" in pgd.compile(pgd.select(Guest).limit(5).order_by(Guest.guest_id.asc())).sql
    assert "LIMIT $2" in pgd.compile(pgd.select_expr(pgd.lit(1)).limit(1)).sql
    assert "EXISTS" in pgd.compile(pgd.select_expr(pgd.exists(pgd.select(Guest).limit(1)))).sql
    assert "FOR UPDATE" in pgd.compile(pgd.select(Guest).for_update(skip_locked=True).limit(1)).sql
    assert "LIMIT $2" in pgd.compile(pgd.select(Guest).where(Guest.guest_id == 1).limit(1)).sql
    assert (
        "LIMIT $2"
        in pgd.compile(pgd.select(Guest).where(pgd.lit(1) == Guest.guest_id).limit(1)).sql
    )
    assert (
        "LIMIT $2"
        in pgd.compile(
            pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)).limit(1)
        ).sql
    )
    assert "LIMIT $2" in pgd.compile(pgd.select(Guest).where(Guest.email == "a@b.org").limit(1)).sql
    assert (
        "LIMIT $3"
        in pgd.compile(
            pgd.select(Room).where((Room.dormitory_id == 1) & (Room.number == "101")).limit(1)
        ).sql
    )
    assert (
        "LIMIT $1" in pgd.compile(pgd.select(Guest).columns(pgd.fn.count().alias("n")).limit(1)).sql
    )
    assert (
        "LIMIT $1"
        in pgd.compile(
            pgd.select(Guest)
            .columns(pgd.fn.count(), pgd.fn.avg(Guest.peanut_points))
            .limit(1000)
        ).sql
    )
    assert (
        "LIMIT $2" in pgd.compile(pgd.select(Guest).where(Guest.guest_id == 1).limit(50)).sql
    )
    assert (
        "LIMIT $2" in pgd.compile(pgd.select(Guest).where(Guest.email == "a@b.org").limit(10)).sql
    )
    assert (
        "LIMIT $1"
        in pgd.compile(
            pgd.select(Guest).limit(5, allow_unordered=True, reason="arbitrary sample")
        ).sql
    )

    # Unordered LIMIT rejections: non-unique predicate, joins, CTE, GROUP BY, non-agg, SetOp.
    g_cte = pgd.cte("g_lim", pgd.select(Guest).columns(Guest.guest_id))
    for bad_q in (
        pgd.select(Guest).limit(5),
        pgd.select(Guest).where(Guest.peanut_points == 0).limit(1),
        pgd.select(Guest).where(Guest.guest_id > 1).limit(1),
        pgd.select(Guest).where(Guest.email == Guest.first_name).limit(1),
        pgd.select(Guest).columns(Guest.guest_id).limit(1),
        pgd.select(Booking).join(Guest).where(Booking.booking_id == 1).limit(1),
        pgd.with_(g_cte, query=pgd.select(g_cte).columns(g_cte[Guest.guest_id]).limit(1)),
        pgd.select(Guest).columns(Guest.country, pgd.fn.count()).group_by(Guest.country).limit(1),
        pgd.select(Guest).columns(Guest.country, pgd.fn.count()).group_by(Guest.country).limit(100),
        pgd.union_all(
            pgd.select(Guest).columns(Guest.guest_id),
            pgd.select(Room).columns(Room.room_id),
        ).limit(1),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match="LIMIT without ORDER BY"):
            pgd.compile(bad_q)

    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        pgd.delete(Guest).allow_full_table(reason="   ")

    u = pgd.unnest(email=["a@herd.org"], score=[10]).as_("u")
    assert u.col("email", str)._pg_type == "text"
    assert u.score._pg_type == "bigint"
    assert u.col("ord", int)._pg_type == "int8"
    u_cte = pgd.cte("u_cte", pgd.select(u))
    assert u_cte[u.score]._pg_type == "bigint"
    with pytest.raises(pgd.errors.QueryBuildError, match="incompatible"):
        _ = u_cte[pgd.lit("wrong").alias("score")]

    ret5 = pgd.compile(
        pgd.update(Guest)
        .set(first_name="A")
        .where(Guest.guest_id == 1)
        .returning(
            Guest.guest_id,
            Guest.email,
            Guest.first_name,
            Guest.last_name,
            Guest.peanut_points,
        )
    )
    assert "RETURNING" in ret5.sql

    # compile_stage_batch respects both explicit exclude= and StageOptions(exclude=...)
    from pgdorm.query._internal import compile_stage_batch
    from tests.test_support.dorm import StageGuestFeed

    feed_rows = [
        {
            "email": "a@herd.org",
            "first_name": "Ada",
            "last_name": "Herd",
            "species_type_id": 1,
            "pillow": "feather",
        }
    ]
    b_explicit = compile_stage_batch(StageGuestFeed, feed_rows, by_name=True, exclude=("pillow",))
    assert "pillow" not in b_explicit[1].sql
    b_opts = compile_stage_batch(
        StageGuestFeed,
        feed_rows,
        options=pgd.StageOptions(by_name=True, exclude=("pillow",)),
    )
    assert "pillow" not in b_opts[1].sql
