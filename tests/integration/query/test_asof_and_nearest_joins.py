from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pg


class RateDorm(pg.Table, schema="public"):
    rate_dorm_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(unique=True)


class RateQuote(pg.Table, schema="public"):
    rate_quote_id: pg.Col[int] = pg.pk(default=pg.identity())
    rate_dorm_id: pg.Col[int] = pg.fk(RateDorm, on_delete=pg.enums.OnDelete.CASCADE)
    effective_at: pg.Col[datetime]
    nightly_rate: pg.Col[Decimal]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.rate_dorm_id, cls.effective_at),)


class RateStay(pg.Table, schema="public"):
    rate_stay_id: pg.Col[int] = pg.pk(default=pg.identity())
    rate_dorm_id: pg.Col[int] = pg.fk(RateDorm, on_delete=pg.enums.OnDelete.CASCADE)
    code: pg.Col[str] = pg.col(unique=True)
    booked_at: pg.Col[datetime]


@pytest.mark.integration
async def test_asof_join_live_execution_tolerance_and_explain(pg_db: pg.Pool) -> None:
    await pg_db.create_all(RateDorm, RateQuote, RateStay)

    dorm = await pg_db.one(pg.insert(RateDorm).values(RateDorm(name="Lisbon")).returning(RateDorm))
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    await pg_db.execute(
        pg.insert_many(
            RateQuote,
            [
                RateQuote(
                    rate_dorm_id=dorm.rate_dorm_id,
                    effective_at=t0,
                    nightly_rate=Decimal("100.00"),
                ),
                RateQuote(
                    rate_dorm_id=dorm.rate_dorm_id,
                    effective_at=t0 + timedelta(days=10),
                    nightly_rate=Decimal("150.00"),
                ),
            ],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            RateStay,
            [
                # Before first quote -> NULL rate
                RateStay(
                    rate_dorm_id=dorm.rate_dorm_id, code="S-0", booked_at=t0 - timedelta(days=1)
                ),
                # Between day 0 and day 10 -> 100.00
                RateStay(
                    rate_dorm_id=dorm.rate_dorm_id, code="S-1", booked_at=t0 + timedelta(days=5)
                ),
                # On/after day 10 -> 150.00
                RateStay(
                    rate_dorm_id=dorm.rate_dorm_id, code="S-2", booked_at=t0 + timedelta(days=12)
                ),
            ],
        )
    )

    q = (
        pg.select(RateStay)
        .asof_join(
            RateQuote,
            by=(RateStay.rate_dorm_id, RateQuote.rate_dorm_id),
            on_at=(RateStay.booked_at, RateQuote.effective_at),
        )
        .columns(RateStay.code, RateQuote.nightly_rate)
        .order_by(RateStay.code.asc())
    )
    rows = await pg_db.all(q)
    assert rows == [
        ("S-0", None),
        ("S-1", Decimal("100.00")),
        ("S-2", Decimal("150.00")),
    ]

    # Tolerance=timedelta(days=3) filters out S-1 (5 days after t0) while keeping S-2 (2 days).
    q_tol = (
        pg.select(RateStay)
        .asof_join(
            RateQuote,
            by=(RateStay.rate_dorm_id, RateQuote.rate_dorm_id),
            on_at=(RateStay.booked_at, RateQuote.effective_at),
            tolerance=timedelta(days=3),
        )
        .columns(RateStay.code, RateQuote.nightly_rate)
        .order_by(RateStay.code.asc())
    )
    rows_tol = await pg_db.all(q_tol)
    assert rows_tol == [
        ("S-0", None),
        ("S-1", None),
        ("S-2", Decimal("150.00")),
    ]

    # Planner proof: B-tree Index Scan Backward with Limit 1 (zero Sort node!).
    plan = await pg_db.explain(q)
    assert '"Node Type": "Limit"' in plan.raw_json
    assert '"Node Type": "Sort"' not in plan.raw_json


@pytest.mark.integration
async def test_knn_join_live_two_way_btree_closest_k_and_max_distance(pg_db: pg.Pool) -> None:
    await pg_db.create_all(RateDorm, RateQuote, RateStay)

    dorm = await pg_db.one(pg.insert(RateDorm).values(RateDorm(name="Porto")).returning(RateDorm))
    t0 = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    await pg_db.execute(
        pg.insert_many(
            RateQuote,
            [
                RateQuote(
                    rate_dorm_id=dorm.rate_dorm_id,
                    effective_at=t0 - timedelta(hours=10),
                    nightly_rate=Decimal("80.00"),
                ),
                RateQuote(
                    rate_dorm_id=dorm.rate_dorm_id,
                    effective_at=t0 - timedelta(hours=2),
                    nightly_rate=Decimal("100.00"),
                ),
                RateQuote(
                    rate_dorm_id=dorm.rate_dorm_id,
                    effective_at=t0 + timedelta(hours=1),
                    nightly_rate=Decimal("120.00"),
                ),
                RateQuote(
                    rate_dorm_id=dorm.rate_dorm_id,
                    effective_at=t0 + timedelta(hours=8),
                    nightly_rate=Decimal("140.00"),
                ),
            ],
        )
    )
    await pg_db.execute(
        pg.insert(RateStay).values(
            RateStay(rate_dorm_id=dorm.rate_dorm_id, code="P-1", booked_at=t0)
        )
    )

    # Closest k=2 quotes around t0: +1h (120.00) and -2h (100.00), skipping -10h and +8h!
    q = (
        pg.select(RateStay)
        .knn_join(
            RateQuote,
            by=(RateStay.rate_dorm_id, RateQuote.rate_dorm_id),
            on_at=(RateStay.booked_at, RateQuote.effective_at),
            k=2,
        )
        .columns(RateStay.code, RateQuote.nightly_rate)
    )
    rows = await pg_db.all(q)
    assert rows == [("P-1", Decimal("120.00")), ("P-1", Decimal("100.00"))]

    # max_distance=90m keeps only +1h (120.00), dropping -2h.
    q_max = (
        pg.select(RateStay)
        .knn_join(
            RateQuote,
            by=(RateStay.rate_dorm_id, RateQuote.rate_dorm_id),
            on_at=(RateStay.booked_at, RateQuote.effective_at),
            k=2,
            max_distance=timedelta(minutes=90),
        )
        .columns(RateStay.code, RateQuote.nightly_rate)
    )
    assert await pg_db.all(q_max) == [("P-1", Decimal("120.00"))]

    # Planner proof: 2-way Append (UNION ALL) with two Limit sub-arms on the B-tree index.
    plan = await pg_db.explain(q)
    assert '"Node Type": "Append"' in plan.raw_json
    assert plan.raw_json.count('"Node Type": "Limit"') >= 3
