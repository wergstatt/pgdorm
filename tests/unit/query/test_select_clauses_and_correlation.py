from datetime import date

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.query import compile_statement as compile_stmt

pytestmark = pytest.mark.unit


class Metric(Table, schema="public"):
    metric_id: Col[int] = pg.pk()
    kind: Col[str]
    score: Col[int]
    day: Col[date]


class Dag(Table, schema="public"):
    dag_id: Col[str] = pg.pk()
    is_paused: Col[bool]


class TaskInstance(Table, schema="public"):
    task_instance_id: Col[int] = pg.pk(default=pg.identity())
    dag_id: Col[str]


class ClubMember(Table, schema="public"):
    club_member_id: Col[int] = pg.pk(default=pg.identity())
    firstname: Col[str]
    surname: Col[str]
    slots: Col[int]


def test_select_distinct_and_distinct_on() -> None:
    q1 = pg.compile(pg.select(Metric).columns(Metric.kind).distinct())
    assert q1.sql == "SELECT DISTINCT kind\nFROM public.metric"

    q2 = pg.compile(
        pg.select(Metric)
        .columns(Metric.kind, Metric.score)
        .distinct(Metric.kind)
        .order_by(Metric.kind.asc(), Metric.score.desc())
    )
    assert q2.sql == (
        "SELECT DISTINCT ON (kind) kind, score\nFROM public.metric\nORDER BY kind ASC, score DESC"
    )

    q3 = pg.compile(pg.select(Metric).distinct(Metric.kind, Metric.score + 1))
    assert q3.sql.startswith("SELECT DISTINCT ON (kind, score + $1) ")


def test_correlated_exists_qualifies_columns_and_selects_1() -> None:
    q = compile_stmt(
        pg.select(TaskInstance).where(
            pg.exists(pg.select(Dag).where(Dag.dag_id == TaskInstance.dag_id))
        )
    )
    expected = (
        "EXISTS (\n  SELECT 1\n  FROM public.dag\n  WHERE dag.dag_id = task_instance.dag_id\n)"
    )
    assert expected in q.sql


def test_group_by_reuses_select_param_slots() -> None:
    member = ClubMember.firstname.concat(" ").concat(ClubMember.surname).alias("member")
    q = compile_stmt(pg.select(ClubMember).columns(member).group_by(member))
    assert q.sql.count("$1") == 2
    assert "$2" not in q.sql


def test_window_order_by_expr_and_nulls_first() -> None:
    total = pg.sum(ClubMember.slots).alias("total")
    rk = pg.rank().over(order_by=[total.desc(nulls_first=True)]).alias("rk")
    q = compile_stmt(
        pg.select(ClubMember)
        .columns(ClubMember.club_member_id, total, rk)
        .group_by(ClubMember.club_member_id)
        .order_by(ClubMember.slots.asc(nulls_first=True))
    )
    assert "OVER (ORDER BY sum(slots) DESC NULLS FIRST)" in q.sql
    assert "ORDER BY slots ASC NULLS FIRST" in q.sql

    unaliased_q = compile_stmt(
        pg.select(ClubMember).order_by((ClubMember.slots + 1).desc(nulls_first=True))
    )
    assert "ORDER BY slots + $1 DESC NULLS FIRST" in unaliased_q.sql
