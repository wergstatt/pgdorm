from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.staging.schema import Product, ProductDropStage, ProductStage


async def test_pg_temp_delete_rows_zero_catalog_churn_and_1rtt_merge(
    pg_db: TestDB, pg_info: PgContainerInfo, pg_snapshot: Any
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("ON COMMIT DELETE ROWS requires direct/session pooling")
    await pg_db.create_all(Product)

    merge_stmt = (
        pg.merge(Product)
        .using(ProductStage)
        .on(Product.sku)
        .when_matched_update(name=ProductStage.name, price=ProductStage.price)
        .when_not_matched_insert(
            sku=ProductStage.sku,
            name=ProductStage.name,
            price=ProductStage.price,
        )
        .returning(
            pg.merge_action(),
            Product.sku,
            pg.old(Product.price),
            pg.new(Product.price),
        )
        .tag("staging.upsert_products")
    )

    # Wave 1 (cold connection): BEGIN + CREATE TEMP TABLE + UNNEST + CREATE INDEX + ANALYZE +
    # MERGE ... RETURNING + COMMIT -> ALL in 1 SINGLE RTT!
    async with pg_db.trace() as cold, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            ProductStage,
            [
                ProductStage(sku="SKU-1", name="Widget", price=Decimal("10.00")),
                ProductStage(sku="SKU-2", name="Gadget", price=Decimal("25.00")),
            ],
            index_on=(ProductStage.sku,),
            analyze=True,
        )
        h_wave1 = pipe.add(merge_stmt)

    assert cold.rtts == 1
    # BEGIN + CREATE TEMP + UNNEST + CREATE IDX + ANALYZE + MERGE + COMMIT
    assert cold.statement_count == 7
    assert h_wave1.all() == pg_snapshot(name="merge_wave1_inserts")

    # Wave 2 (warm connection): `ProductStage` is already initialized on this connection, so
    # CREATE TEMP TABLE and CREATE INDEX are SKIPPED (zero pg_attribute catalog churn!),
    # while PG 18 `MERGE ... RETURNING merge_action(), OLD.price, NEW.price` returns exact deltas!
    async with pg_db.trace() as warm, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            ProductStage,
            [
                ProductStage(sku="SKU-1", name="Widget Pro", price=Decimal("14.50")),
                ProductStage(sku="SKU-3", name="Sprocket", price=Decimal("7.25")),
            ],
            index_on=(ProductStage.sku,),
            analyze=True,
        )
        h_wave2 = pipe.add(merge_stmt)

    assert warm.rtts == 1
    assert warm.statement_count == 5  # BEGIN + UNNEST + ANALYZE + MERGE + COMMIT (0 DDL!)
    assert not any("CREATE TEMP TABLE" in s.sql for s in warm.statements)
    assert h_wave2.all() == pg_snapshot(name="merge_wave2_upsert_deltas")
    assert warm == pg_snapshot(name="merge_warm_1rtt_trace")

    # Verify `ON COMMIT DELETE ROWS` emptied the temp table after commit
    async with pg_db.transaction() as tx:
        leftover = await tx.all(pg.select(ProductStage))
        assert leftover == []

    all_products = await pg_db.all(pg.select(Product).order_by(Product.sku.asc()))
    assert all_products == pg_snapshot(name="final_products")


