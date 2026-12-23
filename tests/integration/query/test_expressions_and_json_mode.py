import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, GuestReview, GuestReviewArchive, Region, Room
from tests.test_support.factories import create_dorm_schema, seed_full_dorm


async def _seed_docs(dorm_db: pg.Pool) -> tuple[Guest, Guest]:
    guests = await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="rust-pg@dorm.test",
                    first_name="rust-pg",
                    last_name="systems",
                    peanut_points=4,
                    birth_date=date(2026, 5, 1),
                ),
                Guest(
                    email="python-typing@dorm.test",
                    first_name="python-typing",
                    last_name="systems",
                    peanut_points=2,
                    birth_date=date(2026, 5, 3),
                ),
            ],
        ).returning(Guest)
    )
    g1, g2 = guests
    await dorm_db.insert_many(
        [
            GuestReview(
                guest_id=g1.guest_id,
                title="rust-pg",
                body="Rust and PostgreSQL 18 Wire Protocol",
                score=Decimal("25.50"),
            ),
            GuestReview(
                guest_id=g2.guest_id,
                title="python-typing",
                body="Typed Python ORM Queries",
                score=Decimal("10.00"),
            ),
        ]
    )
    return g1, g2


async def test_server_side_json_mode_and_json_object_chunking(dorm_db: pg.Pool) -> None:
    await _seed_docs(dorm_db)
    q = (
        pg.select(Guest)
        .columns(Guest.first_name, Guest.last_name, Guest.peanut_points)
        .order_by(Guest.guest_id.asc())
        .tag("docs.list")
    )

    async with dorm_db.trace() as tr:
        client_bytes = await dorm_db.json(q, mode=pg.enums.JsonMode.CLIENT)
        server_bytes = await dorm_db.json(q, mode=pg.enums.JsonMode.SERVER)
    assert tr.rtts == 2
    assert json.loads(server_bytes) == json.loads(client_bytes)
    assert len(json.loads(server_bytes)) == 2

    # Empty result returns b"[]" in server mode
    empty_bytes = await dorm_db.json(
        pg.select(Guest).where(Guest.peanut_points < 0), mode=pg.enums.JsonMode.SERVER
    )
    assert json.loads(empty_bytes) == []

    # json_one(JsonMode.SERVER): 1 row ok, 0 -> NoResultError, >1 -> MultipleResultsError
    one_q = (
        pg.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .where(Guest.first_name == "rust-pg")
    )
    assert json.loads(await dorm_db.json_one(one_q, mode=pg.enums.JsonMode.SERVER)) == json.loads(
        await dorm_db.json_one(one_q, mode=pg.enums.JsonMode.CLIENT)
    )
    with pytest.raises(pg.NoResultError):
        await dorm_db.json_one(
            pg.select(Guest).where(Guest.peanut_points < 0), mode=pg.enums.JsonMode.SERVER
        )
    with pytest.raises(pg.MultipleResultsError):
        await dorm_db.json_one(q, mode=pg.enums.JsonMode.SERVER)

    # DML with RETURNING works in server mode; DML without RETURNING raises QueryBuildError
    ins_ret = (
        pg.insert(Region)
        .values(Region(code="DML-JSON", name="7"))
        .returning(Region.code, Region.name)
    )
    dml_obj = json.loads(await dorm_db.json_one(ins_ret, mode=pg.enums.JsonMode.SERVER))
    assert dml_obj == {"code": "DML-JSON", "name": "7"}

    with pytest.raises(pg.QueryBuildError, match="returning"):
        await dorm_db.json(
            pg.delete(GuestReview).where(GuestReview.title == "rust-pg"),
            mode=pg.enums.JsonMode.SERVER,
        )
    with pytest.raises(TypeError, match="JsonMode"):
        await dorm_db.json(q, mode="bogus")  # ty: ignore[invalid-argument-type]

    # Transaction & ReadPool support mode=pg.enums.JsonMode.SERVER
    async with dorm_db.transaction() as tx:
        tx_rows = json.loads(await tx.json(q, mode=pg.enums.JsonMode.SERVER))
        assert len(tx_rows) == 2
    async with dorm_db.read_only() as ro:
        ro_one = json.loads(await ro.json_one(one_q, mode=pg.enums.JsonMode.SERVER))
        assert ro_one["first_name"] == "rust-pg"

    # pg.json_object with <=50 and 60 (>50 auto-chunked) fields
    small_obj = (
        await dorm_db.one(
            pg.select(Guest)
            .columns(pg.json_object(slug=Guest.first_name, qty=Guest.peanut_points))
            .where(Guest.first_name == "rust-pg")
        )
    )[0]
    assert small_obj == {"slug": "rust-pg", "qty": 4}

    many_fields = {f"k{i}": i for i in range(60)}
    big_obj = (await dorm_db.one(pg.select_expr(pg.json_object(**many_fields))))[0]
    assert isinstance(big_obj, dict)
    assert len(big_obj) == 60
    assert big_obj["k0"] == 0
    assert big_obj["k59"] == 59


