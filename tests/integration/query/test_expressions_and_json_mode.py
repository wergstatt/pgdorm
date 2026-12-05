import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import GuestReview, GuestReviewArchive
from tests.test_support.factories import seed_full_dorm


class CatalogDoc(pg.Table, schema="public"):
    catalog_doc_id: pg.Col[int] = pg.pk(default=pg.identity())
    slug: pg.Col[str] = pg.col(unique=True)
    title: pg.Col[str] = pg.col()
    category: pg.Col[str] = pg.col()
    price: pg.Col[Decimal] = pg.col()
    qty: pg.Col[int] = pg.col()
    published_on: pg.Col[date] = pg.col()
    created_at: pg.Col[datetime] = pg.col()
    duration: pg.Col[timedelta] = pg.col()
    payload: pg.Col[pg.Jsonb[pg.JsonObject]] = pg.col()
    search_vec: pg.Col[pg.TsVector] = pg.col()


class CatalogArchive(pg.Table, schema="public"):
    catalog_archive_id: pg.Col[int] = pg.pk(default=pg.identity())
    slug: pg.Col[str] = pg.col(unique=True)
    title: pg.Col[str] = pg.col()
    qty: pg.Col[int] = pg.col()
    upper_slug: pg.Col[str] = pg.generated()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.upper_slug, pg.func("upper", cls.slug, returns=str)),)


async def _seed_docs(pg_db: pg.Pool) -> None:
    await pg_db.create_all(CatalogDoc, CatalogArchive)
    base_ts = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)
    await pg_db.insert_many(
        [
            CatalogDoc(
                slug="rust-pg",
                title="Rust and PostgreSQL 18 Wire Protocol",
                category="systems",
                price=Decimal("25.50"),
                qty=4,
                published_on=date(2026, 5, 1),
                created_at=base_ts,
                duration=timedelta(minutes=30),
                payload={"tags": ["rust", "pg18"], "score": 95, "active": True},
                search_vec="'18':4 'postgresql':3 'protocol':6 'rust':1 'wire':5",
            ),
            CatalogDoc(
                slug="python-typing",
                title="Typed Python ORM Queries",
                category="systems",
                price=Decimal("10.00"),
                qty=2,
                published_on=date(2026, 5, 3),
                created_at=base_ts + timedelta(hours=2),
                duration=timedelta(minutes=15),
                payload={"tags": ["python", "typing"], "score": 80, "active": True},
                search_vec="'orm':3 'python':2 'queri':4 'type':1",
            ),
        ]
    )


async def test_server_side_json_mode_and_json_object_chunking(pg_db: pg.Pool) -> None:
    await _seed_docs(pg_db)
    q = (
        pg.select(CatalogDoc)
        .columns(CatalogDoc.slug, CatalogDoc.title, CatalogDoc.qty)
        .order_by(CatalogDoc.catalog_doc_id.asc())
        .tag("docs.list")
    )

    async with pg_db.trace() as tr:
        client_bytes = await pg_db.json(q, mode=pg.enums.JsonMode.CLIENT)
        server_bytes = await pg_db.json(q, mode=pg.enums.JsonMode.SERVER)
    assert tr.rtts == 2
    assert json.loads(server_bytes) == json.loads(client_bytes)
    assert len(json.loads(server_bytes)) == 2

    # Empty result returns b"[]" in server mode
    empty_bytes = await pg_db.json(
        pg.select(CatalogDoc).where(CatalogDoc.qty < 0), mode=pg.enums.JsonMode.SERVER
    )
    assert json.loads(empty_bytes) == []

    # json_one(JsonMode.SERVER): 1 row ok, 0 -> NoResultError, >1 -> MultipleResultsError
    one_q = (
        pg.select(CatalogDoc)
        .columns(CatalogDoc.slug, CatalogDoc.qty)
        .where(CatalogDoc.slug == "rust-pg")
    )
    assert json.loads(await pg_db.json_one(one_q, mode=pg.enums.JsonMode.SERVER)) == json.loads(
        await pg_db.json_one(one_q, mode=pg.enums.JsonMode.CLIENT)
    )
    with pytest.raises(pg.NoResultError):
        await pg_db.json_one(
            pg.select(CatalogDoc).where(CatalogDoc.qty < 0), mode=pg.enums.JsonMode.SERVER
        )
    with pytest.raises(pg.MultipleResultsError):
        await pg_db.json_one(q, mode=pg.enums.JsonMode.SERVER)

    # DML with RETURNING works in server mode; DML without RETURNING raises QueryBuildError
    ins_ret = (
        pg.insert(CatalogArchive)
        .values(CatalogArchive(slug="dml-json", title="DML JSON", qty=7))
        .returning(CatalogArchive.slug, CatalogArchive.qty)
    )
    dml_obj = json.loads(await pg_db.json_one(ins_ret, mode=pg.enums.JsonMode.SERVER))
    assert dml_obj == {"slug": "dml-json", "qty": 7}

    with pytest.raises(pg.QueryBuildError, match="returning"):
        await pg_db.json(
            pg.delete(CatalogArchive).where(CatalogArchive.slug == "dml-json"),
            mode=pg.enums.JsonMode.SERVER,
        )
    with pytest.raises(TypeError, match="JsonMode"):
        await pg_db.json(q, mode="bogus")  # ty: ignore[invalid-argument-type]

    # Transaction & ReadPool support mode=pg.enums.JsonMode.SERVER
    async with pg_db.transaction() as tx:
        tx_rows = json.loads(await tx.json(q, mode=pg.enums.JsonMode.SERVER))
        assert len(tx_rows) == 2
    async with pg_db.read_only() as ro:
        ro_one = json.loads(await ro.json_one(one_q, mode=pg.enums.JsonMode.SERVER))
        assert ro_one["slug"] == "rust-pg"

    # pg.json_object with <=50 and 60 (>50 auto-chunked) fields
    small_obj = (
        await pg_db.one(
            pg.select(CatalogDoc)
            .columns(pg.json_object(slug=CatalogDoc.slug, qty=CatalogDoc.qty))
            .where(CatalogDoc.slug == "rust-pg")
        )
    )[0]
    assert small_obj == {"slug": "rust-pg", "qty": 4}

    many_fields = {f"k{i}": i for i in range(60)}
    big_obj = (await pg_db.one(pg.select_expr(pg.json_object(**many_fields))))[0]
    assert isinstance(big_obj, dict)
    assert len(big_obj) == 60
    assert big_obj["k0"] == 0
    assert big_obj["k59"] == 59


