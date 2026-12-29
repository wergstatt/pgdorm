from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pgdorm as pgd
from tests.test_support.dorm import Charge, ChargeKind, Guest
from tests.test_support.factories import DormSeededEnv


async def test_rollup_grouping_filter_and_having(dorm_seeded: DormSeededEnv) -> None:
    stay_total = (
        pgd.fn.sum(Charge.amount)
        .filter(Charge.charge_kind_type_id == ChargeKind.NIGHTLY_RATE)
        .alias("stay_total")
    )
    is_grand_total = pgd.fn.grouping(Charge.booking_id).alias("is_grand_total")
    q = (
        pgd.select(Charge)
        .columns(
            Charge.booking_id,
            is_grand_total,
            pgd.fn.count().alias("cnt"),
            stay_total,
        )
        .group_by(pgd.fn.rollup(Charge.booking_id))
        .having(pgd.fn.count() >= 1)
        .order_by(is_grand_total.asc(), Charge.booking_id.asc(nulls_last=True))
        .tag("analytics.charge_rollup")
    )
    rows = await dorm_seeded.pool.all(q)
    b1, b2, b3 = (b.booking_id for b in dorm_seeded.seed.bookings)
    assert rows == [
        (b1, 0, 2, Decimal("420.00")),
        (b2, 0, 2, Decimal("960.00")),
        (b3, 0, 2, Decimal("330.00")),
        (None, 1, 6, Decimal("1710.00")),
    ]


async def test_aggregates_group_by_and_typed_literals(
    dorm_seeded: DormSeededEnv,
) -> None:
    agg_row = await dorm_seeded.pool.one(
        pgd.select(Charge).columns(
            pgd.fn.count(Charge.charge_kind_type_id, distinct=True).alias("distinct_kinds"),
            pgd.fn.avg(Charge.unit_price).alias("avg_unit"),
            pgd.fn.min(Charge.unit_price).alias("min_unit"),
            pgd.fn.max(Charge.unit_price).alias("max_unit"),
            pgd.cast(pgd.fn.max(Charge.unit_price), str).alias("max_txt"),
            pgd.cast(42, str).alias("lit_txt"),
        )
    )
    assert agg_row[0] == 4
    assert agg_row[2] == Decimal("3.00")
    assert agg_row[3] == Decimal("240.00")
    assert agg_row[4] == "240.00"
    assert agg_row[5] == "42"

    plain_grp = await dorm_seeded.pool.all(
        pgd.select(Charge)
        .columns(Charge.booking_id, pgd.fn.count().alias("n"))
        .group_by(Charge.booking_id, pgd.cast(Charge.charge_kind_type_id, str))
    )
    assert len(plain_grp) == 6

    # Typed scalar literals across all inferred PG types
    sample_uuid = UUID("12345678-1234-5678-1234-567812345678")
    sample_dt = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    lit_row = await dorm_seeded.pool.one(
        pgd.select_expr(
            pgd.lit(True),
            pgd.lit(7),
            pgd.lit(3.5),
            pgd.lit(Decimal("9.99")),
            pgd.lit(sample_uuid),
            pgd.lit(sample_dt),
            pgd.lit(b"\xde\xad"),
        )
    )
    assert lit_row == (True, 7, 3.5, Decimal("9.99"), sample_uuid, sample_dt, b"\xde\xad")

    # Column & Expr operator round-trip on live PG 18
    filtered = await dorm_seeded.pool.all(
        pgd.select(Guest)
        .where(
            ((Guest.peanut_points <= 210) & (Guest.country != "FR"))
            | (~Guest.marketing_opt_in.is_false())
        )
        .where(Guest.last_name.ilike("kina%") | Guest.first_name.like("Ada%"))
        .order_by(Guest.guest_id.asc())
    )
    assert [g.first_name for g in filtered] == ["Ada", "Dumbo", "Pip"]
