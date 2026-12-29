"""Live-PG and typing tests for integer true division (/), floor division (//), and modulo (%)."""

from decimal import Decimal
from typing import assert_type

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB, make_factory
from tests.test_support.dorm import Guest, Room


@pytest.mark.unit
def test_int_truediv_static_and_runtime_pg_type() -> None:
    q_col_lit = Guest.peanut_points / 200
    q_lit_col = 7 / Guest.peanut_points
    q_col_col = Guest.peanut_points / Guest.guest_id
    q_i2_i4 = Room.floor / Room.max_weight_kg
    q_i8_i2 = Room.room_id / Room.floor

    assert_type(q_col_lit, pgd.Expr[Decimal])
    assert_type(q_lit_col, pgd.Expr[Decimal])
    assert_type(q_col_col, pgd.Expr[Decimal])
    assert_type(q_i2_i4, pgd.Expr[Decimal])
    assert_type(q_i8_i2, pgd.Expr[Decimal])

    assert q_col_lit._pg_type == "numeric"
    assert q_lit_col._pg_type == "numeric"
    assert q_col_col._pg_type == "numeric"
    assert q_i2_i4._pg_type == "numeric"

    compiled = pgd.compile(
        pgd.select(Guest).columns(
            (Guest.peanut_points / 200).alias("a"),
            (7 / Guest.peanut_points).alias("b"),
        )
    )
    assert "cast(peanut_points AS NUMERIC) / $1 AS a" in compiled.sql
    assert "cast($2 AS NUMERIC) / peanut_points AS b" in compiled.sql


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_int_truediv_floordiv_mod_parity_with_python(dorm_db: TestDB) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [
            {"first_name": "RowA", "peanut_points": 7},
            {"first_name": "RowB", "peanut_points": 13},
            {"first_name": "RowC", "peanut_points": 200},
        ],
    )

    # 1. Exact fraction preservation in SELECT and WHERE (`7 / 200 = 0.035`, `700 / 200 = 3.5`)
    rate_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            Guest.first_name,
            Guest.peanut_points / 200,
            Guest.peanut_points * 100 / 200,
        )
        .where(Guest.peanut_points / 200 > 0)
        .order_by(Guest.first_name.asc())
    )
    assert rate_rows == [
        ("RowA", Decimal("0.035"), Decimal("3.5")),
        ("RowB", Decimal("0.065"), Decimal("6.5")),
        ("RowC", Decimal(1), Decimal(100)),
    ]

    # 2. Positive & negative parity with Python for /, //, % across smallint, int4, bigint
    #    in both directions (`col / 7`, `7 / col`, `-7 / col`, `col / -7`).
    cases = [
        (7, 200),
        (-7, 200),
        (7, -200),
        (-7, -200),
        (13, 4),
        (-13, 4),
        (13, -4),
        (-13, -4),
    ]
    for pg_t in ("int2", "int4", "int8"):
        for lhs_val, rhs_val in cases:
            lhs = pgd.lit(lhs_val, pg_t)
            rhs = pgd.lit(rhs_val, pg_t)
            row = await dorm_db.one(
                pgd.select_expr(
                    lhs / rhs,
                    lhs // rhs,
                    lhs % rhs,
                    lhs / 7,
                    7 / rhs,
                    lhs // 7,
                    7 // rhs,
                    lhs % 7,
                    7 % rhs,
                )
            )
            truediv_v, floordiv_v, mod_v, l_div_7, c7_div_r, l_fd_7, c7_fd_r, l_m_7, c7_m_r = row
            assert isinstance(truediv_v, Decimal)
            assert abs(truediv_v - (Decimal(lhs_val) / Decimal(rhs_val))) < Decimal("1e-12")
            assert floordiv_v == lhs_val // rhs_val
            assert mod_v == lhs_val % rhs_val

            assert isinstance(l_div_7, Decimal)
            assert abs(l_div_7 - (Decimal(lhs_val) / Decimal(7))) < Decimal("1e-12")
            assert isinstance(c7_div_r, Decimal)
            assert abs(c7_div_r - (Decimal(7) / Decimal(rhs_val))) < Decimal("1e-12")
            assert l_fd_7 == lhs_val // 7
            assert c7_fd_r == 7 // rhs_val
            assert l_m_7 == lhs_val % 7
            assert c7_m_r == 7 % rhs_val

    # 3. Real table columns (int2 / int4 / int8) in both directions
    room_factory = make_factory(Room)
    await room_factory.create_many(
        dorm_db,
        [{"floor": 7, "max_weight_kg": 2000, "max_guests": 4}],
    )
    r_row = await dorm_db.one(
        pgd.select(Room).columns(
            Room.floor / Room.max_weight_kg,
            Room.floor * 100 / Room.max_weight_kg,
            7 / Room.max_guests,
            Room.room_id / 2,
        )
    )
    assert r_row[0] == Decimal("0.0035")
    assert r_row[1] == Decimal("0.35")
    assert r_row[2] == Decimal("1.75")
    assert isinstance(r_row[3], Decimal)