async def test_insert_from_select_and_pipeline_live(pg_db: pg.Pool) -> None:
    await _seed_docs(pg_db)
    src = (
        pg.select(CatalogDoc)
        .columns(CatalogDoc.slug, CatalogDoc.title, CatalogDoc.qty)
        .where(CatalogDoc.qty >= 2)
    )
    inserted = await pg_db.all(pg.insert(CatalogArchive).from_select(src).returning(CatalogArchive))
    assert {r.slug for r in inserted} == {"rust-pg", "python-typing"}
    assert {r.upper_slug for r in inserted} == {"RUST-PG", "PYTHON-TYPING"}

    # ON CONFLICT DO UPDATE with parameter renumbering across SELECT + WHERE
    updated = await pg_db.all(
        pg.insert(CatalogArchive)
        .from_select(
            pg.select(CatalogDoc)
            .columns(CatalogDoc.slug, CatalogDoc.title, CatalogDoc.qty + 10)
            .where(CatalogDoc.slug == "rust-pg"),
            columns=[CatalogArchive.slug, CatalogArchive.title, CatalogArchive.qty],
        )
        .on_conflict_do_update(
            CatalogArchive.slug,
            by_name=True,
            where=CatalogArchive.qty < 10,
        )
        .returning(CatalogArchive.slug, CatalogArchive.qty)
    )
    assert updated == [("rust-pg", 14)]

    # Pipeline compatibility
    async with pg_db.pipeline() as pipe:
        h = pipe.add(
            pg.insert(CatalogArchive)
            .from_select(src)
            .on_conflict_do_nothing(CatalogArchive.slug)
            .returning(CatalogArchive.slug)
        )
    assert h.all() == []