async def test_insert_from_select_and_pipeline_live(dorm_db: pg.Pool) -> None:
    await _seed_docs(dorm_db)
    inserted = await dorm_db.all(
        pg.insert(Region)
        .from_select(
            pg.select(Guest)
            .columns(
                pg.func("left", Guest.first_name, pg.cast(pg.lit(8), pg.Int4), returns=str),
                Guest.first_name,
            )
            .where(Guest.peanut_points >= 2),
            columns=[Region.code, Region.name],
        )
        .returning(Region)
    )
    assert {r.name for r in inserted} == {"rust-pg", "python-typing"}

    # ON CONFLICT DO UPDATE with parameter renumbering across SELECT + WHERE
    updated = await dorm_db.all(
        pg.insert(Guest)
        .from_select(
            pg.select(Guest)
            .columns(
                Guest.email,
                Guest.first_name,
                Guest.last_name,
                Guest.peanut_points + 10,
            )
            .where(Guest.first_name == "rust-pg"),
            columns=[
                Guest.email,
                Guest.first_name,
                Guest.last_name,
                Guest.peanut_points,
            ],
        )
        .on_conflict_do_update(
            Guest.email,
            by_name=True,
            where=Guest.peanut_points < 10,
        )
        .returning(Guest.first_name, Guest.peanut_points, Guest.full_name)
    )
    assert updated == [("rust-pg", 14, "rust-pg systems")]

    # Pipeline compatibility
    async with dorm_db.pipeline() as pipe:
        h = pipe.add(
            pg.insert(Guest)
            .from_select(
                pg.select(Guest).columns(
                    Guest.email,
                    Guest.first_name,
                    Guest.last_name,
                    Guest.peanut_points,
                ),
                columns=[
                    Guest.email,
                    Guest.first_name,
                    Guest.last_name,
                    Guest.peanut_points,
                ],
            )
            .on_conflict_do_nothing(Guest.email)
            .returning(Guest.email)
        )
    assert h.all() == []


async def test_mixed_arithmetic_fts_jsonpath_whole_row_cte_and_eight_cols(
    dorm_db: pg.Pool,
) -> None:
    await _seed_docs(dorm_db)

    # Mixed-type & nullable arithmetic + temporal arithmetic
    total_qty = pg.sum(Guest.peanut_points)
    dur = pg.lit(timedelta(minutes=30))
    base_ts = pg.lit(datetime(2026, 5, 1, 9, 0, tzinfo=UTC))
    arith_row = await dorm_db.one(
        pg.select(GuestReview)
        .join(Guest)
        .columns(
            GuestReview.score * Guest.peanut_points,
            base_ts + Guest.peanut_points * dur,
            Guest.birth_date + 5,
            dur * 2,
            2 * dur,
        )
        .where((GuestReview.score > Decimal(20)) & (GuestReview.title == "rust-pg"))
    )
    assert arith_row[0] == Decimal("102.00")
    assert arith_row[1] == datetime(2026, 5, 1, 11, 0, tzinfo=UTC)
    assert arith_row[2] == date(2026, 5, 6)
    assert arith_row[3] == timedelta(hours=1)
    assert arith_row[4] == timedelta(hours=1)

    agg_row = await dorm_db.one(
        pg.select(GuestReview)
        .join(Guest)
        .columns(total_qty + 10, pg.sum(GuestReview.score) / Decimal(2))
    )
    assert agg_row[0] == 16
    assert agg_row[1] == Decimal("17.75")

    # Full-text search: tsvector @@ tsquery, to_tsvector, websearch_to_tsquery, ts_rank
    q_ts = pg.websearch_to_tsquery("rust postgresql", config="english")
    vec = pg.to_tsvector(GuestReview.body, config="english")
    fts_rows = await dorm_db.all(
        pg.select(GuestReview)
        .columns(
            GuestReview.title,
            pg.ts_rank(vec, q_ts),
            pg.ts_rank_cd(vec, q_ts),
        )
        .where(vec.ts_match(q_ts))
    )
    assert len(fts_rows) == 1
    assert fts_rows[0][0] == "rust-pg"
    assert fts_rows[0][1] > 0.0
    assert fts_rows[0][2] > 0.0

    # Weighted full-text search: setweight() + tsvector_concat() ranks title ('A') above body ('D')
    weighted_vec = pg.tsvector_concat(
        pg.setweight(pg.to_tsvector(GuestReview.title, config="english"), "A"),
        pg.setweight(pg.to_tsvector(GuestReview.body, config="english"), pg.enums.LexemeWeight.D),
    )
    weighted_rows = await dorm_db.all(
        pg.select(GuestReview)
        .columns(GuestReview.title, pg.ts_rank(weighted_vec, q_ts))
        .where(weighted_vec.ts_match(q_ts))
    )
    assert len(weighted_rows) == 1
    assert weighted_rows[0][1] > fts_rows[0][1]

    # Whole-row references: row_to_json(Table) & to_jsonb(alias)
    d_alias = Guest.alias("d")
    whole_row = await dorm_db.one(
        pg.select(d_alias)
        .columns(pg.row_to_json(d_alias), pg.to_jsonb(d_alias))
        .where(d_alias.first_name == "rust-pg")
    )
    assert isinstance(whole_row[0], dict)
    assert whole_row[0]["first_name"] == "rust-pg"
    assert isinstance(whole_row[1], dict)
    assert whole_row[1]["peanut_points"] == 4

    # Multi-column join_cte
    cnt = pg.count().alias("cnt")
    by_cat_slug = pg.cte(
        "by_cat_slug",
        pg.select(Guest)
        .columns(Guest.last_name, Guest.first_name, cnt)
        .group_by(Guest.last_name, Guest.first_name),
    )
    joined_cte = await dorm_db.all(
        pg.with_(
            by_cat_slug,
            query=pg.select(Guest)
            .columns(Guest.first_name, by_cat_slug[cnt])
            .join_cte(
                by_cat_slug,
                on=[
                    (Guest.last_name, by_cat_slug[Guest.last_name]),
                    (Guest.first_name, "first_name"),
                ],
            )
            .order_by(Guest.first_name.asc()),
        )
    )
    assert joined_cte == [("python-typing", 1), ("rust-pg", 1)]

    # 8-column typed Select.columns(...)
    row8 = await dorm_db.one(
        pg.select(Guest)
        .columns(
            Guest.guest_id,
            Guest.public_id,
            Guest.email,
            Guest.first_name,
            Guest.last_name,
            Guest.peanut_points,
            Guest.marketing_opt_in,
            Guest.created_at,
        )
        .where(Guest.first_name == "rust-pg")
    )
    assert row8[3] == "rust-pg"
    assert row8[5] == 4
    assert row8[6] is False


