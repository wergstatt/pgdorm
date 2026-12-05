from datetime import date
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, CustomType, Table
from pgdorm.query import compile_statement as compile_stmt

pytestmark = pytest.mark.unit


class Metric(Table, schema="public"):
    metric_id: Col[int] = pg.pk()
    kind: Col[str]
    score: Col[int]
    day: Col[date]


class TaskRun(Table, schema="public"):
    task_run_id: Col[int] = pg.pk(default=pg.identity())
    dag_id: Col[str]
    state: Col[Annotated[str, CustomType(pg_type="task_state")]]


def test_reverse_arithmetic_preserves_order() -> None:
    q_sub = pg.compile(pg.select(Metric).columns(100 - Metric.score))
    assert q_sub.sql == "SELECT $1 - score\nFROM public.metric"

    q_add = pg.compile(pg.select(Metric).columns(10 + Metric.score))
    assert q_add.sql == "SELECT $1 + score\nFROM public.metric"

    q_mul = pg.compile(pg.select(Metric).columns(2 * Metric.score))
    assert q_mul.sql == "SELECT $1 * score\nFROM public.metric"


def test_expr_in_any_and_param_slot() -> None:
    expr = Metric.score + 1
    q = pg.compile(pg.select(Metric).where(expr.in_any([10, 20])))
    assert "WHERE score + $1 = ANY($2)" in q.sql

    q_empty = pg.compile(pg.select(Metric).where((Metric.score + 1).in_any([])))
    assert "= ANY($2)" in q_empty.sql

    p = pg.param("scores", list[int])
    q_slot = pg.compile(pg.select(Metric).where(expr.in_any(p)))
    assert "= ANY($2)" in q_slot.sql

    untyped_expr = pg.func("coalesce", Metric.kind, "x")
    assert "= ANY($2)" in pg.compile(pg.select(Metric).where(untyped_expr.in_any(["a"]))).sql
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        untyped_expr.in_any(pg.param("p"))


def test_custom_type_array_paths_and_cast() -> None:
    q_in = compile_stmt(pg.select(TaskRun).where(TaskRun.state.in_any(["queued", "running"])))
    assert "ANY(cast($1 AS task_state[]))" in q_in.sql

    q_ne = compile_stmt(pg.select(TaskRun).where(TaskRun.state.ne_all(["failed"])))
    assert "ALL(cast($1 AS task_state[]))" in q_ne.sql

    q_ins = compile_stmt(pg.insert_many(TaskRun, [TaskRun(dag_id="d1", state="queued")]))
    assert "cast($2 AS task_state[])" in q_ins.sql

    cast_expr = pg.cast(TaskRun.dag_id, "task_state")
    assert cast_expr._pg_type == "task_state"
    q_cast = compile_stmt(pg.select(TaskRun).columns(cast_expr.alias("s")))
    assert "cast(dag_id AS task_state)" in q_cast.sql


def test_extract_and_common_sql_cast_spellings() -> None:
    q_col = pg.compile(
        pg.select(Metric).columns(pg.extract(pg.enums.ExtractField.YEAR, Metric.day))
    )
    assert q_col.sql == "SELECT extract(YEAR FROM day)\nFROM public.metric"

    q_expr = pg.compile(
        pg.select(Metric).columns(pg.extract(pg.enums.ExtractField.MONTH, Metric.day + 1))
    )
    assert q_expr.sql == "SELECT extract(MONTH FROM day + $1)\nFROM public.metric"

    q_lit = pg.compile(pg.select_expr(pg.extract(pg.enums.ExtractField.DAY, date(2026, 4, 15))))
    assert q_lit.sql == "SELECT extract(DAY FROM $1)"

    with pytest.raises(TypeError, match="ExtractField"):
        pg.extract("not_a_field", Metric.day)  # ty: ignore[invalid-argument-type]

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
        assert f"cast(score AS {expected_sql})" in q_cast.sql
