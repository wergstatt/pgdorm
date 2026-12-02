from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, CustomType, Table
from pgdorm.query import compile_statement as compile_stmt

pytestmark = pytest.mark.unit


class _Dag(Table, strict_pk=False):
    dag_id: Col[str] = pg.pk()
    is_paused: Col[bool]


class _TaskInstance(Table, strict_pk=False):
    task_instance_id: Col[int] = pg.pk(default=pg.identity())
    dag_id: Col[str]
    state: Col[Annotated[str, CustomType(pg_type="task_state")]]


class _Member(Table, strict_pk=False):
    member_id: Col[int] = pg.pk(default=pg.identity())
    firstname: Col[str]
    surname: Col[str]
    slots: Col[int]


def test_correlated_exists_qualifies_columns_and_selects_1_bug_17() -> None:
    q = compile_stmt(
        pg.select(_TaskInstance).where(
            pg.exists(pg.select(_Dag).where(_Dag.dag_id == _TaskInstance.dag_id))
        )
    )
    expected = (
        'EXISTS (SELECT 1\nFROM "__dag"\nWHERE "__dag"."dag_id" = "__task_instance"."dag_id")'
    )
    assert expected in q.sql


def test_group_by_reuses_select_param_slots_bug_3() -> None:
    member = _Member.firstname.concat(" ").concat(_Member.surname).alias("member")
    q = compile_stmt(pg.select(_Member).columns(member).group_by(member))
    assert q.sql.count("$1") == 2
    assert "$2" not in q.sql


def test_window_order_by_expr_and_nulls_first_bugs_2_20() -> None:
    total = pg.sum(_Member.slots).alias("total")
    rk = pg.rank().over(order_by=[total.desc(nulls_first=True)]).alias("rk")
    q = compile_stmt(
        pg.select(_Member)
        .columns(_Member.member_id, total, rk)
        .group_by(_Member.member_id)
        .order_by(_Member.slots.asc(nulls_first=True))
    )
    assert 'OVER (ORDER BY SUM("slots") DESC NULLS FIRST)' in q.sql
    assert 'ORDER BY "slots" ASC NULLS FIRST' in q.sql

    unaliased_q = compile_stmt(
        pg.select(_Member).order_by((_Member.slots + 1).desc(nulls_first=True))
    )
    assert 'ORDER BY "slots" + $1 DESC NULLS FIRST' in unaliased_q.sql


def test_custom_type_array_paths_and_cast_bug_33() -> None:
    q_in = compile_stmt(
        pg.select(_TaskInstance).where(_TaskInstance.state.in_any(["queued", "running"]))
    )
    assert "ANY(CAST($1 AS task_state[]))" in q_in.sql

    q_ne = compile_stmt(pg.select(_TaskInstance).where(_TaskInstance.state.ne_all(["failed"])))
    assert "ALL(CAST($1 AS task_state[]))" in q_ne.sql

    q_ins = compile_stmt(
        pg.insert_many(_TaskInstance, [_TaskInstance(dag_id="d1", state="queued")])
    )
    assert "CAST($2 AS task_state[])" in q_ins.sql

    cast_expr = pg.cast(_TaskInstance.dag_id, "task_state")
    assert cast_expr._pg_type == "task_state"
    q_cast = compile_stmt(pg.select(_TaskInstance).columns(cast_expr.alias("s")))
    assert 'CAST("dag_id" AS task_state)' in q_cast.sql