async def test_mixed_arithmetic_fts_jsonpath_whole_row_cte_and_eight_cols(pg_db: pg.Pool) -> None:
    await _seed_docs(pg_db)

    # Mixed-type & nullable arithmetic + temporal arithmetic
    total_qty = pg.sum(CatalogDoc.qty)
    arith_row = await pg_db.one(
        pg.select(CatalogDoc)
        .columns(
            CatalogDoc.price * CatalogDoc.qty,
            CatalogDoc.created_at + CatalogDoc.qty * pg.lit(timedelta(minutes=30)),
            CatalogDoc.published_on + 5,
            CatalogDoc.duration * 2,
            2 * CatalogDoc.duration,
        )
        .where((CatalogDoc.price > 20) & (CatalogDoc.slug == "rust-pg"))
    )
    assert arith_row[0] == Decimal("102.00")
    assert arith_row[1] == datetime(2026, 5, 1, 11, 0, tzinfo=UTC)
    assert arith_row[2] == date(2026, 5, 6)
    assert arith_row[3] == timedelta(hours=1)
    assert arith_row[4] == timedelta(hours=1)

    agg_row = await pg_db.one(
        pg.select(CatalogDoc).columns(total_qty + 10, pg.sum(CatalogDoc.price) / Decimal(2))
    )
    assert agg_row[0] == 16
    assert agg_row[1] == Decimal("17.75")

    # SQL/JSON path functions + pg.cast(..., "jsonpath")
    jp_rows = await pg_db.all(
        pg.select(CatalogDoc)
        .columns(
            CatalogDoc.slug,
            pg.jsonb_path_query_array(CatalogDoc.payload, "$.tags[*]"),
            pg.jsonb_path_query_first(CatalogDoc.payload, pg.cast(pg.lit("$.score"), "jsonpath")),
        )
        .where(
            pg.jsonb_path_exists(CatalogDoc.payload, "$.active")
            & pg.jsonb_path_match(CatalogDoc.payload, "$.score >= $min", vars={"min": 90})
        )
    )
    assert jp_rows == [("rust-pg", ["rust", "pg18"], 95)]

    # Full-text search: tsvector @@ tsquery, to_tsvector, websearch_to_tsquery, ts_rank
    q_ts = pg.websearch_to_tsquery("rust postgresql", config="english")
    fts_rows = await pg_db.all(
        pg.select(CatalogDoc)
        .columns(
            CatalogDoc.slug,
            pg.ts_rank(CatalogDoc.search_vec, q_ts),
            pg.ts_rank_cd(pg.to_tsvector(CatalogDoc.title, config="english"), q_ts),
        )
        .where(CatalogDoc.search_vec.ts_match(q_ts))
    )
    assert len(fts_rows) == 1
    assert fts_rows[0][0] == "rust-pg"
    assert fts_rows[0][1] > 0.0
    assert fts_rows[0][2] > 0.0

    # Whole-row references: row_to_json(Table) & to_jsonb(alias)
    d_alias = CatalogDoc.alias("d")
    whole_row = await pg_db.one(
        pg.select(d_alias)
        .columns(pg.row_to_json(d_alias), pg.to_jsonb(d_alias))
        .where(d_alias.slug == "rust-pg")
    )
    assert isinstance(whole_row[0], dict)
    assert whole_row[0]["slug"] == "rust-pg"
    assert isinstance(whole_row[1], dict)
    assert whole_row[1]["qty"] == 4

    # Multi-column join_cte
    by_cat_slug = pg.cte(
        "by_cat_slug",
        pg.select(CatalogDoc)
        .columns(CatalogDoc.category, CatalogDoc.slug, pg.count().alias("cnt"))
        .group_by(CatalogDoc.category, CatalogDoc.slug),
    )
    joined_cte = await pg_db.all(
        pg.with_(
            by_cat_slug,
            query=pg.select(CatalogDoc)
            .columns(CatalogDoc.slug, by_cat_slug.col("cnt"))
            .join_cte(
                by_cat_slug,
                on=[
                    (CatalogDoc.category, by_cat_slug.col("category")),
                    (CatalogDoc.slug, "slug"),
                ],
            )
            .order_by(CatalogDoc.slug.asc()),
        )
    )
    assert joined_cte == [("python-typing", 1), ("rust-pg", 1)]

    # 8-column typed Select.columns(...)
    row8 = await pg_db.one(
        pg.select(CatalogDoc)
        .columns(
            CatalogDoc.catalog_doc_id,
            CatalogDoc.slug,
            CatalogDoc.title,
            CatalogDoc.category,
            CatalogDoc.price,
            CatalogDoc.qty,
            CatalogDoc.published_on,
            CatalogDoc.duration,
        )
        .where(CatalogDoc.slug == "rust-pg")
    )
    assert row8[1] == "rust-pg"
    assert row8[4] == Decimal("25.50")
    assert row8[5] == 4
    assert row8[7] == timedelta(minutes=30)


async def test_guest_reviews_full_text_search_and_archive(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    jumbo, pip = seed.guests[0], seed.guests[1]
    await dorm_db.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=jumbo.guest_id,
                    title="Warm Mud Spa",
                    body="The warm mud spa soothed my tired feet.",
                    score=Decimal("92.00"),
                ),
                GuestReview(
                    guest_id=pip.guest_id,
                    title="Noisy Pipes",
                    body="The water pipes rattled all night long.",
                    score=Decimal("41.00"),
                ),
            ],
        )
    )
    vec = pg.to_tsvector(GuestReview.body, config="english")
    spa = pg.websearch_to_tsquery("mud spa", config="english")
    hits = await dorm_db.all(
        pg.select(GuestReview).columns(GuestReview.title).where(vec.ts_match(spa))
    )
    assert hits == [("Warm Mud Spa",)]

    archived = await dorm_db.all(
        pg.insert(GuestReviewArchive)
        .from_select(
            pg.select(GuestReview)
            .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
            .where(GuestReview.score >= Decimal("80.00")),
            columns=(
                GuestReviewArchive.guest_id,
                GuestReviewArchive.title,
                GuestReviewArchive.score,
            ),
        )
        .returning(GuestReviewArchive.title)
    )
    assert archived == [("Warm Mud Spa",)]