async def test_guest_reviews_full_text_search_and_archive(pg_db: TestDB) -> None:
    await create_dorm_schema(pg_db)
    seed = await seed_full_dorm(pg_db)
    jumbo, pip = seed.guests[0], seed.guests[1]
    await pg_db.execute(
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
    hits = await pg_db.all(
        pg.select(GuestReview).columns(GuestReview.title).where(vec.ts_match(spa))
    )
    assert hits == [("Warm Mud Spa",)]

    archived = await pg_db.all(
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

    # Typed array mutation helpers on Room.amenities (append, prepend, cat, remove, replace)
    room_id = seed.rooms[0].room_id
    updated = await pg_db.one(
        pg.update(Room)
        .where(Room.room_id == room_id)
        .set(
            amenities=Room.amenities.array_append("mud_spa")
            .array_prepend("featured")
            .array_cat(["skylight", "draft"])
            .array_remove("draft")
            .array_replace("mud_spa", "warm_mud_spa")
        )
        .returning(Room.amenities)
    )
    assert updated[0][0] == "featured"
    assert "warm_mud_spa" in updated[0]
    assert "skylight" in updated[0]
    assert "draft" not in updated[0]
    assert "mud_spa" not in updated[0]

    prep_append = pg.prepare(
        pg.update(Room)
        .where(Room.room_id == pg.param("rid", int))
        .set(amenities=Room.amenities.array_append(pg.param("tag", str)))
        .returning(Room.amenities)
    )
    after_prep = await pg_db.one(prep_append.bind(rid=room_id, tag="hammock"))
    assert after_prep[0][-1] == "hammock"

    # PEP 750 t-string helpers: concat_template + wildcard-safe like_template/ilike_template
    label_row = await pg_db.one(
        pg.select(Guest)
        .columns(pg.concat_template(t"{Guest.first_name} {Guest.last_name} <{Guest.email}>"))
        .where(Guest.guest_id == jumbo.guest_id)
    )
    assert label_row[0] == f"{jumbo.first_name} {jumbo.last_name} <{jumbo.email}>"

    # Wildcard characters inside interpolated values are matched literally, never as wildcards.
    special = await pg_db.one(
        pg.insert(Guest)
        .values(email="100%_vip@dorm.test", first_name="Percy", last_name="Wild")
        .returning(Guest)
    )
    needle = "100%_vip"
    matched_ids = await pg_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id)
        .where(Guest.email.ilike_template(t"{needle}%@DORM.%"))
    )
    assert matched_ids == [(special.guest_id,)]
    # A non-matching literal containing '_' does NOT match normal emails like jumbo's.
    unmatched = await pg_db.all(
        pg.select(Guest).columns(Guest.guest_id).where(Guest.email.like_template(t"{'100%'}@%"))
    )
    assert unmatched == []
