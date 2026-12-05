"""Unit tests for Rust `RustExpr.to_ddl_sql()` compilation and `model` expr helpers."""

from datetime import UTC, datetime

import pytest

import pgdorm as pg
from pgdorm.model import (
    cast,
    coalesce,
    extract,
    func,
    greatest,
    least,
    lit,
    nullif,
    tuple_,
)
from tests.test_support.dorm import DoorEvent, Dormitory, SecurityShift


@pytest.mark.unit
def test_rust_expr_to_ddl_sql_compiles_unqualified_predicates_and_literals() -> None:
    assert (DoorEvent.door_event_id >= 0)._rust.to_ddl_sql() == "door_event_id >= 0"
    assert (
        (DoorEvent.door_event_id >= 0) & SecurityShift.closed_at.is_null()
    )._rust.to_ddl_sql() == "(door_event_id >= 0) AND (closed_at IS NULL)"
    assert (DoorEvent.badge_code == "o'hare")._rust.to_ddl_sql() == "badge_code = 'o''hare'"
    assert DoorEvent.granted.is_false()._rust.to_ddl_sql() == "granted IS FALSE"
    assert (
        DoorEvent.badge_code.in_any(["open", "closed"])._rust.to_ddl_sql()
        == "badge_code = ANY (ARRAY['open', 'closed']::TEXT[])"
    )
    assert func("lower", DoorEvent.badge_code)._rust.to_ddl_sql() == "lower(badge_code)"
    assert (
        coalesce(SecurityShift.closed_at, lit(datetime(2025, 1, 1, tzinfo=UTC)))._rust.to_ddl_sql()
        == "coalesce(closed_at, '2025-01-01 00:00:00+00'::timestamptz)"
    )
    assert (
        extract(pg.enums.ExtractField.YEAR, Dormitory.opened_on)._rust.to_ddl_sql()
        == "extract(YEAR FROM opened_on)"
    )
    assert cast(DoorEvent.door_event_id, "text")._rust.to_ddl_sql() == "cast(door_event_id AS TEXT)"
    assert greatest(DoorEvent.door_event_id, 0)._rust.to_ddl_sql() == "greatest(door_event_id, 0)"
    assert least(DoorEvent.door_event_id, 10)._rust.to_ddl_sql() == "least(door_event_id, 10)"
    assert nullif(DoorEvent.badge_code, "")._rust.to_ddl_sql() == "nullif(badge_code, '')"
    assert (
        tuple_(DoorEvent.door_event_id, DoorEvent.badge_code)._rust.to_ddl_sql()
        == "(door_event_id, badge_code)"
    )


@pytest.mark.unit
def test_rust_expr_to_ddl_sql_rejects_non_ddl_constructs() -> None:
    with pytest.raises(ValueError, match="parameter slots"):
        (DoorEvent.door_event_id >= pg.param("min_retries", int))._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="EXCLUDED"):
        (pg.excluded(DoorEvent.door_event_id) >= 0)._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="window and aggregate"):
        pg.row_number().over(order_by=[DoorEvent.door_event_id.asc()])._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="NUL bytes"):
        (DoorEvent.badge_code == "bad\x00value")._rust.to_ddl_sql()
