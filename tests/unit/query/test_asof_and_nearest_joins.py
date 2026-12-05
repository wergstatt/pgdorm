from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pg
from tests.test_support.dorm import CleaningTask, DoorEvent, Dormitory, Room


class AsofDorm(pg.Table):
    asof_dorm_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(unique=True)


class AsofBooking(pg.Table):
    asof_booking_id: pg.Col[int] = pg.pk(default=pg.identity())
    asof_dorm_id: pg.Col[int] = pg.fk(AsofDorm, on_delete=pg.enums.OnDelete.CASCADE)
    booked_at: pg.Col[datetime]


class AsofTariff(pg.Table):
    asof_tariff_id: pg.Col[int] = pg.pk(default=pg.identity())
    asof_dorm_id: pg.Col[int] = pg.fk(AsofDorm, on_delete=pg.enums.OnDelete.CASCADE)
    effective_at: pg.Col[datetime]
    rate: pg.Col[Decimal]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.asof_dorm_id, cls.effective_at),)


class AsofUnindexedTariff(pg.Table):
    asof_unindexed_tariff_id: pg.Col[int] = pg.pk(default=pg.identity())
    asof_dorm_id: pg.Col[int] = pg.fk(AsofDorm, on_delete=pg.enums.OnDelete.CASCADE)
    effective_at: pg.Col[datetime]
    rate: pg.Col[Decimal]


class AsofFxRate(pg.Table):
    asof_fx_rate_id: pg.Col[int] = pg.pk(default=pg.identity())
    quoted_at: pg.Col[datetime] = pg.col(unique=True)
    usd_per_eur: pg.Col[Decimal]


class AsofEvent(pg.Table):
    asof_event_id: pg.Col[int] = pg.pk(default=pg.identity())
    asof_booking_id: pg.Col[int] = pg.fk(AsofBooking, on_delete=pg.enums.OnDelete.CASCADE)
    recorded_at: pg.Col[datetime]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.asof_booking_id, cls.recorded_at),)


class AsofLedgerKindType(pg.TypeTable):
    DEPOSIT = 1
    REFUND = 2


class AsofLedgerEntry(pg.Table):
    asof_ledger_entry_id: pg.Col[int] = pg.pk(default=pg.identity())
    asof_ledger_kind_type_id: pg.Col[AsofLedgerKindType] = pg.discriminator(AsofLedgerKindType)
    asof_booking_id: pg.Col[int] = pg.fk(AsofBooking, on_delete=pg.enums.OnDelete.CASCADE)
    posted_at: pg.Col[datetime]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.asof_booking_id, cls.posted_at),)


class AsofDeposit(AsofLedgerEntry, variant=AsofLedgerKindType.DEPOSIT):
    note: pg.Col[str | None] = pg.col(default=None)


@pytest.mark.unit
def test_asof_join_compiles_backward_forward_tolerance_and_where() -> None:
    q = pg.compile(
        pg.select(AsofBooking)
        .asof_join(
            AsofTariff,
            by=(AsofBooking.asof_dorm_id, AsofTariff.asof_dorm_id),
            on_at=(AsofBooking.booked_at, AsofTariff.effective_at),
            tolerance=timedelta(days=30),
            where=AsofTariff.rate > Decimal(0),
        )
        .columns(AsofBooking.asof_booking_id, AsofTariff.rate)
    )
    assert "LEFT JOIN LATERAL (" in q.sql
    assert "asof_tariff.asof_dorm_id = asof_booking.asof_dorm_id" in q.sql
    assert "asof_tariff.effective_at <= asof_booking.booked_at" in q.sql
    assert "asof_tariff.effective_at >= asof_booking.booked_at - $1" in q.sql
    assert "ORDER BY asof_tariff.effective_at DESC" in q.sql
    assert "LIMIT $3" in q.sql
    assert ") AS asof_tariff ON TRUE" in q.sql

    # Forward strict + INNER + global unpartitioned (unique index on quoted_at)
    q_fwd = pg.compile(
        pg.select(AsofBooking)
        .asof_join(
            AsofFxRate,
            on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at),
            direction=pg.enums.AsofDirection.FORWARD_STRICT,
            tolerance=timedelta(hours=2),
            kind=pg.enums.LateralJoinKind.INNER,
        )
        .columns(AsofBooking.asof_booking_id, AsofFxRate.usd_per_eur)
    )
    assert "\nJOIN LATERAL (" in q_fwd.sql
    assert "asof_fx_rate.quoted_at > asof_booking.booked_at" in q_fwd.sql
    assert "asof_fx_rate.quoted_at <= asof_booking.booked_at + $1" in q_fwd.sql
    assert "ORDER BY asof_fx_rate.quoted_at ASC" in q_fwd.sql


