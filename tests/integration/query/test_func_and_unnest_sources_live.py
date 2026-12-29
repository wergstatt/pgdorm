"""Live PostgreSQL tests for `select_from_func(...)` and `unnest(...)` sources."""

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB


async def test_select_from_func_with_ordinality_projects_ord_in_select_cte_and_lateral(
    pg_db: TestDB,
) -> None:
    """`select_from_func(..., with_ordinality=True)` projects `ord` and validates col names."""
    src = pgd.select_from_func(
        pgd.func("unnest", pgd.lit(["alpha", "beta", "gamma"], pg_type=list[str])),
        alias="u",
        columns=[("val", str)],
        with_ordinality=True,
    )
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Unknown column 'no_such'.*valid columns: val, ord"
    ):
        src.col("no_such")
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Unknown column 'ordinality'.*valid columns: val, ord"
    ):
        src.col("ordinality")

    # 1. Direct SELECT projects (val, ord)
    assert await pg_db.all(src) == [("alpha", 1), ("beta", 2), ("gamma", 3)]

    # 2. CTE wrapping retains both val and ord
    c = pgd.cte("items", src)
    cte_rows = await pg_db.all(
        pgd.with_(
            c,
            query=pgd.select(c)
            .columns(c.col("val", str), c.col("ord", int))
            .order_by(c.col("ord", int).asc()),
        )
    )
    assert cte_rows == [("alpha", 1), ("beta", 2), ("gamma", 3)]

    # 3. Scalar SRF without columns= + with_ordinality=True projects (alias, ord)
    gs = pgd.select_from_func(
        pgd.func(
            "generate_series",
            pgd.lit(10, pg_type=pgd.types.Int4),
            pgd.lit(12, pg_type=pgd.types.Int4),
        ),
        alias="g",
        with_ordinality=True,
    )
    assert await pg_db.all(gs) == [(10, 1), (11, 2), (12, 3)]

    # 4. pgd.unnest behaves identically for ord and unknown column rejection
    u = pgd.unnest(val=["alpha", "beta"], with_ordinality=True)
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Unknown column 'ordinality'.*valid columns: val, ord"
    ):
        u.col("ordinality")
    assert await pg_db.all(pgd.select(u)) == [("alpha", 1), ("beta", 2)]


async def test_unnest_empty_all_null_leading_null_decorator_and_extension_live(
    pg_db: TestDB,
) -> None:
    """Typed unnest() handles empty, all-NULL, leading-NULL, TypeDecorator, and extension types."""
    from datetime import date
    from decimal import Decimal
    from typing import Annotated

    from tests.test_support.dorm import Guest, LoyaltyTierType, SpeciesType

    reg = pgd.Registry(SpeciesType, LoyaltyTierType, Guest, extensions=(pgd.Extension("citext"),))
    await pg_db.create_all(reg)
    g1 = await pg_db.one(
        pgd.insert(
            Guest(
                email="ada@dorm.pt",
                first_name="Ada",
                last_name="Lovelace",
                birth_date=date(2000, 1, 2),
                peanut_points=42,
            )
        ).returning(Guest)
    )

    # 1. Empty batch joined against BIGINT & TEXT columns returns 0 rows cleanly (no 42883 error)
    u_empty = pgd.unnest(guest_id=(Guest.guest_id, []), email=(Guest.email, []))
    res_empty = await pg_db.all(
        pgd.select(Guest)
        .join(
            u_empty,
            on=(Guest.guest_id == u_empty[Guest.guest_id]) & (Guest.email == u_empty[Guest.email]),
        )
        .columns(Guest.guest_id)
    )
    assert res_empty == []

    # 2. All-NULL batch with explicit column types works for int8, date, numeric, and text
    u_nulls = pgd.unnest(
        gid=(Guest.guest_id, [None, None]),
        bd=(Guest.birth_date, [None, None]),
        amt=(Decimal, [None, None]),
    )
    assert await pg_db.all(pgd.select(u_nulls)) == [(None, None, None, 1), (None, None, None, 2)]

    # 3. Leading None with non-None later value infers correctly and joins cleanly
    u_lead = pgd.unnest(gid=[None, g1.guest_id])
    matched_lead = await pg_db.all(
        pgd.select(Guest)
        .join(u_lead, on=Guest.guest_id == u_lead.col("gid", int))
        .columns(Guest.guest_id)
    )
    assert matched_lead == [(g1.guest_id,)]

    # 4. TypeDecorator (LowerEmail on Guest.email) normalizes uppercase input values
    u_dec = pgd.unnest(email=(Guest.email, ["  ADA@DORM.PT  ", None]))
    matched_dec = await pg_db.all(
        pgd.select(Guest).join(u_dec, on=Guest.email == u_dec[Guest.email]).columns(Guest.email)
    )
    assert matched_dec == [("ada@dorm.pt",)]

    # 5. Extension type (citext) works for empty, all-NULL, and populated batches
    citext_t = Annotated[str, pgd.types.CustomType(pg_type="citext")]
    u_ci_empty = pgd.unnest(tag=(citext_t, []))
    assert await pg_db.all(pgd.select(u_ci_empty)) == []
    u_ci_vals = pgd.unnest(tag=(citext_t, [None, "Hello"]))
    assert await pg_db.all(
        pgd.select(u_ci_vals)
        .columns(u_ci_vals.col("ord", int))
        .where(u_ci_vals.col("tag", str) == pgd.cast(pgd.lit("hello"), citext_t))
    ) == [(2,)]
