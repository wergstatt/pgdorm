from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    DoorEvent,
    Dormitory,
    Region,
    Room,
    SecurityShift,
    TaskKindType,
)


class AsofTariff(pgd.Table, schema="public"):
    asof_tariff_id: pgd.Col[int] = pgd.pk()
    task_kind_type_id: pgd.Col[TaskKindType] = pgd.discriminator(TaskKindType)
    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    effective_at: pgd.Col[datetime] = pgd.col(unique=True)
    rate: pgd.Col[Decimal]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.dormitory_id, cls.effective_at),)


class AsofPromoTariff(AsofTariff, variant=TaskKindType.CLEANING):
    note: pgd.Col[str | None] = pgd.col(default=None)


@pytest.mark.unit
def test_asof_join_compiles_backward_forward_tolerance_and_where() -> None:
    q = pgd.compile(
        pgd.select(Booking)
        .asof_join(
            AsofTariff,
            by=(Booking.dormitory_id, AsofTariff.dormitory_id),
            on_at=(Booking.created_at, AsofTariff.effective_at),
            tolerance=timedelta(days=30),
            where=AsofTariff.rate > Decimal(0),
        )
        .columns(Booking.booking_id, AsofTariff.rate)
    )
    assert "LEFT JOIN LATERAL (" in q.sql
    assert "asof_tariff.dormitory_id = booking.dormitory_id" in q.sql
    assert "asof_tariff.effective_at <= booking.created_at" in q.sql
    assert "asof_tariff.effective_at >= booking.created_at - $1" in q.sql
    assert "ORDER BY asof_tariff.effective_at DESC" in q.sql
    assert "LIMIT $3" in q.sql
    assert ") AS asof_tariff ON TRUE" in q.sql

    # Forward strict + INNER + global unpartitioned (unique index on effective_at)
    q_fwd = pgd.compile(
        pgd.select(Booking)
        .asof_join(
            AsofTariff,
            on_at=(Booking.created_at, AsofTariff.effective_at),
            direction=pgd.enums.AsofDirection.FORWARD_STRICT,
            tolerance=timedelta(hours=2),
            kind=pgd.enums.LateralJoinKind.INNER,
        )
        .columns(Booking.booking_id, AsofTariff.rate)
    )
    assert "\nJOIN LATERAL (" in q_fwd.sql
    assert "asof_tariff.effective_at > booking.created_at" in q_fwd.sql
    assert "asof_tariff.effective_at <= booking.created_at + $1" in q_fwd.sql
    assert "ORDER BY asof_tariff.effective_at ASC" in q_fwd.sql


