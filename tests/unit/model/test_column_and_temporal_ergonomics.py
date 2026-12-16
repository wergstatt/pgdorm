from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.model import resolve_pg_type
from pgdorm.query import compile_statement as compile_stmt
from tests.test_support.dorm import Booking, DoorEvent, Dormitory, Guest, Payment, Region

pytestmark = pytest.mark.unit


def test_leading_underscore_columns_rejected_and_private_attrs_ignored() -> None:
    assert "first_name" in Guest.__pg_columns__
    assert "last_name" in Guest.__pg_columns__
    assert "_col_first_name" in Guest.__slots__
    row = Guest(email="anne@dorm.pt", first_name="Anne", last_name="Herd")
    assert row.first_name == "Anne"
    assert row.last_name == "Herd"
    with pytest.raises(pg.SchemaLintError, match="lowercase snake_case"):

        class BadLeadingUnderscore(Table, schema="public"):
            bad_leading_underscore_id: Col[int] = pg.pk()
            _private_helper: int = 42
            __dunder__: Col[str] = pg.col(default="x")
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


def test_bare_bool_col_in_boolean_expressions() -> None:
    cases = (
        (DoorEvent.granted & (DoorEvent.dormitory_id == 1), "granted AND dormitory_id = $1"),
        ((DoorEvent.dormitory_id == 1) & DoorEvent.granted, "dormitory_id = $1 AND granted"),
        (DoorEvent.granted | (DoorEvent.dormitory_id == 1), "granted OR dormitory_id = $1"),
        ((DoorEvent.dormitory_id == 1) | DoorEvent.granted, "dormitory_id = $1 OR granted"),
        (DoorEvent.granted & DoorEvent.granted, "granted AND granted"),
        (DoorEvent.granted | DoorEvent.granted, "granted OR granted"),
        (~DoorEvent.granted, "NOT (granted)"),
        (pg.and_(DoorEvent.granted), "granted"),
        (pg.and_(DoorEvent.granted, DoorEvent.dormitory_id == 1), "granted AND dormitory_id = $1"),
        (pg.or_(DoorEvent.granted, DoorEvent.dormitory_id == 1), "granted OR dormitory_id = $1"),
    )
    for pred, expected_sql in cases:
        compiled = compile_stmt(pg.select(DoorEvent).where(pred))
        assert expected_sql in compiled.sql

    q_guests = compile_stmt(
        pg.select(Guest).where(
            Guest.reinforced_floor & Guest.extra_peanuts | ~Guest.marketing_opt_in
        )
    )
    assert "reinforced_floor AND extra_peanuts OR NOT (marketing_opt_in)" in q_guests.sql

    q_filter = compile_stmt(pg.select(DoorEvent).columns(pg.count().filter(DoorEvent.granted)))
    assert "FILTER (WHERE granted)" in q_filter.sql


def test_range_contains_scalar_binds_element_type_and_positional_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d_start = date(2026, 3, 1)
    d_end = date(2026, 3, 5)
    assert pg.Range(d_start, d_end) == pg.Range(lower=d_start, upper=d_end)
    assert pg.Range(d_start, d_end, lower_inc=False, upper_inc=True) == pg.Range(
        lower=d_start, upper=d_end, lower_inc=False, upper_inc=True
    )
    assert pg.Range(empty=True).empty is True
    with pytest.raises(TypeError):
        pg.Range(d_start, d_end, False)  # ty: ignore[too-many-positional-arguments]

    q_scalar = pg.compile(pg.select(Booking).where(Booking.stay.contains(d_start)))
    assert "stay @> $1" in q_scalar.sql
    assert q_scalar.param_types == ("DATE",)
    assert Booking.stay.contains(d_start)._rust.to_ddl_sql() == "stay @> '2026-03-01'::date"

    q_range = pg.compile(pg.select(Booking).where(Booking.stay.contains(pg.Range(d_start, d_end))))
    assert q_range.param_types == ("DATERANGE",)

    # Scalar range element must bypass any TypeDecorator attached to the Range column itself.
    class _RangeOnlyDecorator(pg.TypeDecorator[pg.Range[date], pg.Range[date]]):
        impl = "daterange"

        def process_bind_param(self, value: pg.Range[date]) -> pg.Range[date]:
            raise AssertionError(f"Range decorator must not run for scalar element {value!r}")

    monkeypatch.setattr(Booking.stay, "type_decorator", _RangeOnlyDecorator())
    q_bypass = pg.compile(pg.select(Booking).where(Booking.stay.contains(d_start)))
    assert q_bypass.param_types == ("DATE",)

    # numrange and tsrange scalar element binding
    num_resolved = resolve_pg_type(Col[pg.Range[Decimal]], col_origin=Col)
    num_col: Col[pg.Range[Decimal]] = Col(
        name="bounds",
        resolved=num_resolved,
        owner=Region,
        spec=pg.col(),
    )
    assert num_col.contains(Decimal("12.50"))._rust.to_ddl_sql() == "bounds @> 12.50"

    ts_col: Col[pg.Range[pg.Timestamp]] = Col(
        name="active_span",
        resolved=resolve_pg_type(Col[pg.Range[pg.Timestamp]], col_origin=Col),
        owner=Region,
        spec=pg.col(),
    )
    assert (
        ts_col.contains(datetime(2026, 3, 1, 9, 30))._rust.to_ddl_sql()
        == "active_span @> '2026-03-01 09:30:00'::timestamp"
    )
    assert num_resolved.pg_type == "numrange"