async def test_pg_temp_on_commit_drop_and_readme(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Product)

    merge_drop = (
        pg.merge(Product)
        .using(ProductDropStage)
        .on(Product.sku)
        .when_matched_delete()
        .when_not_matched_insert(
            sku=ProductDropStage.sku,
            name=ProductDropStage.name,
            price=ProductDropStage.price,
        )
        .returning(pg.merge_action(), Product.sku)
        .tag("staging.drop_stage_merge")
    )

    async with pg_db.transaction() as tx:
        await tx.stage(
            ProductDropStage,
            [ProductDropStage(sku="DROP-1", name="Ephemeral", price=Decimal("1.00"))],
            index_on=(ProductDropStage.sku,),
            analyze=True,
        )
        res = await tx.all(merge_drop)
        assert res == [("INSERT", "DROP-1")]

    # After COMMIT, `ON COMMIT DROP` temp table is completely gone from pg_temp!
    exists = await pg_db.all(
        pg.select(pgm.PgTables)
        .columns(pgm.PgTables.tablename)
        .where(
            pgm.PgTables.schemaname.like("pg_temp_%")
            & (pgm.PgTables.tablename == "stage_product_drop")
        )
    )
    assert exists == []

    # Generate/check scenario README + SVG ERD on PG 18
    if pg_info.major_version == 18:
        merge_doc_stmt = (
            pg.merge(Product)
            .using(ProductStage)
            .on(Product.sku)
            .when_matched_update(name=ProductStage.name, price=ProductStage.price)
            .when_not_matched_insert(
                sku=ProductStage.sku,
                name=ProductStage.name,
                price=ProductStage.price,
            )
            .returning(
                pg.merge_action(),
                Product.sku,
                pg.old(Product.price),
                pg.new(Product.price),
            )
            .tag("staging.upsert_products")
        )
        compiled_merge = pg_db._compile(merge_doc_stmt)
        q_sku = pg.select(Product).where(Product.sku == "DROP-1").tag("staging.product_by_sku")
        plan_sku = await pg_db.explain(q_sku, disable_seqscan=True)
        plan_sku.assert_no_seq_scan()
        plan_sku.assert_uses_index("product_sku_key")

        readme_md, schema_svg = render_scenario_readme(
            title="Staging `pg_temp` Tables & PostgreSQL 18 `MERGE ... RETURNING`",
            overview=(
                "Demonstrates zero-catalog-churn `pg_temp` tables (`ON COMMIT DELETE ROWS` "
                "reused per physical connection with skipped DDL on warm calls), `ON COMMIT DROP`, "
                "dynamic staging indexes + `ANALYZE`, and 1-RTT fused `stage` + PG 18 "
                "`MERGE ... RETURNING merge_action(), OLD.*, NEW.*`."
            ),
            tables=[Product, ProductStage],
            records=[
                SpecRecord(
                    test_name="upsert_products (1-RTT warm stage + MERGE + COMMIT)",
                    sql=compiled_merge.sql,
                    rtts=1,
                    plan_summary="Merge on product (using pg_temp.stage_product + product_sku_key)",
                ),
                SpecRecord(
                    test_name="product_by_sku",
                    sql=plan_sku.sql,
                    rtts=1,
                    plan_summary=plan_sku.summary(),
                ),
            ],
            test_file="test_staging.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_merge_when_not_matched_do_nothing(pg_db: TestDB) -> None:
    await pg_db.create_all(Product)
    await pg_db.execute(
        pg.insert(Product).values(Product(sku="EXIST-1", name="Original", price=Decimal("10.00")))
    )

    async with pg_db.pipeline() as pipe:
        pipe.stage(
            ProductDropStage,
            [
                ProductDropStage(sku="EXIST-1", name="Updated", price=Decimal("15.00")),
                ProductDropStage(sku="SKIP-NEW", name="Ignored", price=Decimal("99.00")),
            ],
        )
        h_merge = pipe.add(
            pg.merge(Product)
            .using(ProductDropStage)
            .on((Product.sku, ProductDropStage.sku))
            .when_matched_update(name=ProductDropStage.name, price=ProductDropStage.price)
            .when_not_matched_do_nothing()
            .returning(pg.merge_action(), Product.sku)
        )

    assert h_merge.all() == [("UPDATE", "EXIST-1")]
    rows = await pg_db.all(pg.select(Product).order_by(Product.sku.asc()))
    assert [(r.sku, r.name, r.price) for r in rows] == [("EXIST-1", "Updated", Decimal("15.00"))]


async def test_merge_using_unnest_rows_and_select_subquery(pg_db: TestDB) -> None:
    await pg_db.create_all(Product)
    await pg_db.execute(
        pg.insert(Product).values(Product(sku="P1", name="Old", price=Decimal("10.00")))
    )

    # Zero-staging-table 1-RTT MERGE directly from UNNEST rows!
    async with pg_db.trace() as tr_unnest:
        actions = await pg_db.all(
            pg.merge(Product)
            .using_rows(
                [
                    Product(sku="P1", name="New P1", price=Decimal("12.50")),
                    Product(sku="P2", name="New P2", price=Decimal("20.00")),
                ]
            )
            .on(Product.sku)
            .when_matched_update(name=Product.name, price=Product.price)
            .when_not_matched_insert(sku=Product.sku, name=Product.name, price=Product.price)
            .returning(pg.merge_action(), Product.sku)
        )
    assert tr_unnest.rtts == 1
    assert actions == [("UPDATE", "P1"), ("INSERT", "P2")]

    # MERGE USING a typed SELECT subquery (e.g. adjusting prices in 1 RTT)
    sub = pg.select(Product).where(Product.sku == "P2")
    async with pg_db.trace() as tr_sel:
        sel_actions = await pg_db.all(
            pg.merge(Product)
            .using(sub)
            .on(Product.sku)
            .when_matched_delete()
            .returning(pg.merge_action(), Product.sku)
        )
    assert tr_sel.rtts == 1
    assert sel_actions == [("DELETE", "P2")]
    remaining = await pg_db.all(pg.select(Product))
    assert [(r.sku, r.name, r.price) for r in remaining] == [("P1", "New P1", Decimal("12.50"))]
