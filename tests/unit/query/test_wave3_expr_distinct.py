from datetime import date

import pytest

import pgdorm as pg

pytestmark = pytest.mark.unit


class Metric(pg.Table):
    metric_id: pg.Col[int] = pg.pk()
    kind: pg.Col[str]
    score: pg.Col[int]
    day: pg.Col[date]


def test_select_distinct_and_distinct_on() -> None:
    q1 = pg.compile(pg.select(Metric).columns(Metric.kind).distinct())
    assert q1.sql == 'SELECT DISTINCT "kind"\nFROM "metric"'

    q2 = pg.compile(
        pg.select(Metric)
        .columns(Metric.kind, Metric.score)
        .distinct(Metric.kind)
        .order_by(Metric.kind.asc(), Metric.score.desc())
    )
    assert q2.sql == (
        'SELECT DISTINCT ON ("kind") "kind", "score"\n'
        'FROM "metric"\n'
        'ORDER BY "kind" ASC, "score" DESC'
    )

    q3 = pg.compile(pg.select(Metric).distinct(Metric.kind, Metric.score + 1))
    assert q3.sql.startswith('SELECT DISTINCT ON ("kind", "score" + $1)\n')


def test_reverse_arithmetic_preserves_order() -> None:
    q_sub = pg.compile(pg.select(Metric).columns(100 - Metric.score))
    assert q_sub.sql == 'SELECT $1 - "score"\nFROM "metric"'

    q_add = pg.compile(pg.select(Metric).columns(10 + Metric.score))
    assert q_add.sql == 'SELECT $1 + "score"\nFROM "metric"'

    q_mul = pg.compile(pg.select(Metric).columns(2 * Metric.score))
    assert q_mul.sql == 'SELECT $1 * "score"\nFROM "metric"'


def test_expr_in_any_and_param_slot() -> None:
    expr = Metric.score + 1
    q = pg.compile(pg.select(Metric).where(expr.in_any([10, 20])))
    assert 'WHERE "score" + $1 = ANY($2)' in q.sql

    q_empty = pg.compile(pg.select(Metric).where((Metric.score + 1).in_any([])))
    assert "= ANY($2)" in q_empty.sql

    p = pg.param("scores", list[int])
    q_slot = pg.compile(pg.select(Metric).where(expr.in_any(p)))
    assert "= ANY($2)" in q_slot.sql

    untyped_expr = pg.func("coalesce", Metric.kind, "x")
    assert "= ANY($2)" in pg.compile(pg.select(Metric).where(untyped_expr.in_any(["a"]))).sql
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        untyped_expr.in_any(pg.param("p"))


def test_extract_and_common_sql_cast_spellings() -> None:
    q_col = pg.compile(pg.select(Metric).columns(pg.extract("year", Metric.day)))
    assert q_col.sql == 'SELECT EXTRACT(YEAR FROM "day")\nFROM "metric"'

    q_expr = pg.compile(pg.select(Metric).columns(pg.extract("month", Metric.day + 1)))
    assert q_expr.sql == 'SELECT EXTRACT(MONTH FROM "day" + $1)\nFROM "metric"'

    q_lit = pg.compile(pg.select_expr(pg.extract("day", date(2026, 4, 15))))
    assert q_lit.sql == "SELECT EXTRACT(DAY FROM $1)"

    with pytest.raises(ValueError, match="invalid EXTRACT field"):
        pg.extract("not_a_field", Metric.day)

    for spelling, expected_sql in (
        ("integer", "INTEGER"),
        ("int", "INTEGER"),
        ("bigint", "BIGINT"),
        ("smallint", "SMALLINT"),
        ("boolean", "BOOLEAN"),
        ("bool", "BOOLEAN"),
        ("double precision", "DOUBLE PRECISION"),
        ("real", "REAL"),
        ("character varying", "TEXT"),
    ):
        q_cast = pg.compile(pg.select(Metric).columns(pg.cast(Metric.score, spelling)))
        assert f'CAST("score" AS {expected_sql})' in q_cast.sql
