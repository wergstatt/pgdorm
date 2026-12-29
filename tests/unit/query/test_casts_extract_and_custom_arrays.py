from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pgd
from pgdorm import Col, Table
from pgdorm.model import resolve_pg_type
from pgdorm.query._internal import compile_statement as compile_stmt
from pgdorm.types import CustomType
from tests.test_support.dorm import Dormitory

pytestmark = pytest.mark.unit


class TaskRun(Table, schema="public"):
    task_run_id: Col[int] = pgd.pk()
    dag_id: Col[str]
    state: Col[Annotated[str, CustomType(pg_type="task_state")]]


def test_reverse_arithmetic_preserves_order() -> None:
    q_sub = pgd.compile(pgd.select(Dormitory).columns(100 - Dormitory.dormitory_id))
    assert q_sub.sql == "SELECT $1 - dormitory_id\nFROM core.dormitory"

    q_add = pgd.compile(pgd.select(Dormitory).columns(10 + Dormitory.dormitory_id))
    assert q_add.sql == "SELECT $1 + dormitory_id\nFROM core.dormitory"

    q_mul = pgd.compile(pgd.select(Dormitory).columns(2 * Dormitory.dormitory_id))
    assert q_mul.sql == "SELECT $1 * dormitory_id\nFROM core.dormitory"


def test_expr_in_any_and_param_slot() -> None:
    expr = Dormitory.dormitory_id + 1
    q = pgd.compile(pgd.select(Dormitory).where(expr.in_any([10, 20])))
    assert "WHERE dormitory_id + $1 = ANY($2)" in q.sql

    q_empty = pgd.compile(pgd.select(Dormitory).where((Dormitory.dormitory_id + 1).in_any([])))
    assert "= ANY($2)" in q_empty.sql

    p = pgd.param("scores", list[int])
    q_slot = pgd.compile(pgd.select(Dormitory).where(expr.in_any(p)))
    assert "= ANY($2)" in q_slot.sql

    from pgdorm import typing as pgt

    untyped_expr = pgd.func("coalesce", Dormitory.name, "x")
    assert "= ANY($2)" in pgd.compile(pgd.select(Dormitory).where(untyped_expr.in_any(["a"]))).sql
    with pytest.raises(TypeError, match="requires an explicit Python or PG type"):
        untyped_expr.in_any(pgt.UntypedParamRef(name="p"))


def test_custom_type_array_paths_and_cast() -> None:
    q_in = compile_stmt(pgd.select(TaskRun).where(TaskRun.state.in_any(["queued", "running"])))
    assert "ANY(cast($1 AS task_state[]))" in q_in.sql

    q_ne = compile_stmt(pgd.select(TaskRun).where(TaskRun.state.ne_all(["failed"])))
    assert "ALL(cast($1 AS task_state[]))" in q_ne.sql

    q_ins = compile_stmt(pgd.insert(TaskRun).values([TaskRun(dag_id="d1", state="queued")]))
    assert "cast($2 AS task_state[])" in q_ins.sql

    cast_expr = pgd.cast(TaskRun.dag_id, "task_state", returns=str)
    assert cast_expr._pg_type == "task_state"
    q_cast = compile_stmt(pgd.select(TaskRun).columns(cast_expr.alias("s")))
    assert "cast(dag_id AS task_state)" in q_cast.sql


def test_extract_and_common_sql_cast_spellings() -> None:
    q_col = pgd.compile(
        pgd.select(Dormitory).columns(
            pgd.fn.extract(pgd.enums.ExtractField.YEAR, Dormitory.opened_on)
        )
    )
    assert q_col.sql == "SELECT extract(YEAR FROM opened_on)\nFROM core.dormitory"

    q_expr = pgd.compile(
        pgd.select(Dormitory).columns(
            pgd.fn.extract(pgd.enums.ExtractField.MONTH, Dormitory.opened_on + 1)
        )
    )
    assert q_expr.sql == "SELECT extract(MONTH FROM opened_on + $1)\nFROM core.dormitory"

    q_lit = pgd.compile(
        pgd.select_expr(pgd.fn.extract(pgd.enums.ExtractField.DAY, date(2026, 4, 15)))
    )
    assert q_lit.sql == "SELECT extract(DAY FROM $1)"

    with pytest.raises(TypeError, match="ExtractField"):
        pgd.fn.extract("not_a_field", Dormitory.opened_on)  # ty: ignore[invalid-argument-type]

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
        q_cast = pgd.compile(
            pgd.select(Dormitory).columns(pgd.cast(Dormitory.dormitory_id, spelling, returns=str))
        )
        assert f"cast(dormitory_id AS {expected_sql})" in q_cast.sql


def test_compile_time_result_formats_and_numrange_tsrange_resolution() -> None:
    assert compile_stmt(pgd.select(TaskRun)).result_formats == [1, 1, 0]
    assert compile_stmt(pgd.select(TaskRun).columns(TaskRun.task_run_id)).result_formats == []
    assert compile_stmt(
        pgd.select(TaskRun).columns(TaskRun.task_run_id, TaskRun.state)
    ).result_formats == [1, 0]
    assert compile_stmt(
        pgd.select(TaskRun).columns(
            TaskRun.task_run_id,
            pgd.cast(TaskRun.dag_id, "custom:task_state", returns=str).alias("s"),
        )
    ).result_formats == [1, 0]
    assert compile_stmt(pgd.union(pgd.select(TaskRun), pgd.select(TaskRun))).result_formats == [
        1,
        1,
        0,
    ]

    cte = pgd.cte("runs", pgd.select(TaskRun))
    assert compile_stmt(pgd.with_(cte, query=pgd.select(TaskRun))).result_formats == [1, 1, 0]

    ins_no_ret = pgd.insert(TaskRun).values(TaskRun(dag_id="d1", state="queued"))
    assert compile_stmt(ins_no_ret).result_formats == []
    assert compile_stmt(ins_no_ret.returning(TaskRun)).result_formats == [1, 1, 0]
    assert compile_stmt(
        ins_no_ret.returning(TaskRun.task_run_id, TaskRun.state)
    ).result_formats == [1, 0]
    assert compile_stmt(
        ins_no_ret.returning(pgd.cast(TaskRun.dag_id, "custom:task_state", returns=str).alias("s"))
    ).result_formats == [0]
    assert compile_stmt(
        pgd.with_(
            cte,
            query=pgd.insert(TaskRun)
            .values(TaskRun(dag_id="d1", state="queued"))
            .returning(TaskRun.state),
        )
    ).result_formats == [0]

    mrg = (
        pgd.merge(TaskRun)
        .using_rows([TaskRun(task_run_id=1, dag_id="d1", state="queued")])
        .on(TaskRun.task_run_id)
        .when_matched_update(state=TaskRun.state)
        .returning(pgd.fn.merge_action(), TaskRun.state)
    )
    assert compile_stmt(mrg).result_formats == [1, 0]

    assert resolve_pg_type(pgd.types.Range[Decimal], col_origin=Col).pg_type == "numrange"
    assert (
        resolve_pg_type(
            pgd.types.Range[Annotated[datetime, pgd.types.Timestamp]], col_origin=Col
        ).pg_type
        == "tsrange"
    )
