from datetime import date
from uuid import UUID

import pytest

import pgdorm as pg
from tests.test_support.dorm import Booking, Guest


def test_range_col_contains_scalar_and_range() -> None:
    q_scalar = pg.select(Booking).where(Booking.stay.contains(date(2026, 6, 15)))
    compiled_scalar = pg.compile(q_scalar)
    assert "stay @> $1" in compiled_scalar.sql

    q_range = pg.select(Booking).where(
        Booking.stay.contains(pg.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 10)))
    )
    compiled_range = pg.compile(q_range)
    assert "stay @> $1" in compiled_range.sql


def test_ffi_bind_errors_include_table_column_and_row_index() -> None:
    with pytest.raises(TypeError, match=r"guest\.peanut_points"):
        pg.compile(
            pg.insert(Guest).values(
                {
                    "email": "a@herd.org",
                    "first_name": "A",
                    "last_name": "Herd",
                    "peanut_points": "not-an-int",
                },
                by_name=True,
            )
        )

    with pytest.raises(TypeError, match=r"guest\.peanut_points \(row 1\)"):
        pg.compile(
            pg.insert_many(
                Guest,
                [
                    {
                        "email": "a@herd.org",
                        "first_name": "A",
                        "last_name": "Herd",
                        "peanut_points": 1,
                    },
                    {
                        "email": "b@herd.org",
                        "first_name": "B",
                        "last_name": "Herd",
                        "peanut_points": "bad-row",
                    },
                ],
                by_name=True,
            )
        )

    with pytest.raises(TypeError, match=r"guest\.peanut_points"):
        pg.compile(pg.update(Guest).set(peanut_points="not-an-int").where(Guest.guest_id == 1))


def test_uuid_string_coercion_and_error_types() -> None:
    u1_str = "0195a6c2-7d3e-7000-8000-000000000001"
    u2_str = "0195a6c2-7d3e-7000-8000-000000000002"
    u1 = UUID(u1_str)
    u2 = UUID(u2_str)

    # Scalar UUID string matches UUID object binding identically.
    q_uuid = pg.compile(pg.select(Guest).where(Guest.public_id == u1))
    q_str = pg.compile(
        pg.select(Guest).where(Guest.public_id == u1_str)  # ty: ignore[invalid-argument-type]
    )
    assert q_str.sql == q_uuid.sql
    assert q_str.params == (u1,)

    # Array / in_any binding inherits UUID string coercion cleanly.
    q_any = pg.compile(
        pg.select(Guest).where(
            Guest.public_id.in_any([u1_str, u2])  # ty: ignore[invalid-argument-type]
        )
    )
    assert "public_id = ANY($1)" in q_any.sql
    assert q_any.params == ([u1, u2],)

    # Direct uuid[] parameter array coercion.
    expr_cls = pg._pgdorm.RustExpr
    arr_expr = expr_cls.param([u1_str, u2_str], "uuid[]")
    assert u1_str in arr_expr.to_ddl_sql()
    assert u2_str in arr_expr.to_ddl_sql()

    # Invalid UUID string raises ValueError with clear message.
    with pytest.raises(ValueError, match=r'invalid UUID string "not-a-uuid"'):
        pg.compile(
            pg.select(Guest).where(
                Guest.public_id == "not-a-uuid"  # ty: ignore[invalid-argument-type]
            )
        )

    # Non-UUID/non-str raises TypeError naming actual Python type instead of AttributeError.
    with pytest.raises(
        TypeError, match=r"expected uuid\.UUID or UUID str for pg_type 'uuid', got int"
    ):
        pg.compile(
            pg.select(Guest).where(Guest.public_id == 42)  # ty: ignore[invalid-argument-type]
        )

    # Object with non-16-byte .bytes attribute still raises TypeError.
    class _BadBytes:
        bytes = b"short"

    with pytest.raises(TypeError, match=r"UUID\.bytes must be 16 bytes"):
        expr_cls.param(_BadBytes(), "uuid")  # ty: ignore[invalid-argument-type]


def test_rust_expr_unary_negation() -> None:
    expr_cls = pg._pgdorm.RustExpr
    col = expr_cls.column("peanut_points")
    assert expr_cls.neg(col).to_ddl_sql() == "-peanut_points"
    assert expr_cls.neg(expr_cls.neg(col)).to_ddl_sql() == "-(-peanut_points)"
    added = expr_cls.binary(col, "+", expr_cls.column("guest_id"))
    assert expr_cls.neg(added).to_ddl_sql() == "-(peanut_points + guest_id)"
