# Field Note 6 — Full-Text Search, 1:N Include Tags, Lateral, Multi-Table DML & Deferrable FKs.

import asyncio
from dataclasses import dataclass
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from pgdorm import typing as pgt
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Guest,
    GuestReview,
    GuestReviewArchive,
    GuestReviewTag,
    Region,
)

SCHEMA = "ex_fts_jsonpath_and_dml"


@dataclass(frozen=True, kw_only=True, slots=True)
class TagChip:
    tag: str


@dataclass(frozen=True, kw_only=True, slots=True)
class TaggedReview:
    title: str
    score: Decimal
    tags: list[TagChip]


async def full_text_search(pool: pg.Pool) -> None:
    # Rank guest reviews using English tsvector, websearch/plain/phrase/raw tsquery, and ts_rank_cd.
    vec: pg.Expr[pg.TsVector] = pg.to_tsvector(GuestReview.body, config="english")
    q_web = pg.websearch_to_tsquery("mud spa OR roasted peanuts", config="english")
    q_plain = pg.plainto_tsquery("mud bath", config="english")
    q_phrase = pg.phraseto_tsquery("warm mud spa", config="english")
    q_ts = pg.to_tsquery("mud & spa", config="english")

    async with pool.trace() as tr:
        ranked = await pool.all(
            pg.select(GuestReview)
            .columns(
                GuestReview.title,
                pg.ts_rank(vec, q_web).alias("rank"),
                pg.ts_rank_cd(vec, q_phrase).alias("cd_rank"),
            )
            .where(pg.or_(vec.ts_match(q_web), vec.ts_match(q_plain), vec.ts_match(q_ts)))
            .order_by(pg.ts_rank(vec, q_web).desc(), GuestReview.guest_review_id.asc())
        )
    assert tr.rtts == 1
    print(f"fts ({tr.rtts} RTT): {[title for title, _r, _cd in ranked]}")
    # => fts (1 RTT): ['Warm Mud Spa Guide', 'Mud Bath Checklist']


async def weighted_fts_and_templates(pool: pg.Pool) -> None:
    # Combine weighted tsvectors with pg.setweight() + pg.tsvector_concat() and PEP 750 t-strings.
    weighted = pg.tsvector_concat(
        pg.setweight(pg.to_tsvector(GuestReview.title, config="english"), pg.enums.LexemeWeight.A),
        pg.setweight(pg.to_tsvector(GuestReview.body, config="english"), pg.enums.LexemeWeight.B),
    )
    needle = "mud"
    label = pg.concat_template(t"[{GuestReview.title}]").alias("label")
    rows = await pool.all(
        pg.select(GuestReview)
        .columns(label, pg.ts_rank(weighted, pg.plainto_tsquery("mud spa", config="english")))
        .where(GuestReview.title.ilike_template(t"%{needle}%"))
        .order_by(GuestReview.guest_review_id.asc())
    )
    assert [r[0] for r in rows] == ["[Warm Mud Spa Guide]", "[Mud Bath Checklist]"]


async def relational_review_tags(pool: pg.Pool) -> None:
    # Load 1:N GuestReviewTag rows nested under GuestReview in 1 RTT via Select.include().
    async with pool.trace() as tr:
        reviews = await pool.all(
            pg.select(GuestReview)
            .include(GuestReviewTag, alias="tags", order_by=(GuestReviewTag.tag.asc(),))
            .where(GuestReview.score >= Decimal("80.00"))
            .order_by(GuestReview.guest_review_id.asc())
            .into(TaggedReview)
        )
    assert tr.rtts == 1
    summary = [(r.title.split()[0], [t.tag for t in r.tags]) for r in reviews]
    print(f"tagged reviews ({tr.rtts} RTT): {summary}")
    # => tagged reviews (1 RTT): [('Warm', ['peanuts', 'spa']), ('Mud', ['bath'])]


