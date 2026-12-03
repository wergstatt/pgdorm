# Field Note 6 — Search, JSONPath, Lateral, Multi-Table DML & Deferrable FKs.

import asyncio
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from pgdorm import Col
from schema import ACT1_TABLES, DATABASE_URL, Guest

SCHEMA = "ex_fts_jsonpath_and_dml"


class GuestArticle(pg.Table):
    guest_article_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest.guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    body: Col[str] = pg.col()
    score: Col[Decimal] = pg.col()
    meta: Col[pg.Jsonb[pg.JsonObject]] = pg.col()


class FeaturedArticle(pg.Table):
    featured_article_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest.guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str] = pg.col()
    score: Col[Decimal] = pg.col()


class ArchivedArticle(pg.Table):
    archived_article_id: Col[int] = pg.pk(default=pg.identity())
    title: Col[str] = pg.col()
    score: Col[Decimal] = pg.col()


class HerdPair(pg.Table):
    herd_pair_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    partner_id: Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.partner_id,),
                ref_cols=(cls.herd_pair_id,),
                deferrable=True,
                initially_deferred=True,
            ),
        )


async def full_text_search(pool: pg.Pool) -> None:
    vec = pg.to_tsvector(GuestArticle.body, config="english")
    q_web = pg.websearch_to_tsquery("mud spa OR roasted peanuts", config="english")
    q_plain = pg.plainto_tsquery("mud bath", config="english")
    q_phrase = pg.phraseto_tsquery("warm mud spa", config="english")

    async with pool.trace() as tr:
        ranked = await pool.all(
            pg.select(GuestArticle)
            .columns(
                GuestArticle.title,
                pg.ts_rank(vec, q_web).alias("rank"),
                pg.ts_rank_cd(vec, q_phrase).alias("cd_rank"),
            )
            .where(pg.or_(vec.ts_match(q_web), vec.ts_match(q_plain)))
            .order_by(pg.ts_rank(vec, q_web).desc(), GuestArticle.guest_article_id.asc())
        )
    assert tr.rtts == 1
    print(f"fts ({tr.rtts} RTT): {[title for title, _r, _cd in ranked]}")
    # => fts (1 RTT): ['Warm Mud Spa Guide', 'Mud Bath Checklist']


async def jsonpath_and_jsonb_ops(pool: pg.Pool) -> None:
    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(GuestArticle)
            .columns(
                GuestArticle.title,
                GuestArticle.meta.json_path_text("wing", "floor").alias("floor"),
                pg.jsonb_path_query_first(GuestArticle.meta, "$.tags[0]").alias("first_tag"),
                pg.jsonb_path_query_array(GuestArticle.meta, "$.tags[*]").alias("all_tags"),
                GuestArticle.meta.json_delete_path(["internal", "draft"]).alias("cleaned"),
            )
            .where(
                pg.and_(
                    pg.jsonb_path_exists(GuestArticle.meta, "$.vip ? (@ == true)"),
                    pg.jsonb_path_match(GuestArticle.meta, "$.priority >= 2"),
                    GuestArticle.meta.json_has_all_keys(["vip", "wing"]),
                    GuestArticle.meta.json_has_any_key(["tags", "legacy"]),
                )
            )
            .order_by(GuestArticle.guest_article_id.asc())
        )
    assert tr.rtts == 1
    summary = [(fl, ft, len(tags)) for _t, fl, ft, tags, _c in rows]
    print(f"jsonpath ({tr.rtts} RTT): {summary}")
    # => jsonpath (1 RTT): [('penthouse', 'spa', 2), ('east', 'bath', 1)]


async def lateral_qualify_and_pipe(pool: pg.Pool) -> None:
    top_note = pg.lateral(
        pg.select(GuestArticle)
        .columns(GuestArticle.title, GuestArticle.score)
        .where(GuestArticle.guest_id == Guest.guest_id)
        .order_by(GuestArticle.score.desc())
        .limit(1),
        alias="top_note",
    )

    def only_high_points(q: pg.Select[pg.ResultRow]) -> pg.Select[pg.ResultRow]:
        return q.where(Guest.peanut_points >= 100)

    async with pool.trace() as tr_lat:
        lat_rows = await pool.all(
            pg.select(Guest)
            .join_lateral(top_note, kind=pg.enums.LateralJoinKind.LEFT)
            .columns(
                Guest.first_name,
                top_note.col("title", str),
                top_note.col("score", Decimal),
            )
            .pipe(only_high_points)
            .order_by(Guest.guest_id.asc())
        )
    assert tr_lat.rtts == 1
    print(f"lateral ({tr_lat.rtts} RTT): {[(n, t) for n, t, _s in lat_rows]}")
    # => lateral (1 RTT): []

    async with pool.trace() as tr_qual:
        best_per_guest = await pool.all(
            pg.select(GuestArticle)
            .columns(GuestArticle.title, GuestArticle.score)
            .qualify(
                pg.row_number().over(
                    partition_by=[GuestArticle.guest_id],
                    order_by=[GuestArticle.score.desc()],
                )
                == 1
            )
            .order_by(GuestArticle.score.desc())
        )
    assert tr_qual.rtts == 1
    print(f"qualify ({tr_qual.rtts} RTT): {[t for t, _s in best_per_guest]}")
    # => qualify (1 RTT): ['Warm Mud Spa Guide', 'Mud Bath Checklist']