def test_lit_none_emits_untyped_sql_null_literal() -> None:
    null_lit = pg.lit(None)
    assert null_lit._is_null_lit is True
    assert null_lit._pg_type is None
    assert null_lit._rust.to_ddl_sql() == "NULL"

    q_sel = pg.compile(pg.select(Guest).columns(Guest.guest_id, pg.lit(None)))
    assert "SELECT guest_id, NULL" in q_sel.sql
    assert q_sel.param_types == ()

    q_ins = pg.compile(
        pg.insert(Guest).from_select(
            pg.select(Guest).columns(Guest.email, Guest.first_name, Guest.last_name, pg.lit(None)),
            columns=(Guest.email, Guest.first_name, Guest.last_name, Guest.phone),
        )
    )
    assert "NULL" in q_ins.sql
    assert q_ins.param_types == ()

    q_coalesce = pg.compile(pg.select(Guest).columns(pg.coalesce(Guest.phone, pg.lit(None))))
    assert "coalesce(phone, NULL)" in q_coalesce.sql
    assert q_coalesce.param_types == ()

    q_case = pg.compile(
        pg.select(Guest).columns(pg.case((Guest.guest_id == 1, Guest.guest_id), else_=pg.lit(None)))
    )
    assert "ELSE NULL" in q_case.sql

    # Explicit pg_type still binds a typed NULL parameter; == None comparisons remain forbidden.
    typed_null = pg.lit(None, pg_type="text")
    assert typed_null._is_null_lit is True
    assert typed_null._pg_type == "text"
    q_typed = pg.compile(pg.select(Guest).columns(typed_null))
    assert q_typed.param_types == ("TEXT",)
    with pytest.raises(TypeError, match="is_null"):
        _ = Guest.phone == pg.lit(None)


def test_missing_attr_in_any_dx_hints_and_string_fk_rejection() -> None:
    hint = r"Did you mean '\.in_any\(\)'\? \(pgdorm emits '= ANY\(\$1\)' for constant SQL shape\)"
    for target in (Guest.email, Guest.guest_id == 1):
        for bad_attr in ("in_", "is_in"):
            with pytest.raises(AttributeError, match=hint):
                getattr(target, bad_attr)
        missing_attr = "no_such_method"
        with pytest.raises(AttributeError, match="no_such_method") as exc_info:
            getattr(target, missing_attr)
        assert "in_any" not in str(exc_info.value)

    for bad_call in (
        lambda: pg.fk(
            "core.region",  # ty: ignore[invalid-argument-type]
            on_delete=pg.enums.OnDelete.RESTRICT,
        ),
        lambda: pg.partition_key(
            "core.region",  # ty: ignore[invalid-argument-type]
            on_delete=pg.enums.OnDelete.RESTRICT,
        ),
    ):
        with pytest.raises(
            pg.SchemaLintError,
            match=r"string foreign-key targets are forbidden.*pg\.self_fk\(.*bridge table",
        ):
            bad_call()
