from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.crud.schema import Account, Post


async def test_insert_and_select_binary_roundtrip(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(Account, Post)
    assert pg_db.server_version_num >= 180_000

    alice = await pg_db.one(
        pg.insert(Account)
        .values(
            Account(
                external_id=uuid4(),
                email="alice@example.com",
                display_name="Alice",
                tags=["rust", "postgres"],
                balance=Decimal("1234.56"),
                bio=None,
            )
        )
        .returning(Account)
    )
    assert alice == pg_snapshot
    # Verify true C-level __slots__ (zero per-instance __dict__) and hashable Col descriptors
    assert not hasattr(alice, "__dict__")
    assert len({Account.account_id, Account.email}) == 2

    fetched = await pg_db.one_or_none(
        pg.select(Account).where((Account.email == "alice@example.com") & Account.bio.is_null())
    )
    assert fetched == alice

    # Single-shape null-safe comparisons (`IS [NOT] DISTINCT FROM`) + 3-state `pg.UNSET` patch
    bob = await pg_db.one(
        pg.insert(Account)
        .values(
            Account(
                external_id=uuid4(),
                email="bob@example.com",
                display_name="Bob",
                bio="Builder",
            )
        )
        .returning(Account)
    )
    assert (await pg_db.all(pg.select(Account).where(Account.bio.is_not_distinct_from(None)))) == [
        alice
    ]
    assert (
        await pg_db.all(pg.select(Account).where(Account.bio.is_not_distinct_from("Builder")))
    ) == [bob]
    assert (await pg_db.all(pg.select(Account).where(Account.bio.is_distinct_from(None)))) == [bob]

    # Pool-scoped dry-run compile injects the active schema automatically
    compiled = pg_db.compile(pg.select(Account).where(Account.bio.is_not_distinct_from(None)))
    assert f"{pg_db.schema}.account" in compiled.sql
    assert compiled.cacheable is True

    patched = await pg_db.one(
        pg.update(Account)
        .set(display_name=pg.UNSET, bio=None, balance=Decimal("0.00"))
        .where(Account.account_id == bob.account_id)
        .returning(Account)
    )
    assert patched.display_name == "Bob"  # UNSET left untouched
    assert patched.bio is None  # None explicitly cleared to SQL NULL
    assert patched.balance == Decimal("0.00")  # falsy zero explicitly written

    # Explicit full-table DML opt-in works end-to-end
    deleted_all = await pg_db.execute(
        pg.delete(Account).allow_full_table(reason="clear isolated test schema")
    )
    assert deleted_all == 2


async def test_bulk_unnest_insert_in_any_update_and_delete(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(Account, Post)

    alice = await pg_db.one(
        pg.insert(Account)
        .values(Account(external_id=uuid4(), email="a@example.com", display_name="Alice"))
        .returning(Account)
    )

    # Bulk insert via PostgreSQL `UNNEST(...) WITH ORDINALITY` (1 fixed SQL & ordered RETURNING!)
    created = await pg_db.all(
        pg.insert_many(
            Post,
            [
                Post(author_account_id=alice.account_id, title="Intro", published=True, views=10),
                Post(author_account_id=alice.account_id, title="Draft", published=False, views=0),
                Post(
                    author_account_id=alice.account_id,
                    title="Pipelining",
                    published=True,
                    views=250,
                ),
                Post(author_account_id=alice.account_id, title="PG18", published=True, views=95),
            ],
        )
        .returning(Post)
        .tag("quickstart.bulk_insert_posts")
    )
    assert created == pg_snapshot(name="created_posts")

    # Filter with `= ANY($1::int8[])` (never variable-length `IN (...)`)
    selected = await pg_db.all(
        pg.select(Post)
        .where(Post.post_id.in_any([created[0].post_id, created[2].post_id]))
        .order_by(Post.views.desc())
        .tag("quickstart.posts_by_ids")
    )
    assert selected == pg_snapshot(name="selected_posts")

    # UPDATE ... RETURNING
    updated = await pg_db.one(
        pg.update(Post)
        .set(published=True, views=42)
        .where(Post.post_id == created[1].post_id)
        .returning(Post)
        .tag("quickstart.publish_draft")
    )
    assert updated == pg_snapshot(name="updated_post")

    # DELETE ... RETURNING
    deleted = await pg_db.one(
        pg.delete(Post)
        .where(Post.post_id == created[0].post_id)
        .returning(Post)
        .tag("quickstart.delete_post")
    )
    assert deleted == pg_snapshot(name="deleted_post")
    remaining = await pg_db.all(pg.select(Post).order_by(Post.post_id.asc()))
    assert [p.post_id for p in remaining] == [2, 3, 4]


@pytest.mark.pool_mode("direct")
async def test_single_rtt_pipeline_and_warm_prepared_cache(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(Account, Post)

    alice = await pg_db.one(
        pg.insert(Account)
        .values(Account(external_id=uuid4(), email="pipe@example.com", display_name="Piper"))
        .returning(Account)
    )
    await pg_db.all(
        pg.insert_many(
            Post,
            [
                Post(author_account_id=alice.account_id, title="One", published=True, views=100),
                Post(author_account_id=alice.account_id, title="Two", published=True, views=200),
            ],
        ).returning(Post)
    )

    # Cold pipeline: 2 separate statements flushed in ONE PostgreSQL network round-trip!
    async with pg_db.trace() as cold, pg_db.pipeline() as pipe:
        user_h = pipe.add(
            pg.select(Account)
            .where(Account.account_id == alice.account_id)
            .tag("quickstart.get_user")
        )
        posts_h = pipe.add(
            pg.select(Post)
            .where(Post.author_account_id == alice.account_id)
            .order_by(Post.views.desc())
            .tag("quickstart.posts_by_author")
        )

    assert user_h.one() == pg_snapshot(name="pipelined_user")
    assert posts_h.all() == pg_snapshot(name="pipelined_posts")
    assert cold == pg_snapshot(name="pipeline_trace")
    # Critical invariants remain explicit assertions (never hidden only in snapshots!)
    assert cold.rtts == 1
    assert cold.statement_count == 2

    # Warm pipeline: 1 RTT AND 100% prepared-statement cache hits (zero Parse messages!)
    async with pg_db.trace() as warm, pg_db.pipeline() as pipe:
        pipe.add(
            pg.select(Account)
            .where(Account.account_id == alice.account_id)
            .tag("quickstart.get_user")
        )
        pipe.add(
            pg.select(Post)
            .where(Post.author_account_id == alice.account_id)
            .order_by(Post.views.desc())
            .tag("quickstart.posts_by_author")
        )

    assert warm.rtts == 1
    assert warm.statement_count == 2
    assert warm.all_prepared_cache_hits


async def test_auto_fk_index_created_and_container_ready(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    rows = await pg_db.all(
        pg.select_expr(pg.cast(pg.func("current_setting", pg.lit("server_version_num")), "int4"))
    )
    ver = rows[0][0]
    assert isinstance(ver, int)
    assert ver >= pg.min_postgres_version()
    assert pg_db.schema.startswith("t_")
    assert pg_info.major_version >= 18

    await pg_db.create_all(Account, Post)
    idx_rows = await pg_db.all(
        pg.select(pgm.PgIndexes)
        .columns(pgm.PgIndexes.indexname)
        .where((pgm.PgIndexes.schemaname == pg_db.schema) & (pgm.PgIndexes.tablename == "post"))
    )
    post_snap = pgm.snapshot_from_tables(Account, Post, schema=pg_db.schema).tables["post"]
    expected_fk_idx = next(i.name for i in post_snap.indexes if i.columns == ("author_account_id",))
    assert expected_fk_idx in {r[0] for r in idx_rows}


async def test_insert_many_uses_server_default_for_rows_that_omit_a_defaulted_column(
    pg_db: TestDB,
) -> None:
    class QuickstartEvent(pg.Table):
        quickstart_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        title: pg.Col[str] = pg.col()
        created_at: pg.Col[datetime] = pg.col(default=pg.now())
        updated_at: pg.Col[datetime | None] = pg.col(default=pg.now())

    Event = QuickstartEvent

    await pg_db.create_all(Event)
    explicit = datetime(2020, 1, 1, tzinfo=UTC)
    unset_kw: dict[str, Any] = {"title": "c", "created_at": pg.UNSET, "updated_at": explicit}
    rows = await pg_db.all(
        pg.insert_many(
            Event,
            [
                Event(title="a"),
                Event(title="b", created_at=explicit, updated_at=None),
                Event(**unset_kw),
            ],
        ).returning(Event)
    )
    assert isinstance(rows[0].created_at, datetime)
    assert rows[0].updated_at is not None
    assert rows[1].created_at == explicit
    assert rows[1].updated_at is None
    assert isinstance(rows[2].created_at, datetime)
    assert rows[2].updated_at == explicit

    # Mixed explicit vs omitted identity falls back cleanly to VALUES with literal DEFAULT
    id_rows = await pg_db.all(
        pg.insert_many(
            Event,
            [Event(title="auto-id"), Event(quickstart_event_id=999, title="explicit-id")],
        ).returning(Event)
    )
    assert id_rows[0].quickstart_event_id > 0
    assert id_rows[1].quickstart_event_id == 999


async def test_on_conflict_do_update_single_and_bulk_unnest_upsert(
    pg_db: TestDB,
) -> None:
    class QuickstartCatalogItem(pg.Table):
        quickstart_catalog_item_id: pg.Col[int] = pg.pk(default=pg.identity())
        sku: pg.Col[str] = pg.col(unique=True)
        label: pg.Col[str] = pg.col()
        qty: pg.Col[int] = pg.col()

    CatalogItem = QuickstartCatalogItem

    await pg_db.create_all(CatalogItem)
    created = await pg_db.one(
        pg.insert(CatalogItem)
        .values(CatalogItem(sku="SKU-1", label="Initial 1", qty=10))
        .on_conflict_do_update(
            CatalogItem.sku, label=pg.excluded(CatalogItem.label), qty=pg.excluded(CatalogItem.qty)
        )
        .returning(CatalogItem)
    )
    assert created.label == "Initial 1"

    # Single-row upsert updates existing row in 1 RTT
    async with pg_db.trace() as tr_one:
        updated = await pg_db.one(
            pg.insert(CatalogItem)
            .values(CatalogItem(sku="SKU-1", label="Renamed 1", qty=25))
            .on_conflict_do_update(
                CatalogItem.sku, update_cols=(CatalogItem.label, CatalogItem.qty)
            )
            .returning(CatalogItem)
        )
    assert tr_one.rtts == 1
    assert updated.quickstart_catalog_item_id == created.quickstart_catalog_item_id
    assert updated.label == "Renamed 1"
    assert updated.qty == 25

    # Bulk UNNEST upsert preserves O(1) shape_hash across batch sizes + supports WHERE filter
    q_bulk_1 = (
        pg.insert_many(
            CatalogItem,
            [CatalogItem(sku="SKU-1", label="Blocked", qty=1)],
        )
        .on_conflict_do_update(
            CatalogItem.sku,
            update_cols=(CatalogItem.label, CatalogItem.qty),
            where=CatalogItem.label != "Renamed 1",
        )
        .returning(CatalogItem)
    )
    q_bulk_2 = (
        pg.insert_many(
            CatalogItem,
            [
                CatalogItem(sku="SKU-1", label="Skip Me", qty=1),
                CatalogItem(sku="SKU-2", label="Brand New", qty=7),
            ],
        )
        .on_conflict_do_update(
            CatalogItem.sku,
            update_cols=(CatalogItem.label, CatalogItem.qty),
            where=CatalogItem.label != "Renamed 1",
        )
        .returning(CatalogItem)
    )
    c1, c2 = pg.compile(q_bulk_1), pg.compile(q_bulk_2)
    assert "FROM unnest(" in c1.sql
    assert c1.cacheable
    assert c1.shape_hash == c2.shape_hash

    async with pg_db.trace() as tr_bulk:
        upserted = await pg_db.all(q_bulk_2)
    assert tr_bulk.rtts == 1
    # SKU-1 matched conflict but WHERE blocked update; SKU-2 was inserted!
    assert [r.sku for r in upserted] == ["SKU-2"]
    row1 = await pg_db.one(pg.select(CatalogItem).where(CatalogItem.sku == "SKU-1"))
    assert row1.label == "Renamed 1"
    assert row1.qty == 25


async def test_insert_stage_and_upsert_by_name_live_single_rtt(pg_db: TestDB) -> None:
    class QuickstartByNameItem(pg.Table):
        quickstart_by_name_item_id: pg.Col[int] = pg.pk(default=pg.identity())
        public_id: pg.Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        sku: pg.Col[str] = pg.col(unique=True)
        label: pg.Col[str] = pg.col()
        tier: pg.Col[str] = pg.col(default="standard")
        qty: pg.Col[int] = pg.col(default=0)

    class QuickstartByNameStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
        sku: pg.Col[str] = pg.col()
        label: pg.Col[str] = pg.col()
        tier: pg.Col[str] = pg.col(default="standard")
        qty: pg.Col[int] = pg.col()

    @dataclass(frozen=True, kw_only=True, slots=True)
    class ItemPayload:
        sku: str
        label: str
        qty: int

    await pg_db.create_all(QuickstartByNameItem)

    # 1. Single Insert.values(..., by_name=True, **overrides) in 1 RTT
    async with pg_db.trace() as tr_one:
        first = await pg_db.one(
            pg.insert(QuickstartByNameItem)
            .values(ItemPayload(sku="S1", label="First", qty=5), by_name=True, tier="vip")
            .returning(QuickstartByNameItem)
        )
    assert tr_one.rtts == 1
    assert first.tier == "vip"

    # 2. insert_many(..., by_name=True) + on_conflict_do_update(..., by_name=True) preserves
    #    both server-defaulted public_id (uuidv7) AND unprovided tier on existing rows in 1 RTT!
    async with pg_db.trace() as tr_bulk:
        synced = await pg_db.all(
            pg.insert_many(
                QuickstartByNameItem,
                [
                    ItemPayload(sku="S1", label="First Updated", qty=9),
                    ItemPayload(sku="S2", label="Second", qty=3),
                ],
                by_name=True,
            )
            .on_conflict_do_update(QuickstartByNameItem.sku, by_name=True)
            .returning(QuickstartByNameItem)
        )
    assert tr_bulk.rtts == 1
    by_sku = {r.sku: r for r in synced}
    assert by_sku["S1"].public_id == first.public_id
    assert by_sku["S1"].tier == "vip"
    assert by_sku["S1"].label == "First Updated"
    assert by_sku["S1"].qty == 9
    assert by_sku["S2"].tier == "standard"

    # 3. pipe.stage(..., by_name=True) + MERGE in 1 RTT + Table on_conflict_do_update(exclude=...)
    async with (
        pg_db.trace() as tr_stage,
        pg_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(
            QuickstartByNameStage,
            [
                ItemPayload(sku="S2", label="Second Merged", qty=12),
                ItemPayload(sku="S3", label="Third", qty=1),
            ],
            by_name=True,
            index_on=(QuickstartByNameStage.sku,),
            analyze=True,
        )
        h_merged = pipe.add(
            pg.merge(QuickstartByNameItem)
            .using(QuickstartByNameStage)
            .on(QuickstartByNameItem.sku)
            .when_matched_update(by_name=True, exclude=(QuickstartByNameStage.tier,))
            .when_not_matched_insert(by_name=True)
            .returning(QuickstartByNameItem)
        )
    assert tr_stage.rtts == 1
    merged_by_sku = {r.sku: r for r in h_merged.all()}
    assert merged_by_sku["S2"].label == "Second Merged"
    assert merged_by_sku["S2"].qty == 12
    assert merged_by_sku["S3"].label == "Third"

    async with pg_db.trace() as tr_excl:
        excl_row = await pg_db.one(
            pg.insert(QuickstartByNameItem)
            .values(QuickstartByNameItem(sku="S1", label="VIP Kept", tier="standard", qty=10))
            .on_conflict_do_update(
                QuickstartByNameItem.sku, by_name=True, exclude=(QuickstartByNameItem.tier,)
            )
            .returning(QuickstartByNameItem)
        )
    assert tr_excl.rtts == 1
    assert excl_row.public_id == first.public_id
    assert excl_row.tier == "vip"
    assert excl_row.label == "VIP Kept"


async def test_open_expression_algebra_atomic_counter_case_jsonb_and_subqueries(
    pg_db: TestDB,
) -> None:
    class QuickstartStockItem(pg.Table):
        quickstart_stock_item_id: pg.Col[int] = pg.pk(default=pg.identity())
        sku: pg.Col[str] = pg.col(unique=True)
        stock: pg.Col[int] = pg.col()
        active: pg.Col[bool] = pg.col(default=True)
        meta: pg.Col[pg.Jsonb[dict[str, Any]]] = pg.col()

    class QuickstartStockOrder(pg.Table):
        quickstart_stock_order_id: pg.Col[int] = pg.pk(default=pg.identity())
        quickstart_stock_item_id: pg.Col[int] = pg.fk(
            QuickstartStockItem.quickstart_stock_item_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )
        qty: pg.Col[int] = pg.col()

    StockItem = QuickstartStockItem
    StockOrder = QuickstartStockOrder

    await pg_db.create_all(StockItem, StockOrder)
    items = await pg_db.all(
        pg.insert_many(
            StockItem,
            [
                StockItem(sku="A", stock=10, active=True, meta={"tag": "hot", "nested": {"k": 7}}),
                StockItem(sku="B", stock=3, active=False, meta={"tag": "cold"}),
            ],
        ).returning(StockItem)
    )
    await pg_db.execute(
        pg.insert(StockOrder).values(
            StockOrder(quickstart_stock_item_id=items[0].quickstart_stock_item_id, qty=2)
        )
    )

    # Atomic counter decrement (`SET stock = stock - $1`) in 1 RTT!
    async with pg_db.trace() as tr_dec:
        updated = await pg_db.one(
            pg.update(StockItem)
            .set(stock=StockItem.stock - 2)
            .where((StockItem.sku == "A") & (StockItem.stock >= 2))
            .returning(StockItem)
        )
    assert tr_dec.rtts == 1
    assert updated.stock == 8

    # CASE + arithmetic + JSONB operators + EXISTS + scalar subquery + BETWEEN + <> ALL + IS TRUE
    has_order = pg.exists(
        pg.select(StockOrder)
        .columns(StockOrder.quickstart_stock_order_id)
        .where(StockOrder.quickstart_stock_item_id == StockItem.quickstart_stock_item_id)
    )
    max_stock = pg.subquery(pg.select(StockItem).columns(pg.max(StockItem.stock)))
    rows = await pg_db.all(
        pg.select(StockItem)
        .columns(
            StockItem.sku.concat("-ok").alias("sku_tag"),
            pg.case((StockItem.stock >= 5, "plenty"), else_="low").alias("level"),
            StockItem.meta.json_text("tag").alias("meta_tag"),
        )
        .where(
            StockItem.stock.between(1, 20)
            & StockItem.active.is_true()
            & StockItem.sku.ne_all(["Z"])
            & StockItem.meta.json_has_key("nested")
            & StockItem.meta.json_path_exists("$.nested.k ? (@ == 7)")
            & has_order
            & (StockItem.stock == max_stock)
        )
    )
    assert rows == [("A-ok", "plenty", "hot")]