@pytest.mark.unit
def test_asof_join_auto_fk_cte_and_validation_guards() -> None:
    # Auto-FK discovery (AsofEvent -> AsofBooking) covered by Unique(asof_booking_id, recorded_at)
    q_fk = pg.compile(
        pg.select(AsofBooking)
        .asof_join(AsofEvent, on_at=(AsofBooking.booked_at, AsofEvent.recorded_at))
        .columns(AsofBooking.asof_booking_id, AsofEvent.recorded_at)
    )
    assert "asof_event.asof_booking_id = asof_booking.asof_booking_id" in q_fk.sql

    # Missing composite B-tree index triggers JoinLintError
    with pytest.raises(pg.JoinLintError, match="composite B-tree index"):
        pg.compile(
            pg.select(AsofBooking).asof_join(
                AsofUnindexedTariff,
                by=[(AsofBooking.asof_dorm_id, AsofUnindexedTariff.asof_dorm_id)],
                on_at=(AsofBooking.booked_at, AsofUnindexedTariff.effective_at),
            )
        )

    # Explicit opt-out via allow_seq_scan succeeds
    q_opt = pg.compile(
        pg.select(AsofBooking)
        .asof_join(
            AsofUnindexedTariff,
            by=[(AsofBooking.asof_dorm_id, AsofUnindexedTariff.asof_dorm_id)],
            on_at=(AsofBooking.booked_at, AsofUnindexedTariff.effective_at),
        )
        .allow_seq_scan(reason="tiny test table")
    )
    assert "FROM asof_unindexed_tariff AS asof_unindexed_tariff" in q_opt.sql

    # Validation guards
    cte = pg.cte("b_cte", pg.select(AsofBooking).columns(AsofBooking.booked_at))
    with pytest.raises(TypeError, match="only joins schema Tables"):
        pg.select(AsofBooking).asof_join(
            cte,  # ty: ignore[invalid-argument-type]
            on_at=(AsofBooking.booked_at, AsofTariff.effective_at),
        )
    with pytest.raises(TypeError, match="table-less Select"):
        pg.select_expr(pg.lit(1)).asof_join(
            AsofFxRate, on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at)
        )
    with pytest.raises(pg.QueryBuildError, match="LEFT or INNER"):
        pg.select(AsofBooking).asof_join(
            AsofFxRate,
            on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at),
            kind=pg.enums.LateralJoinKind.CROSS,
        )
    with pytest.raises(pg.QueryBuildError, match="Cannot combine by= with via="):
        pg.select(AsofBooking).asof_join(
            AsofEvent,
            by=(AsofBooking.asof_booking_id, AsofEvent.asof_booking_id),
            via=AsofEvent.asof_booking_id,
            on_at=(AsofBooking.booked_at, AsofEvent.recorded_at),
        )
    with pytest.raises(pg.QueryBuildError, match=r"requires Table\.alias"):
        pg.select(AsofBooking).asof_join(
            AsofBooking, on_at=(AsofBooking.booked_at, AsofBooking.booked_at)
        )
    with pytest.raises(pg.QueryBuildError, match="on_at right column"):
        pg.select(AsofBooking).asof_join(
            AsofFxRate, on_at=(AsofBooking.booked_at, AsofTariff.effective_at)
        )
    with pytest.raises(pg.QueryBuildError, match="must not be empty"):
        pg.select(AsofBooking).asof_join(
            AsofTariff, by=[], on_at=(AsofBooking.booked_at, AsofTariff.effective_at)
        )
    with pytest.raises(pg.QueryBuildError, match="by= right column"):
        pg.select(AsofBooking).asof_join(
            AsofTariff,
            by=(AsofBooking.asof_dorm_id, AsofBooking.asof_dorm_id),
            on_at=(AsofBooking.booked_at, AsofTariff.effective_at),
        )
    with pytest.raises(pg.JoinLintError, match="No foreign key"):
        pg.select(AsofBooking).asof_join(
            AsofFxRate,
            via=AsofBooking.asof_dorm_id,
            on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at),
        )

    # CTE-rooted Select + Expr on_at + PK-covered order column
    q_cte = pg.compile(
        pg.with_(
            cte,
            query=pg.select(cte).asof_join(
                AsofFxRate, on_at=(cte.col("booked_at", datetime), AsofFxRate.quoted_at)
            ),
        )
    )
    assert "asof_fx_rate.quoted_at <= b_cte.booked_at" in q_cte.sql

    # Multi-hop outer join + PK-covered single-col asof_join
    q_pk = pg.compile(
        pg.select(AsofDorm)
        .join(AsofBooking)
        .asof_join(
            AsofFxRate,
            on_at=(AsofBooking.asof_booking_id, AsofFxRate.asof_fx_rate_id),
        )
    )
    assert "ORDER BY asof_fx_rate.asof_fx_rate_id DESC" in q_pk.sql