async def ordered_and_percentile_aggregates(pool: pg.Pool) -> None:
    async with pool.trace() as tr:
        row = await pool.one(
            pg.select(GuestArticle).columns(
                pg.string_agg(
                    GuestArticle.title,
                    " | ",
                    order_by=[GuestArticle.score.desc()],
                ).alias("titles"),
                pg.percentile_cont(0.95, order_by=GuestArticle.score.asc()).alias("p95"),
            )
        )
    assert tr.rtts == 1
    titles, p95 = row
    print(f"agg ({tr.rtts} RTT): p95={p95:.2f} titles={titles}")
    # => agg (1 RTT): p95=91.20 titles=Warm Mud Spa Guide | Mud Bath Checklist | Sunset Terrace


async def multi_table_dml_and_write_cte(pool: pg.Pool) -> None:
    # 1. INSERT ... SELECT
    src = (
        pg.select(GuestArticle)
        .columns(GuestArticle.guest_id, GuestArticle.title, GuestArticle.score)
        .where(GuestArticle.score >= Decimal("80.00"))
    )
    async with pool.trace() as tr_ins:
        inserted = await pool.all(
            pg.insert(FeaturedArticle).from_select(src).returning(FeaturedArticle.title)
        )
    assert tr_ins.rtts == 1

    # 2. UPDATE ... FROM
    async with pool.trace() as tr_upd:
        boosted = await pool.all(
            pg.update(FeaturedArticle)
            .from_(Guest)
            .set(score=FeaturedArticle.score + Decimal("5.00"))
            .where(
                pg.and_(
                    FeaturedArticle.guest_id == Guest.guest_id,
                    Guest.peanut_points >= 200,
                )
            )
            .returning(FeaturedArticle.title, FeaturedArticle.score)
        )
    assert tr_upd.rtts == 1

    # 3. Writable CTE: DELETE ... USING ... RETURNING -> INSERT ... SELECT in 1 RTT.
    purged = pg.cte(
        "purged",
        pg.delete(FeaturedArticle)
        .using(Guest)
        .where(
            pg.and_(
                FeaturedArticle.guest_id == Guest.guest_id,
                FeaturedArticle.score >= Decimal("90.00"),
            )
        )
        .returning(FeaturedArticle.title, FeaturedArticle.score),
    )
    async with pool.trace() as tr_wcte:
        archived = await pool.all(
            pg.with_(
                purged,
                query=pg.insert(ArchivedArticle)
                .from_select(pg.select(purged).columns(purged.col("title"), purged.col("score")))
                .returning(ArchivedArticle.title, ArchivedArticle.score),
            )
        )
    assert tr_wcte.rtts == 1
    print(
        f"dml ({tr_ins.rtts}+{tr_upd.rtts}+{tr_wcte.rtts} RTTs): "
        f"inserted={len(inserted)} boosted={len(boosted)} archived={[t for t, _s in archived]}"
    )
    # => dml (1+1+1 RTTs): inserted=2 boosted=0 archived=['Warm Mud Spa Guide']


async def deferrable_foreign_keys(pool: pg.Pool) -> None:
    # Self-referencing pair inserted in a single transaction: INITIALLY DEFERRED
    # validates the circular FK at COMMIT rather than per-statement.
    async with pool.transaction() as tx:
        await tx.execute(
            pg.insert_many(
                HerdPair,
                [
                    HerdPair(herd_pair_id=10, code="ALPHA", partner_id=20),
                    HerdPair(herd_pair_id=20, code="BETA", partner_id=10),
                ],
            )
        )
    pairs = await pool.all(
        pg.select(HerdPair)
        .columns(HerdPair.code, HerdPair.partner_id)
        .order_by(HerdPair.herd_pair_id.asc())
    )
    print(f"deferrable fk: {pairs}")
    # => deferrable fk: [('ALPHA', 20), ('BETA', 10)]


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES, GuestArticle, FeaturedArticle, ArchivedArticle, HerdPair)
    await seed_lisbon_dorm(pool)
    guests = await pool.all(pg.select(Guest).order_by(Guest.guest_id.asc()))
    first, second = guests[0], guests[1]
    await pool.execute(
        pg.insert_many(
            GuestArticle,
            [
                GuestArticle(
                    guest_id=first.guest_id,
                    title="Warm Mud Spa Guide",
                    body="A warm mud spa session followed by roasted peanuts.",
                    score=Decimal("92.00"),
                    meta={
                        "vip": True,
                        "priority": 3,
                        "wing": {"floor": "penthouse"},
                        "tags": ["spa", "peanuts"],
                        "internal": {"draft": True},
                    },
                ),
                GuestArticle(
                    guest_id=first.guest_id,
                    title="Sunset Terrace",
                    body="Quiet evening breeze over the Lisbon river.",
                    score=Decimal("68.00"),
                    meta={"vip": False, "priority": 1, "wing": {"floor": "garden"}},
                ),
                GuestArticle(
                    guest_id=second.guest_id,
                    title="Mud Bath Checklist",
                    body="Bring extra towels for the morning mud bath.",
                    score=Decimal("84.00"),
                    meta={
                        "vip": True,
                        "priority": 2,
                        "wing": {"floor": "east"},
                        "tags": ["bath"],
                    },
                ),
            ],
        )
    )
    await full_text_search(pool)
    await jsonpath_and_jsonb_ops(pool)
    await lateral_qualify_and_pipe(pool)
    await ordered_and_percentile_aggregates(pool)
    await multi_table_dml_and_write_cte(pool)
    await deferrable_foreign_keys(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
