from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.staging.schema import Product, ProductDropStage, ProductStage
from tests.test_support.dorm import Guest, Species, StageGuestFeed
from tests.test_support.factories import seed_full_dorm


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


async def test_merge_by_name_live_stage_unnest_select_and_schema_evolution(pg_db: TestDB) -> None:
    class CatalogItem(pg.Table, schema="public"):
        catalog_item_id: pg.Col[int] = pg.pk(default=pg.identity())
        sku: pg.Col[str] = pg.col(unique=True)
        name: pg.Col[str] = pg.col()
        price: pg.Col[Decimal] = pg.col()
        category: pg.Col[str | None] = pg.col(default=None)

    class StageCatalogItem(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
        sku: pg.Col[str] = pg.col()
        name: pg.Col[str] = pg.col()
        price: pg.Col[Decimal] = pg.col()
        category: pg.Col[str | None] = pg.col(default=None)

    await pg_db.create_all(CatalogItem)
    await pg_db.execute(
        pg.insert(CatalogItem).values(
            CatalogItem(sku="C1", name="Original", price=Decimal("10.00"), category="alpha")
        )
    )

    # 1. Stage + MERGE by_name=True in 1 RTT (new optional `category` auto-propagates!)
    merge_stmt = (
        pg.merge(CatalogItem)
        .using(StageCatalogItem)
        .on(CatalogItem.sku)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), CatalogItem.sku, CatalogItem.category)
    )
    async with pg_db.trace() as tr, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageCatalogItem,
            [
                StageCatalogItem(sku="C1", name="Updated", price=Decimal("12.00"), category="beta"),
                StageCatalogItem(sku="C2", name="Added", price=Decimal("25.00"), category="gamma"),
            ],
            index_on=(StageCatalogItem.sku,),
            analyze=True,
        )
        h_res = pipe.add(merge_stmt)

    assert tr.rtts == 1
    assert sorted(h_res.all()) == [("INSERT", "C2", "gamma"), ("UPDATE", "C1", "beta")]

    # 2. Inline UNNEST using_rows(...) + by_name=True in 1 RTT
    async with pg_db.trace() as tr_rows:
        res_rows = await pg_db.all(
            pg.merge(CatalogItem)
            .using_rows(
                [
                    CatalogItem(
                        sku="C2", name="Added v2", price=Decimal("30.00"), category="delta"
                    ),
                    CatalogItem(sku="C3", name="Third", price=Decimal("5.00"), category=None),
                ]
            )
            .on(CatalogItem.sku)
            .when_matched_update(by_name=True)
            .when_not_matched_insert(by_name=True)
            .returning(pg.merge_action(), CatalogItem.sku, CatalogItem.price)
        )
    assert tr_rows.rtts == 1
    assert res_rows == [("UPDATE", "C2", Decimal("30.00")), ("INSERT", "C3", Decimal("5.00"))]

    # 3. Select projection with computed .alias(...) + by_name=True in 1 RTT
    sub = (
        pg.select(CatalogItem)
        .columns(
            CatalogItem.sku,
            CatalogItem.name,
            (CatalogItem.price + Decimal("1.00")).alias("price"),
        )
        .where(CatalogItem.sku == "C3")
    )
    async with pg_db.trace() as tr_sel:
        res_sel = await pg_db.all(
            pg.merge(CatalogItem)
            .using(sub)
            .on(CatalogItem.sku)
            .when_matched_update(by_name=True)
            .returning(pg.merge_action(), CatalogItem.sku, CatalogItem.price)
        )
    assert tr_sel.rtts == 1
    assert res_sel == [("UPDATE", "C3", Decimal("6.00"))]

    final = await pg_db.all(pg.select(CatalogItem).order_by(CatalogItem.sku.asc()))
    assert [(r.sku, r.name, r.price, r.category) for r in final] == [
        ("C1", "Updated", Decimal("12.00"), "beta"),
        ("C2", "Added v2", Decimal("30.00"), "delta"),
        ("C3", "Third", Decimal("6.00"), None),
    ]


async def test_nightly_guest_feed_merges_through_a_dropped_temp_stage(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)
    feed = [
        StageGuestFeed(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari",
            species_type_id=Species.SAVANNA,
            country="BW",
        ),
        StageGuestFeed(
            email="zuri@serengeti.org",
            first_name="Zuri",
            last_name="Serengeti",
            species_type_id=Species.SAVANNA,
        ),
    ]
    merge = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name)
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), Guest.email)
    )
    async with (
        dorm_db.trace() as tr,
        dorm_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(StageGuestFeed, feed, index_on=(StageGuestFeed.email,))
        actions = pipe.add(merge)
    assert tr.rtts == 1
    assert sorted(actions.all()) == [
        ("INSERT", "zuri@serengeti.org"),
        ("UPDATE", "jumbo@savanna.org"),
    ]
