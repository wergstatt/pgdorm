from datetime import date
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class W3Metric(pg.Table):
    w3_metric_id: pg.Col[int] = pg.pk(default=pg.identity())
    kind: pg.Col[str]
    score: pg.Col[int]
    day: pg.Col[date]


async def test_distinct_and_expr_helpers_live(pg_db: TestDB) -> None:
    await pg_db.create_all(W3Metric)
    await pg_db.insert_many(
        [
            W3Metric(kind="a", score=10, day=date(2025, 3, 15)),
            W3Metric(kind="a", score=30, day=date(2026, 7, 20)),
            W3Metric(kind="b", score=20, day=date(2026, 1, 5)),
        ]
    )

    kinds = await pg_db.all(
        pg.select(W3Metric).columns(W3Metric.kind).distinct().order_by(W3Metric.kind.asc())
    )
    assert kinds == [("a",), ("b",)]

    top_per_kind = await pg_db.all(
        pg.select(W3Metric)
        .columns(W3Metric.kind, W3Metric.score)
        .distinct(W3Metric.kind)
        .order_by(W3Metric.kind.asc(), W3Metric.score.desc())
    )
    assert top_per_kind == [("a", 30), ("b", 20)]

    rsub_rows = await pg_db.all(
        pg.select(W3Metric)
        .columns(100 - W3Metric.score)
        .where((W3Metric.score + 5).in_any([15, 25]))
        .order_by(W3Metric.score.asc())
    )
    assert rsub_rows == [(90,), (80,)]

    years = await pg_db.all(
        pg.select(W3Metric)
        .columns(pg.extract("year", W3Metric.day))
        .distinct()
        .order_by(pg.extract("year", W3Metric.day).asc())
    )
    assert years == [(Decimal(2025),), (Decimal(2026),)]

    cast_row = await pg_db.one(
        pg.select(W3Metric)
        .columns(
            pg.cast(W3Metric.score, "integer", returns=int),
            pg.cast(W3Metric.score, "double precision", returns=float),
        )
        .where(W3Metric.score == 30)
    )
    assert cast_row == (30, 30.0)