@pytest.mark.unit
def test_asof_join_auto_fk_cte_and_validation_guards() -> None:
    # Auto-FK discovery (BookingGuest -> Booking) covered by Unique(booking_id, guest_id)
    q_fk = pgd.compile(
        pgd.select(Booking)
        .asof_join(BookingGuest, on_at=(Booking.primary_guest_id, BookingGuest.guest_id))
        .columns(Booking.booking_id, BookingGuest.guest_id)
    )
    assert "booking_guest.booking_id = booking.booking_id" in q_fk.sql

    # Missing composite B-tree index triggers JoinLintError
    with pytest.raises(pgd.JoinLintError, match="composite B-tree index"):
        pgd.compile(
            pgd.select(Booking).asof_join(
                DoorEvent,
                by=[(Booking.dormitory_id, DoorEvent.dormitory_id)],
                on_at=(Booking.created_at, DoorEvent.scanned_at),
            )
        )

    # Explicit opt-out via allow_seq_scan succeeds
    q_opt = pgd.compile(
        pgd.select(Booking)
        .asof_join(
            DoorEvent,
            by=[(Booking.dormitory_id, DoorEvent.dormitory_id)],
            on_at=(Booking.created_at, DoorEvent.scanned_at),
        )
        .allow_seq_scan(reason="tiny test table")
    )
    assert "FROM security.door_event AS door_event" in q_opt.sql

    # Validation guards
    cte = pgd.cte("b_cte", pgd.select(Booking).columns(Booking.created_at))
    with pytest.raises(TypeError, match="only joins schema Tables"):
        pgd.select(Booking).asof_join(
            cte,  # ty: ignore[invalid-argument-type]
            on_at=(Booking.created_at, AsofTariff.effective_at),
        )
    with pytest.raises(TypeError, match="table-less Select"):
        pgd.select_expr(pgd.lit(1)).asof_join(
            AsofTariff, on_at=(Booking.created_at, AsofTariff.effective_at)
        )
    with pytest.raises(pgd.QueryBuildError, match="LEFT or INNER"):
        pgd.select(Booking).asof_join(
            AsofTariff,
            on_at=(Booking.created_at, AsofTariff.effective_at),
            kind=pgd.enums.LateralJoinKind.CROSS,
        )
    with pytest.raises(pgd.QueryBuildError, match="Cannot combine by= with via="):
        pgd.select(Booking).asof_join(
            BookingGuest,
            by=(Booking.booking_id, BookingGuest.booking_id),
            via=BookingGuest.booking_id,
            on_at=(Booking.primary_guest_id, BookingGuest.guest_id),
        )
    with pytest.raises(pgd.QueryBuildError, match=r"requires Table\.alias"):
        pgd.select(Booking).asof_join(Booking, on_at=(Booking.created_at, Booking.created_at))
    with pytest.raises(pgd.QueryBuildError, match="on_at right column"):
        pgd.select(Booking).asof_join(Region, on_at=(Booking.created_at, AsofTariff.effective_at))
    with pytest.raises(pgd.QueryBuildError, match="must not be empty"):
        pgd.select(Booking).asof_join(
            AsofTariff, by=[], on_at=(Booking.created_at, AsofTariff.effective_at)
        )
    with pytest.raises(pgd.QueryBuildError, match="by= right column"):
        pgd.select(Booking).asof_join(
            AsofTariff,
            by=(Booking.dormitory_id, Booking.dormitory_id),
            on_at=(Booking.created_at, AsofTariff.effective_at),
        )
    with pytest.raises(pgd.JoinLintError, match="No foreign key"):
        pgd.select(Booking).asof_join(
            Region,
            via=Booking.dormitory_id,
            on_at=(Booking.booking_id, Region.region_id),
        )

    # CTE-rooted Select + Expr on_at + PK-covered order column
    q_cte = pgd.compile(
        pgd.with_(
            cte,
            query=pgd.select(cte)
            .columns(cte[Booking.created_at])
            .asof_join(AsofTariff, on_at=(cte[Booking.created_at], AsofTariff.effective_at)),
        )
    )
    assert "asof_tariff.effective_at <= b_cte.created_at" in q_cte.sql

    # Multi-hop outer join + PK-covered single-col asof_join
    q_pk = pgd.compile(
        pgd.select(Dormitory)
        .join(Booking)
        .asof_join(
            SecurityShift,
            on_at=(Booking.booking_id, SecurityShift.security_shift_id),
        )
    )
    assert "ORDER BY security_shift.security_shift_id DESC" in q_pk.sql


@pytest.mark.unit
def test_knn_join_compiles_two_way_union_all_and_validates_k() -> None:
    q = pgd.compile(
        pgd.select(Booking)
        .knn_join(
            AsofTariff,
            by=(Booking.dormitory_id, AsofTariff.dormitory_id),
            on_at=(Booking.created_at, AsofTariff.effective_at),
            k=2,
            max_distance=timedelta(hours=6),
            where=AsofTariff.rate > Decimal(0),
        )
        .columns(Booking.booking_id, AsofTariff.rate)
    )
    assert "LEFT JOIN LATERAL (" in q.sql
    assert "UNION ALL" in q.sql
    assert "booking.created_at - asof_tariff.effective_at AS _pgdorm_dist" in q.sql
    assert "asof_tariff.effective_at - booking.created_at AS _pgdorm_dist" in q.sql
    assert "asof_tariff.effective_at <= booking.created_at" in q.sql
    assert "asof_tariff.effective_at > booking.created_at" in q.sql
    assert "asof_tariff.effective_at >= booking.created_at - $1" in q.sql
    assert "asof_tariff.effective_at <= booking.created_at + $4" in q.sql
    assert "ORDER BY _pgdorm_dist ASC, effective_at ASC" in q.sql
    assert ") AS asof_tariff ON TRUE" in q.sql

    # Unpartitioned global knn_join (no max_distance, no where)
    q_glob = pgd.compile(
        pgd.select(Booking).knn_join(
            AsofTariff,
            on_at=(Booking.created_at, AsofTariff.effective_at),
            k=3,
        )
    )
    assert "UNION ALL" in q_glob.sql

    # Invalid k values rejected
    with pytest.raises(pgd.QueryBuildError, match="integer >= 1"):
        pgd.select(Booking).knn_join(
            AsofTariff, on_at=(Booking.created_at, AsofTariff.effective_at), k=0
        )
    with pytest.raises(pgd.QueryBuildError, match="integer >= 1"):
        pgd.select(Booking).knn_join(
            AsofTariff, on_at=(Booking.created_at, AsofTariff.effective_at), k=True
        )


