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
