from uuid import UUID

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Guest

_G_BAD = {"email": "a@herd.org", "first_name": "A", "last_name": "Herd", "peanut_points": "bad"}
_G_OK = {"email": "a@herd.org", "first_name": "A", "last_name": "Herd", "peanut_points": 1}


@pytest.mark.parametrize(
    ("match", "stmt"),
    [
        (r"guest\.peanut_points", pgd.insert(Guest).values(_G_BAD, by_name=True)),
        (
            r"guest\.peanut_points \(row 1\)",
            pgd.insert(Guest).values([_G_OK, _G_BAD], by_name=True),
        ),
        (
            r"guest\.peanut_points",
            pgd.update(Guest).set(peanut_points="x").where(Guest.guest_id == 1),
        ),
    ],
)
def test_ffi_bind_errors_include_table_column_and_row_index(match: str, stmt: object) -> None:
    with pytest.raises(TypeError, match=match):
        pgd.compile(stmt)  # ty: ignore[invalid-argument-type]


def test_uuid_string_coercion_and_error_types() -> None:
    u1_str = "0195a6c2-7d3e-7000-8000-000000000001"
    u2_str = "0195a6c2-7d3e-7000-8000-000000000002"
    u1 = UUID(u1_str)
    u2 = UUID(u2_str)

    # Scalar UUID string matches UUID object binding identically.
    q_uuid = pgd.compile(pgd.select(Guest).where(Guest.public_id == u1))
    q_str = pgd.compile(
        pgd.select(Guest).where(Guest.public_id == u1_str)  # ty: ignore[invalid-argument-type]
    )
    assert q_str.sql == q_uuid.sql
    assert q_str.params == (u1,)

    # Array / in_any binding inherits UUID string coercion cleanly.
    q_any = pgd.compile(
        pgd.select(Guest).where(
            Guest.public_id.in_any([u1_str, u2])  # ty: ignore[invalid-argument-type]
        )
    )
    assert "public_id = ANY($1)" in q_any.sql
    assert q_any.params == ([u1, u2],)

    # Direct uuid[] parameter array coercion.
    arr_expr = pgd.lit([u1_str, u2_str], "uuid[]")
    assert u1_str in arr_expr.to_ddl_sql()
    assert u2_str in arr_expr.to_ddl_sql()

    class _BadBytes:
        bytes = b"short"

    for exc, match, bad_val in (
        (ValueError, r'invalid UUID string "not-a-uuid"', "not-a-uuid"),
        (TypeError, r"expected uuid\.UUID or UUID str for pg_type 'uuid', got int", 42),
        (TypeError, r"UUID|uuid", _BadBytes()),
    ):
        with pytest.raises(exc, match=match):
            pgd.compile(pgd.select(Guest).where(Guest.public_id == bad_val))  # ty: ignore[invalid-argument-type]


def test_expr_unary_negation() -> None:
    col = Guest.peanut_points
    neg_col = -col
    assert neg_col.to_ddl_sql() == "-peanut_points"
    assert (-neg_col).to_ddl_sql() == "-(-peanut_points)"
    added = col + Guest.guest_id
    assert (-added).to_ddl_sql() == "-(peanut_points + guest_id)"
