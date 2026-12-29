"""Live-PG and unit tests for TypeDecorator binding across aliases, CTEs, laterals, and funcs."""

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.model_fixtures import DecoratedArrayItem, LevelEnum, Money


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_type_decorator_binding_across_table_alias_cte_lateral_and_funcs(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(DecoratedArrayItem)
    await pg_db.insert_many(
        [
            DecoratedArrayItem(
                email="Ada@Herd.ORG",
                price=Money(cents=500),
                parts=[Money(cents=100), Money(cents=400)],
                levels=[LevelEnum.LOW, LevelEnum.HIGH],
                opt_email=None,
            ),
            DecoratedArrayItem(
                email="Grace@Herd.ORG",
                price=Money(cents=900),
                parts=[Money(cents=300), Money(cents=600)],
                levels=[LevelEnum.MED],
                opt_email="GraceAlt@Herd.ORG",
            ),
        ]
    )

    # 1. Direct table comparison
    assert (
        len(
            await pg_db.all(
                pgd.select(DecoratedArrayItem).where(DecoratedArrayItem.email == "ADA@HERD.ORG")
            )
        )
        == 1
    )
    assert (
        len(
            await pg_db.all(
                pgd.select(DecoratedArrayItem).where(DecoratedArrayItem.price == Money(cents=500))
            )
        )
        == 1
    )

    # 2. Table alias comparison
    tbl_alias = DecoratedArrayItem.alias("d_alias")
    assert (
        len(
            await pg_db.all(
                pgd.select(tbl_alias).where(
                    (tbl_alias.email == "ADA@HERD.ORG") & (tbl_alias.price == Money(cents=500))
                )
            )
        )
        == 1
    )

    # 3. CTE comparisons via c.col(...), c[Col], in_any([...]), and aliased CTE columns
    c = pgd.cte(
        "c_items",
        pgd.select(DecoratedArrayItem).columns(
            DecoratedArrayItem.decorated_array_item_id,
            DecoratedArrayItem.email,
            DecoratedArrayItem.price,
            DecoratedArrayItem.email.alias("k"),
            DecoratedArrayItem.price.alias("p"),
        ),
    )
    for pred in (
        c.col("email") == "ADA@HERD.ORG",
        c[DecoratedArrayItem.email] == "ADA@HERD.ORG",
        c[DecoratedArrayItem.email].in_any(["ADA@HERD.ORG"]),
        c.col("k") == "ADA@HERD.ORG",
        c.col("price") == Money(cents=500),
        c[DecoratedArrayItem.price] == Money(cents=500),
        c[DecoratedArrayItem.price].in_any([Money(cents=500)]),
        c.col("p") == Money(cents=500),
    ):
        rows = await pg_db.all(pgd.select(c).columns(c[DecoratedArrayItem.email]).where(pred))
        assert rows == [("ada@herd.org",)]

    # 4. Recursive CTE comparison
    rc_base = pgd.select(DecoratedArrayItem).columns(
        DecoratedArrayItem.decorated_array_item_id,
        DecoratedArrayItem.email,
        DecoratedArrayItem.price,
    )
    rc = pgd.recursive_cte(
        "rc_items",
        rc_base,
        lambda ref: (
            pgd.select(ref)
            .columns(ref.col("decorated_array_item_id"), ref.col("email"), ref.col("price"))
            .where(ref.col("decorated_array_item_id") < 0)
        ),
    )
    rc_rows = await pg_db.all(
        pgd.select(rc)
        .columns(rc.col("email"), rc.col("price"))
        .where((rc.col("email") == "ADA@HERD.ORG") & (rc.col("price") == Money(cents=500)))
    )
    assert rc_rows == [("ada@herd.org", Money(cents=500))]

    # 5. Lateral subquery comparison
    lat = pgd.lateral(
        pgd.select(DecoratedArrayItem)
        .columns(DecoratedArrayItem.email, DecoratedArrayItem.price)
        .where(DecoratedArrayItem.decorated_array_item_id == tbl_alias.decorated_array_item_id),
        alias="lat_item",
    )
    lat_rows = await pg_db.all(
        pgd.select(tbl_alias)
        .join_lateral(lat)
        .columns(lat.col("email"), lat.col("price"))
        .where((lat.col("email") == "ADA@HERD.ORG") & (lat.col("price") == Money(cents=500)))
    )
    assert lat_rows == [("ada@herd.org", Money(cents=500))]

    # 6. array_get(1), [1], and array_slice(1, 1) with element/array TypeDecorator
    for arr_pred in (
        DecoratedArrayItem.parts.array_get(1) == Money(cents=100),
        DecoratedArrayItem.parts[1] == Money(cents=100),
        DecoratedArrayItem.parts.array_get(1).in_any([Money(cents=100)]),
        DecoratedArrayItem.parts.array_slice(1, 1) == [Money(cents=100)],
    ):
        found = await pg_db.all(
            pgd.select(DecoratedArrayItem).columns(DecoratedArrayItem.email).where(arr_pred)
        )
        assert found == [("ada@herd.org",)]

    # 7. coalesce, nullif, greatest, least, case bind both fallback and comparison RHS
    for fn_pred in (
        pgd.fn.coalesce(DecoratedArrayItem.opt_email, "FALLBACK@HERD.ORG") == "FALLBACK@HERD.ORG",
        pgd.fn.coalesce(DecoratedArrayItem.email, "ZZ@HERD.ORG") == "ADA@HERD.ORG",
        pgd.fn.nullif(DecoratedArrayItem.email, "NOPE@HERD.ORG") == "ADA@HERD.ORG",
        pgd.fn.greatest(DecoratedArrayItem.price, Money(cents=100)) == Money(cents=500),
        pgd.fn.least(DecoratedArrayItem.price, Money(cents=900)) == Money(cents=500),
        pgd.case(
            (DecoratedArrayItem.decorated_array_item_id > 0, DecoratedArrayItem.price),
            else_=Money(cents=0),
        )
        == Money(cents=500),
    ):
        found = await pg_db.all(
            pgd.select(DecoratedArrayItem).columns(DecoratedArrayItem.email).where(fn_pred)
        )
        assert found == [("ada@herd.org",)]

    # 8. Aliased conditional expressions also hydrate through source_col on read
    hydrated = await pg_db.one(
        pgd.select(DecoratedArrayItem)
        .columns(
            pgd.fn.coalesce(DecoratedArrayItem.opt_email, "FALLBACK@HERD.ORG").alias("eff_email"),
            pgd.fn.greatest(DecoratedArrayItem.price, Money(cents=100)).alias("eff_price"),
        )
        .where(DecoratedArrayItem.email == "ADA@HERD.ORG")
    )
    assert hydrated == ("fallback@herd.org", Money(cents=500))