@pytest.mark.unit
@pytest.mark.parametrize("join_name", ["asof_join", "knn_join"])
def test_temporal_join_rejects_ambiguous_foreign_keys(join_name: str) -> None:
    """DoorEvent references both Room and Dormitory: picking neither key would match globally."""
    at = pgd.lit(datetime(2026, 6, 1, tzinfo=UTC))
    scanned_at_lookup = getattr(pgd.select(Room).join(Dormitory), join_name)
    with pytest.raises(pgd.JoinLintError, match="ambiguous"):
        scanned_at_lookup(DoorEvent, on_at=(at, DoorEvent.scanned_at))

    by_room = getattr(pgd.select(Room).join(Dormitory), join_name)(
        DoorEvent, on_at=(at, DoorEvent.scanned_at), via=DoorEvent.room_id
    )
    sql = pgd.compile(by_room.allow_seq_scan(reason="tiny fixture")).sql
    assert "door_event.room_id = room.room_id" in sql


@pytest.mark.unit
def test_repeated_join_targets_require_an_alias() -> None:
    """A second door_event (lateral or plain) would collide with the first relation name."""
    at = pgd.lit(datetime(2026, 6, 1, tzinfo=UTC))
    last_scan = pgd.select(Room).asof_join(
        DoorEvent, on_at=(at, DoorEvent.scanned_at), via=DoorEvent.room_id
    )
    with pytest.raises(pgd.QueryBuildError, match=r"requires Table\.alias"):
        last_scan.asof_join(DoorEvent, on_at=(at, DoorEvent.scanned_at), via=DoorEvent.room_id)
    with pytest.raises(pgd.QueryBuildError, match="'door_event' is already part of this query"):
        last_scan.join(DoorEvent)
    with pytest.raises(pgd.QueryBuildError, match="'dormitory' is already part of this query"):
        pgd.select(Room).join(Dormitory).join(Dormitory, kind=pgd.enums.JoinKind.CROSS)


@pytest.mark.unit
def test_asof_index_lint_reads_the_single_table_root_for_variants() -> None:
    """AsofPromoTariff rows live in asof_tariff, covered by (dormitory_id, effective_at)."""
    at = pgd.lit(datetime(2026, 6, 1, tzinfo=UTC))
    q = pgd.select(Dormitory).asof_join(AsofPromoTariff, on_at=(at, AsofPromoTariff.effective_at))
    sql = pgd.compile(q).sql
    assert "asof_tariff.dormitory_id = dormitory.dormitory_id" in sql


@pytest.mark.unit
def test_temporal_join_rejects_negative_tolerance_and_max_distance() -> None:
    at = pgd.lit(datetime(2026, 6, 1, tzinfo=UTC))
    with pytest.raises(pgd.QueryBuildError, match=r"tolerance.*non-negative"):
        pgd.select(Booking).asof_join(
            AsofTariff,
            by=(Booking.dormitory_id, AsofTariff.dormitory_id),
            on_at=(Booking.created_at, AsofTariff.effective_at),
            tolerance=timedelta(seconds=-1),
        )
    with pytest.raises(pgd.QueryBuildError, match=r"max_distance.*non-negative"):
        pgd.select(Booking).knn_join(
            AsofTariff,
            by=(Booking.dormitory_id, AsofTariff.dormitory_id),
            on_at=(Booking.created_at, AsofTariff.effective_at),
            max_distance=-1,
        )
    with pytest.raises(pgd.QueryBuildError, match=r"max_distance.*non-negative"):
        pgd.select(Booking).knn_join(
            AsofTariff,
            by=(Booking.dormitory_id, AsofTariff.dormitory_id),
            on_at=(Booking.created_at, AsofTariff.effective_at),
            max_distance=Decimal("-0.5"),
        )
    # Non-ordered or zero bounds pass without error.
    ok_zero = pgd.select(Booking).asof_join(
        AsofTariff,
        by=(Booking.dormitory_id, AsofTariff.dormitory_id),
        on_at=(Booking.created_at, AsofTariff.effective_at),
        tolerance=timedelta(0),
    )
    assert "LIMIT" in pgd.compile(ok_zero).sql
    ok_other = pgd.select(Dormitory).knn_join(
        AsofTariff,
        on_at=(at, AsofTariff.effective_at),
        max_distance=pgd.lit(timedelta(days=1)),
    )
    assert "UNION ALL" in pgd.compile(ok_other).sql