@pytest.mark.unit
def test_knn_join_compiles_two_way_union_all_and_validates_k() -> None:
    q = pg.compile(
        pg.select(AsofBooking)
        .knn_join(
            AsofTariff,
            by=(AsofBooking.asof_dorm_id, AsofTariff.asof_dorm_id),
            on_at=(AsofBooking.booked_at, AsofTariff.effective_at),
            k=2,
            max_distance=timedelta(hours=6),
            where=AsofTariff.rate > Decimal(0),
        )
        .columns(AsofBooking.asof_booking_id, AsofTariff.rate)
    )
    assert "LEFT JOIN LATERAL (" in q.sql
    assert "UNION ALL" in q.sql
    assert "asof_booking.booked_at - asof_tariff.effective_at AS _pgdorm_dist" in q.sql
    assert "asof_tariff.effective_at - asof_booking.booked_at AS _pgdorm_dist" in q.sql
    assert "asof_tariff.effective_at <= asof_booking.booked_at" in q.sql
    assert "asof_tariff.effective_at > asof_booking.booked_at" in q.sql
    assert "asof_tariff.effective_at >= asof_booking.booked_at - $1" in q.sql
    assert "asof_tariff.effective_at <= asof_booking.booked_at + $4" in q.sql
    assert "ORDER BY _pgdorm_dist ASC, effective_at ASC" in q.sql
    assert ") AS asof_tariff ON TRUE" in q.sql

    # Unpartitioned global knn_join (no max_distance, no where)
    q_glob = pg.compile(
        pg.select(AsofBooking).knn_join(
            AsofFxRate,
            on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at),
            k=3,
        )
    )
    assert "UNION ALL" in q_glob.sql

    # Invalid k values rejected
    with pytest.raises(pg.QueryBuildError, match="integer >= 1"):
        pg.select(AsofBooking).knn_join(
            AsofFxRate, on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at), k=0
        )
    with pytest.raises(pg.QueryBuildError, match="integer >= 1"):
        pg.select(AsofBooking).knn_join(
            AsofFxRate, on_at=(AsofBooking.booked_at, AsofFxRate.quoted_at), k=True
        )


@pytest.mark.unit
@pytest.mark.parametrize("join_name", ["asof_join", "knn_join"])
def test_temporal_join_rejects_ambiguous_foreign_keys(join_name: str) -> None:
    """DoorEvent references both Room and Dormitory: picking neither key would match globally."""
    at = pg.lit(datetime(2026, 6, 1, tzinfo=UTC))
    scanned_at_lookup = getattr(pg.select(Room).join(Dormitory), join_name)
    with pytest.raises(pg.JoinLintError, match="ambiguous"):
        scanned_at_lookup(DoorEvent, on_at=(at, DoorEvent.scanned_at))

    by_room = getattr(pg.select(Room).join(Dormitory), join_name)(
        DoorEvent, on_at=(at, DoorEvent.scanned_at), via=DoorEvent.room_id
    )
    sql = pg.compile(by_room.allow_seq_scan(reason="tiny fixture")).sql
    assert "door_event.room_id = room.room_id" in sql


@pytest.mark.unit
@pytest.mark.parametrize("join_name", ["asof_join", "knn_join"])
def test_temporal_join_rejects_joined_table_subtype_targets(join_name: str) -> None:
    """CleaningTask's summary/room_id live on task; a lone cleaning_task scan cannot see them."""
    towel_lookup = getattr(pg.select(Room), join_name)
    with pytest.raises(pg.QueryBuildError, match="joined-table subtype 'CleaningTask'"):
        towel_lookup(CleaningTask, on_at=(pg.lit(3), CleaningTask.extra_towels))


@pytest.mark.unit
def test_repeated_join_targets_require_an_alias() -> None:
    """A second door_event (lateral or plain) would collide with the first relation name."""
    at = pg.lit(datetime(2026, 6, 1, tzinfo=UTC))
    last_scan = pg.select(Room).asof_join(
        DoorEvent, on_at=(at, DoorEvent.scanned_at), via=DoorEvent.room_id
    )
    with pytest.raises(pg.QueryBuildError, match=r"requires Table\.alias"):
        last_scan.asof_join(DoorEvent, on_at=(at, DoorEvent.scanned_at), via=DoorEvent.room_id)
    with pytest.raises(pg.QueryBuildError, match="'door_event' is already part of this query"):
        last_scan.join(DoorEvent)
    with pytest.raises(pg.QueryBuildError, match="'dormitory' is already part of this query"):
        pg.select(Room).join(Dormitory).join(Dormitory, kind=pg.enums.JoinKind.CROSS)


@pytest.mark.unit
def test_asof_index_lint_reads_the_single_table_root_for_variants() -> None:
    """AsofDeposit rows live in asof_ledger_entry, whose (booking, posted_at) index covers them."""
    q = pg.select(AsofBooking).asof_join(
        AsofDeposit, on_at=(AsofBooking.booked_at, AsofDeposit.posted_at)
    )
    sql = pg.compile(q).sql
    assert "asof_ledger_entry.asof_booking_id = asof_booking.asof_booking_id" in sql
