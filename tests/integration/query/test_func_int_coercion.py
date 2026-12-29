"""Live-PG and unit tests for int4 integer argument binding in pgd.func()."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.model import to_ddl_sql
from pgdorm.testing import TestDB, make_factory
from tests.test_support.dorm import Guest


@pytest.mark.unit
def test_func_plain_integer_arg_binds_int4_and_overflow_binds_int8() -> None:
    c_small = pgd.compile(pgd.select(Guest).columns(pgd.func("left", Guest.first_name, 3)))
    assert c_small.param_types == ("INTEGER",)

    c_min = pgd.compile(pgd.select_expr(pgd.func("abs", -(2**31))))
    assert c_min.param_types == ("INTEGER",)

    c_max = pgd.compile(pgd.select_expr(pgd.func("abs", 2**31 - 1)))
    assert c_max.param_types == ("INTEGER",)

    c_big = pgd.compile(pgd.select_expr(pgd.func("to_hex", 2**31)))
    assert c_big.param_types == ("BIGINT",)

    c_neg_big = pgd.compile(pgd.select_expr(pgd.func("abs", -(2**31) - 1)))
    assert c_neg_big.param_types == ("BIGINT",)

    # Named integer arguments also bind as int4 when in range.
    c_named = pgd.compile(pgd.select_expr(pgd.func("make_interval", named={"days": 3})))
    assert c_named.param_types == ("INTEGER",)

    # Booleans are NOT treated as integers.
    c_bool = pgd.compile(pgd.select_expr(pgd.func("current_schemas", False)))
    assert c_bool.param_types == ("BOOLEAN",)

    # Inline DDL SQL is unchanged (plain integer literal text, no spurious casts).
    assert to_ddl_sql(pgd.func("left", Guest.first_name, 3).node) == "left(first_name, 3)"
    assert to_ddl_sql(pgd.func("substr", Guest.first_name, 1, 5).node) == (
        "substr(first_name, 1, 5)"
    )


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_func_plain_integers_across_pg_functions_and_bigint_limits(
    dorm_db: TestDB,
) -> None:
    await make_factory(Guest).create_many(dorm_db, [{"first_name": "ele-phant-dorm"}])

    row = await dorm_db.one(
        pgd.select(Guest).columns(
            pgd.func("split_part", Guest.first_name, "-", 2, returns=str),
            pgd.func("left", Guest.first_name, 3, returns=str),
            pgd.func("repeat", "ab", 3, returns=str),
            pgd.func("lpad", "7", 4, "0", returns=str),
            pgd.func("substr", Guest.first_name, 5, 5, returns=str),
            pgd.func("chr", 65, returns=str),
            pgd.func("make_date", 2026, 3, 15, returns=date),
            pgd.func("width_bucket", 5, 0, 10, 5, returns=int),
            pgd.func("to_hex", 255, returns=str),
            # Function that only accepts bigint (PostgreSQL widens int4 -> bigint automatically)
            pgd.func("factorial", 5, returns=Decimal),
            # Explicit int8 literal disambiguates overloaded bigint/numeric functions
            pgd.func("pg_size_pretty", pgd.lit(1048576, "int8"), returns=str),
            # Values above int4 range bind as bigint automatically
            pgd.func("to_hex", 2**31, returns=str),
            pgd.func("pg_size_pretty", 3_000_000_000, returns=str),
            # Named integer argument
            pgd.func("make_interval", named={"days": 3}, returns=timedelta),
        )
    )
    assert row == (
        "phant",
        "ele",
        "ababab",
        "0007",
        "phant",
        "A",
        date(2026, 3, 15),
        3,
        "ff",
        Decimal(120),
        "1024 kB",
        "80000000",
        "2861 MB",
        timedelta(days=3),
    )

    # Window function ntile(n) with plain integer works cleanly too.
    bucket = await dorm_db.scalar(
        pgd.select(Guest).columns(
            pgd.func("ntile", 4, returns=int).over(order_by=Guest.guest_id.asc())
        )
    )
    assert bucket == 1
