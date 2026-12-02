from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.model._arith import resolve_arith_pg_types
from pgdorm.model._meta import is_column_annotation
from pgdorm.query import compile_statement as compile_stmt

pytestmark = pytest.mark.unit


class _TupleRow(Table, strict_pk=False):
    tuple_row_id: Col[int] = pg.pk(default=pg.identity())
    _user: Col[str]
    _object: Annotated[Col[str], "meta"]
    _private_helper: int = 42


class _Booking(Table, strict_pk=False):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    start_date: Col[date]
    end_date: Col[date]
    run_after: Col[datetime] = pg.col(default=pg.now())
    created_at: Col[datetime] = pg.col(default=pg.now())


def test_leading_underscore_columns_bug_42() -> None:
    assert not is_column_annotation("__dunder__", Col[str])
    assert "_user" in _TupleRow.__pg_columns__
    assert "_object" in _TupleRow.__pg_columns__
    assert "_private_helper" not in _TupleRow.__pg_columns__
    assert "_col__user" in _TupleRow.__slots__
    assert "_col__object" in _TupleRow.__slots__
    row = _TupleRow(_user="user:anne", _object="doc:1")
    assert row._user == "user:anne"
    assert row._object == "doc:1"


def test_col_alias_bug_5() -> None:
    aliased = _Booking.start_date.alias("start")
    assert isinstance(aliased, pg.Expr)
    q = compile_stmt(pg.select(_Booking).columns(aliased))
    assert '"start_date" AS "start"' in q.sql

    b = _Booking.alias("b")
    q2 = compile_stmt(pg.select(b).columns(b.start_date.alias("start")))
    assert '"b"."start_date" AS "start"' in q2.sql


def test_temporal_arithmetic_promotion_bug_6() -> None:
    days = _Booking.end_date - _Booking.start_date
    assert days._pg_type == "int4"
    cost = days * 25
    assert cost._pg_type == "int4"

    next_week = _Booking.start_date + 7
    assert next_week._pg_type == "date"
    prev_day = _Booking.start_date - 1
    assert prev_day._pg_type == "date"

    elapsed = _Booking.run_after - _Booking.created_at
    assert elapsed._pg_type == "interval"
    assert (_Booking.end_date - date(2026, 1, 1))._pg_type == "int4"
    assert (_Booking.run_after - datetime(2026, 1, 1, tzinfo=UTC))._pg_type == "interval"
    assert resolve_arith_pg_types(None, "+", 1) == (None, None)
    assert resolve_arith_pg_types("date", "*", 2) == ("date", None)
    assert resolve_arith_pg_types("timestamptz", "*", 2) == ("timestamptz", None)
    later = _Booking.run_after + timedelta(hours=1)
    assert later._pg_type == "timestamptz"
    earlier = _Booking.run_after - timedelta(minutes=5)
    assert earlier._pg_type == "timestamptz"


def test_pg_now_dual_default_and_expr_bug_21() -> None:
    assert _Booking.run_after.default_sql == "now()"
    now_expr = pg.now()
    assert isinstance(now_expr, pg.Expr)
    assert now_expr._pg_type == "timestamptz"
    q = compile_stmt(pg.select(_Booking).where(_Booking.run_after <= now_expr))
    assert '"run_after" <= now()' in q.sql
