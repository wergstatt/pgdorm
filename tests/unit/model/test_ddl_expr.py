"""Unit tests for Rust `RustExpr.to_ddl_sql()` compilation and `model` expr helpers."""

from datetime import UTC, datetime

import pytest

import pgdorm as pgd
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
from tests.test_support.dorm import DoorEvent, Dormitory, Guest, Room, SecurityShift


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
        extract(pgd.enums.ExtractField.YEAR, Dormitory.opened_on)._rust.to_ddl_sql()
        == "extract(YEAR FROM opened_on)"
    )
    assert cast(DoorEvent.door_event_id, str)._rust.to_ddl_sql() == "cast(door_event_id AS TEXT)"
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
        (DoorEvent.door_event_id >= pgd.param("min_retries", int))._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="EXCLUDED"):
        (pgd.excluded(DoorEvent.door_event_id) >= 0)._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="window and aggregate"):
        pgd.row_number().over(order_by=[DoorEvent.door_event_id.asc()])._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="NUL bytes"):
        (DoorEvent.badge_code == "bad\x00value")._rust.to_ddl_sql()


@pytest.mark.unit
def test_schema_constraints_and_policies_retain_typed_rust_expr_asts() -> None:
    rust_expr_cls = pgd._pgdorm.RustExpr
    chk = pgd.Check(Room.max_weight_kg > 0)
    assert isinstance(chk.expr, rust_expr_cls)
    assert chk.expr.to_ddl_sql() == chk.expr_sql

    gen_expr = pgd.Generated(Guest.full_name, Guest.first_name)
    assert isinstance(gen_expr.expr, rust_expr_cls)
    assert gen_expr.expr.to_ddl_sql() == gen_expr.expr_sql

    gen_fn = pgd.Generated(Guest.full_name, pgd.func("upper", Guest.first_name, returns=str))
    assert isinstance(gen_fn.expr, rust_expr_cls)
    assert gen_fn.expr.to_ddl_sql() == gen_fn.expr_sql

    ex_with_where = pgd.Exclude((Room.number, "="), where=Room.max_weight_kg > 100)
    assert isinstance(ex_with_where.where_expr, rust_expr_cls)
    assert ex_with_where.where_expr.to_ddl_sql() == ex_with_where.where_sql

    ex_plain = pgd.Exclude((Room.number, "="))
    assert ex_plain.where_expr is None

    pol_both = pgd.Policy(
        "room_guard",
        using=Room.max_weight_kg > 0,
        with_check=Room.max_weight_kg <= 10_000,
    )
    assert isinstance(pol_both.using_expr, rust_expr_cls)
    assert isinstance(pol_both.with_check_expr, rust_expr_cls)
    assert pol_both.using_expr.to_policy_sql() == pol_both.using_sql
    assert pol_both.with_check_expr.to_policy_sql() == pol_both.with_check_sql

    pol_using_only = pgd.Policy(
        "room_read", cmd=pgd.enums.PolicyCmd.SELECT, using=Room.max_weight_kg > 0
    )
    assert isinstance(pol_using_only.using_expr, rust_expr_cls)
    assert pol_using_only.with_check_expr is None

    assert Guest.full_name.generated is not None
    assert isinstance(Guest.full_name.generated.expr, rust_expr_cls)
    assert Guest.full_name.generated.expr.to_ddl_sql() == Guest.full_name.generated.expr_sql

    room_checks_with_ast = [c for c in Room.__pg_resolved_checks__ if c.expr is not None]
    assert room_checks_with_ast
    for resolved_chk in room_checks_with_ast:
        assert resolved_chk.expr is not None
        assert resolved_chk.expr.to_ddl_sql() == resolved_chk.expr_sql
