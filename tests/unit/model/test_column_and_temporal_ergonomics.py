from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.query import compile_statement as compile_stmt

pytestmark = pytest.mark.unit


class AccessTuple(Table):
    access_tuple_id: Col[int] = pg.pk(default=pg.identity())
    subject_user: Col[str]
    target_object: Annotated[Col[str], "meta"]
    _private_helper: int = 42
    __dunder__: Col[str] = pg.col(default="x")


class Booking(Table):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    start_date: Col[date]
    end_date: Col[date]
    run_after: Col[datetime] = pg.col(default=pg.now())
    created_at: Col[datetime] = pg.col(default=pg.now())


def test_leading_underscore_columns_rejected_and_private_attrs_ignored() -> None:
    assert "subject_user" in AccessTuple.__pg_columns__
    assert "target_object" in AccessTuple.__pg_columns__
    assert "_private_helper" not in AccessTuple.__pg_columns__
    assert "_col_subject_user" in AccessTuple.__slots__
    row = AccessTuple(subject_user="user:anne", target_object="doc:1")
    assert row.subject_user == "user:anne"
    assert row.target_object == "doc:1"
    with pytest.raises(pg.SchemaLintError, match="lowercase snake_case"):

        class BadLeadingUnderscore(Table):
            bad_leading_underscore_id: Col[int] = pg.pk()
            _user: Annotated[Col[str], "meta"]


def test_column_alias_projection_on_table_and_table_alias() -> None:
    aliased = Booking.start_date.alias("start")
    assert isinstance(aliased, pg.Expr)
    q = compile_stmt(pg.select(Booking).columns(aliased))
    assert "start_date AS start" in q.sql

    b = Booking.alias("b")
    q2 = compile_stmt(pg.select(b).columns(b.start_date.alias("start")))
    assert "b.start_date AS start" in q2.sql


def test_temporal_arithmetic_type_promotion() -> None:
    days = Booking.end_date - Booking.start_date
    assert days._pg_type == "int4"
    cost = days * 25
    assert cost._pg_type == "int4"

    next_week = Booking.start_date + 7
    assert next_week._pg_type == "date"
    prev_day = Booking.start_date - 1
    assert prev_day._pg_type == "date"

    elapsed = Booking.run_after - Booking.created_at
    assert elapsed._pg_type == "interval"
    assert (Booking.end_date - date(2026, 1, 1))._pg_type == "int4"
    assert (Booking.run_after - datetime(2026, 1, 1, tzinfo=UTC))._pg_type == "interval"
    assert (pg.func("coalesce", Booking.start_date, Booking.end_date) + 1)._pg_type is None
    assert (Booking.start_date + pg.lit("x"))._pg_type == "date"  # type: ignore[arg-type]  # ty: ignore[unsupported-operator]
    assert (Booking.run_after + pg.lit("x"))._pg_type == "timestamptz"  # type: ignore[arg-type]  # ty: ignore[unsupported-operator]
    later = Booking.run_after + timedelta(hours=1)
    assert later._pg_type == "timestamptz"
    earlier = Booking.run_after - timedelta(minutes=5)
    assert earlier._pg_type == "timestamptz"


def test_now_serves_as_column_default_and_scalar_expr() -> None:
    assert Booking.run_after.default_sql == "now()"
    now_expr = pg.now()
    assert isinstance(now_expr, pg.Expr)
    assert now_expr._pg_type == "timestamptz"
    q = compile_stmt(pg.select(Booking).where(Booking.run_after <= now_expr))
    assert "run_after <= now()" in q.sql
