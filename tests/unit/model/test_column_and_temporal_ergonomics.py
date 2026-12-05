from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.query import compile_statement as compile_stmt
from tests.test_support.dorm import Dormitory, Payment

pytestmark = pytest.mark.unit


class AccessTuple(Table, schema="public"):
    access_tuple_id: Col[int] = pg.pk(default=pg.identity())
    subject_user: Col[str]
    target_object: Annotated[Col[str], "meta"]
    _private_helper: int = 42
    __dunder__: Col[str] = pg.col(default="x")


def test_leading_underscore_columns_rejected_and_private_attrs_ignored() -> None:
    assert "subject_user" in AccessTuple.__pg_columns__
    assert "target_object" in AccessTuple.__pg_columns__
    assert "_private_helper" not in AccessTuple.__pg_columns__
    assert "_col_subject_user" in AccessTuple.__slots__
    row = AccessTuple(subject_user="user:anne", target_object="doc:1")
    assert row.subject_user == "user:anne"
    assert row.target_object == "doc:1"
    with pytest.raises(pg.SchemaLintError, match="lowercase snake_case"):

        class BadLeadingUnderscore(Table, schema="public"):
            bad_leading_underscore_id: Col[int] = pg.pk()
            _user: Annotated[Col[str], "meta"]


def test_column_alias_projection_on_table_and_table_alias() -> None:
    aliased = Dormitory.opened_on.alias("start")
    assert isinstance(aliased, pg.Expr)
    q = compile_stmt(pg.select(Dormitory).columns(aliased))
    assert "opened_on AS start" in q.sql

    d = Dormitory.alias("d")
    q2 = compile_stmt(pg.select(d).columns(d.opened_on.alias("start")))
    assert "d.opened_on AS start" in q2.sql


def test_temporal_arithmetic_type_promotion() -> None:
    days = Dormitory.opened_on - Dormitory.opened_on
    assert days._pg_type == "int4"
    cost = days * 25
    assert cost._pg_type == "int4"

    next_week = Dormitory.opened_on + 7
    assert next_week._pg_type == "date"
    prev_day = Dormitory.opened_on - 1
    assert prev_day._pg_type == "date"

    elapsed = Payment.paid_at - Payment.paid_at
    assert elapsed._pg_type == "interval"
    assert (Dormitory.opened_on - date(2026, 1, 1))._pg_type == "int4"
    assert (Payment.paid_at - datetime(2026, 1, 1, tzinfo=UTC))._pg_type == "interval"
    assert (pg.func("coalesce", Dormitory.opened_on, Dormitory.opened_on) + 1)._pg_type is None
    assert (Dormitory.opened_on + pg.lit("x"))._pg_type == "date"  # ty: ignore[unsupported-operator]
    assert (Payment.paid_at + pg.lit("x"))._pg_type == "timestamptz"  # ty: ignore[unsupported-operator]
    later = Payment.paid_at + timedelta(hours=1)
    assert later._pg_type == "timestamptz"
    earlier = Payment.paid_at - timedelta(minutes=5)
    assert earlier._pg_type == "timestamptz"


def test_now_serves_as_column_default_and_scalar_expr() -> None:
    assert Payment.paid_at.default_sql == "now()"
    now_expr = pg.now()
    assert isinstance(now_expr, pg.Expr)
    assert now_expr._pg_type == "timestamptz"
    q = compile_stmt(pg.select(Payment).where(Payment.paid_at <= now_expr))
    assert "paid_at <= now()" in q.sql