async def lateral_cte_and_pipe(pool: pg.Pool) -> None:
    # Correlate each guest's top review via LEFT JOIN LATERAL and reusable .pipe() filter.
    top_note = pg.lateral(
        pg.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .where(GuestReview.guest_id == Guest.guest_id)
        .order_by(GuestReview.score.desc())
        .limit(1),
        alias="top_note",
    )

    def only_high_points(q: pgt.Select[pgt.ResultRow]) -> pgt.Select[pgt.ResultRow]:
        return q.where(Guest.peanut_points >= 100)

    async with pool.trace() as tr_lat:
        lat_rows = await pool.all(
            pg.select(Guest)
            .join_lateral(top_note, kind=pg.enums.LateralJoinKind.LEFT)
            .columns(
                Guest.first_name,
                top_note[GuestReview.title],
                top_note[GuestReview.score],
            )
            .pipe(only_high_points)
            .order_by(Guest.guest_id.asc())
        )
    assert tr_lat.rtts == 1
    print(f"lateral ({tr_lat.rtts} RTT): {[(n, t) for n, t, _s in lat_rows]}")
    # => lateral (1 RTT): []

    # Pick the single highest-scoring review per guest with a CTE over row_number().
    rn = (
        pg.row_number()
        .over(partition_by=GuestReview.guest_id, order_by=GuestReview.score.desc())
        .alias("rn")
    )
    ranked = pg.cte(
        "ranked_reviews",
        pg.select(GuestReview).columns(GuestReview.title, GuestReview.score, rn),
    )
    async with pool.trace() as tr_rank:
        best_per_guest = await pool.all(
            pg.with_(
                ranked,
                query=pg.select(ranked)
                .columns(ranked[GuestReview.title], ranked[GuestReview.score])
                .where(ranked[rn] == 1)
                .order_by(ranked[GuestReview.score].desc()),
            )
        )
    assert tr_rank.rtts == 1
    print(f"top per guest ({tr_rank.rtts} RTT): {[t for t, _s in best_per_guest]}")
    # => top per guest (1 RTT): ['Warm Mud Spa Guide', 'Mud Bath Checklist']


async def ordered_and_percentile_aggregates(pool: pg.Pool) -> None:
    # Compute ordered string_agg, array_agg, jsonb_agg, and continuous P95 review score in 1 RTT.
    async with pool.trace() as tr:
        row = await pool.one(
            pg.select(GuestReview).columns(
                pg.string_agg(
                    GuestReview.title,
                    " | ",
                    order_by=[GuestReview.score.desc()],
                ).alias("titles"),
                pg.percentile_cont(0.95, order_by=GuestReview.score.asc()).alias("p95"),
                pg.array_agg(GuestReview.title, order_by=[GuestReview.score.desc()]).alias(
                    "titles_arr"
                ),
                pg.jsonb_agg(
                    pg.to_jsonb(GuestReview.title), order_by=[GuestReview.score.desc()]
                ).alias("titles_json"),
            )
        )
    assert tr.rtts == 1
    titles, p95, titles_arr, titles_json = row
    assert isinstance(titles_arr, list) and len(titles_arr) == 3
    assert isinstance(titles_json, list) and len(titles_json) == 3
    print(f"agg ({tr.rtts} RTT): p95={p95:.2f} titles={titles}")
    # => agg (1 RTT): p95=91.20 titles=Warm Mud Spa Guide | Mud Bath Checklist | Sunset Terrace


