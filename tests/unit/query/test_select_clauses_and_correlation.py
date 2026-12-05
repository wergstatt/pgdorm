import pytest

import pgdorm as pg
from pgdorm.query import compile_statement as compile_stmt
from tests.test_support.dorm import Dormitory, Guest, Room

pytestmark = pytest.mark.unit


def test_select_distinct_and_distinct_on() -> None:
    q1 = pg.compile(pg.select(Dormitory).columns(Dormitory.city).distinct())
    assert q1.sql == "SELECT DISTINCT city\nFROM core.dormitory"

    q2 = pg.compile(
        pg.select(Dormitory)
        .columns(Dormitory.city, Dormitory.dormitory_id)
        .distinct(Dormitory.city)
        .order_by(Dormitory.city.asc(), Dormitory.dormitory_id.desc())
    )
    assert q2.sql == (
        "SELECT DISTINCT ON (city) city, dormitory_id\n"
        "FROM core.dormitory\n"
        "ORDER BY city ASC, dormitory_id DESC"
    )

    q3 = pg.compile(pg.select(Dormitory).distinct(Dormitory.city, Dormitory.dormitory_id + 1))
    assert q3.sql.startswith("SELECT DISTINCT ON (city, dormitory_id + $1) ")


def test_correlated_exists_qualifies_columns_and_selects_1() -> None:
    q = compile_stmt(
        pg.select(Room).where(
            pg.exists(pg.select(Dormitory).where(Dormitory.dormitory_id == Room.dormitory_id))
        )
    )
    expected = (
        "EXISTS (\n"
        "  SELECT 1\n"
        "  FROM core.dormitory\n"
        "  WHERE dormitory.dormitory_id = room.dormitory_id\n"
        ")"
    )
    assert expected in q.sql


def test_group_by_reuses_select_param_slots() -> None:
    member = Guest.first_name.concat(" ").concat(Guest.last_name).alias("member")
    q = compile_stmt(pg.select(Guest).columns(member).group_by(member))
    assert q.sql.count("$1") == 2
    assert "$2" not in q.sql


def test_window_order_by_expr_and_nulls_first() -> None:
    total = pg.sum(Guest.peanut_points).alias("total")
    rk = pg.rank().over(order_by=[total.desc(nulls_first=True)]).alias("rk")
    q = compile_stmt(
        pg.select(Guest)
        .columns(Guest.guest_id, total, rk)
        .group_by(Guest.guest_id)
        .order_by(Guest.peanut_points.asc(nulls_first=True))
    )
    assert "OVER (ORDER BY sum(peanut_points) DESC NULLS FIRST)" in q.sql
    assert "ORDER BY peanut_points ASC NULLS FIRST" in q.sql

    unaliased_q = compile_stmt(
        pg.select(Guest).order_by((Guest.peanut_points + 1).desc(nulls_first=True))
    )
    assert "ORDER BY peanut_points + $1 DESC NULLS FIRST" in unaliased_q.sql
