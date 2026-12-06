from datetime import date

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
        pg.compile(
            pg.update(Guest)
            .set(peanut_points="not-an-int")  # ty: ignore[invalid-argument-type]
            .where(Guest.guest_id == 1)
        )