async def multi_table_dml_and_write_cte(pool: pg.Pool) -> None:
    # 1. INSERT ... SELECT into canonical GuestReviewArchive
    src = (
        pg.select(GuestReview)
        .columns(GuestReview.guest_id, GuestReview.title, GuestReview.score)
        .where(GuestReview.score >= Decimal("80.00"))
    )
    async with pool.trace() as tr_ins:
        inserted = await pool.all(
            pg.insert(GuestReviewArchive)
            .from_select(
                src,
                columns=(
                    GuestReviewArchive.guest_id,
                    GuestReviewArchive.title,
                    GuestReviewArchive.score,
                ),
            )
            .returning(GuestReviewArchive.title)
        )
    assert tr_ins.rtts == 1

    # 2. UPDATE ... FROM on canonical GuestReview (flag featured reviews)
    async with pool.trace() as tr_upd:
        boosted = await pool.all(
            pg.update(GuestReview)
            .from_(Guest)
            .set(featured=True, score=GuestReview.score + Decimal("5.00"))
            .where(
                pg.and_(
                    GuestReview.guest_id == Guest.guest_id,
                    Guest.peanut_points >= 200,
                )
            )
            .returning(GuestReview.title, GuestReview.score)
        )
    assert tr_upd.rtts == 1

    # 3. Writable CTE: DELETE ... USING ... RETURNING -> INSERT ... SELECT in 1 RTT.
    purged = pg.cte(
        "purged",
        pg.delete(GuestReview)
        .using(Guest)
        .where(
            pg.and_(
                GuestReview.guest_id == Guest.guest_id,
                GuestReview.score >= Decimal("90.00"),
            )
        )
        .returning(GuestReview.title, GuestReview.score),
    )
    first_guest = await pool.one(
        pg.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc()).limit(1)
    )
    async with pool.trace() as tr_wcte:
        archived = await pool.all(
            pg.with_(
                purged,
                query=pg.insert(GuestReviewArchive)
                .from_select(
                    pg.select(purged).columns(
                        pg.lit(first_guest[0]),
                        purged[GuestReview.title],
                        purged[GuestReview.score],
                    ),
                    columns=(
                        GuestReviewArchive.guest_id,
                        GuestReviewArchive.title,
                        GuestReviewArchive.score,
                    ),
                )
                .returning(GuestReviewArchive.title, GuestReviewArchive.score),
            )
        )
    assert tr_wcte.rtts == 1
    print(
        f"dml ({tr_ins.rtts}+{tr_upd.rtts}+{tr_wcte.rtts} RTTs): "
        f"inserted={len(inserted)} boosted={len(boosted)} archived={[t for t, _s in archived]}"
    )
    # => dml (1+1+1 RTTs): inserted=2 boosted=0 archived=['Warm Mud Spa Guide']


async def deferrable_foreign_keys(pool: pg.Pool) -> None:
    # Self-referencing Region pair inserted in a single transaction: INITIALLY DEFERRED
    # validates the circular FK at COMMIT rather than per-statement.
    async with pool.transaction() as tx:
        await tx.execute(
            pg.insert_many(
                Region,
                [
                    Region(region_id=100, code="ALPHA", name="Alpha Ring", parent_region_id=200),
                    Region(region_id=200, code="BETA", name="Beta Ring", parent_region_id=100),
                ],
            )
        )
    pairs = await pool.all(
        pg.select(Region)
        .columns(Region.code, Region.parent_region_id)
        .where((Region.region_id == 100) | (Region.region_id == 200))
        .order_by(Region.region_id.asc())
    )
    print(f"deferrable fk: {pairs}")
    # => deferrable fk: [('ALPHA', 200), ('BETA', 100)]


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES, GuestReview, GuestReviewTag, GuestReviewArchive)
    await seed_lisbon_dorm(pool)
    guests = await pool.all(pg.select(Guest).order_by(Guest.guest_id.asc()))
    first, second = guests[0], guests[1]
    r1, _, r3 = await pool.all(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=first.guest_id,
                    title="Warm Mud Spa Guide",
                    body="A warm mud spa session followed by roasted peanuts.",
                    score=Decimal("92.00"),
                ),
                GuestReview(
                    guest_id=first.guest_id,
                    title="Sunset Terrace",
                    body="Quiet evening breeze over the Lisbon river.",
                    score=Decimal("68.00"),
                ),
                GuestReview(
                    guest_id=second.guest_id,
                    title="Mud Bath Checklist",
                    body="Bring extra towels for the morning mud bath.",
                    score=Decimal("84.00"),
                ),
            ],
        ).returning(GuestReview)
    )
    await pool.execute(
        pg.insert_many(
            GuestReviewTag,
            [
                GuestReviewTag(guest_review_id=r1.guest_review_id, tag="spa"),
                GuestReviewTag(guest_review_id=r1.guest_review_id, tag="peanuts"),
                GuestReviewTag(guest_review_id=r3.guest_review_id, tag="bath"),
            ],
        )
    )


async def run(pool: pg.Pool) -> None:
    await full_text_search(pool)
    await weighted_fts_and_templates(pool)
    await relational_review_tags(pool)
    await lateral_cte_and_pipe(pool)
    await ordered_and_percentile_aggregates(pool)
    await multi_table_dml_and_write_cte(pool)
    await deferrable_foreign_keys(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
