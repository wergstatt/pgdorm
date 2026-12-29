import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    TestDB,
    anything,
    assert_matches,
    contains,
    create,
    gt,
    has_length,
    instance_of,
    make_factory,
)
from tests.test_support.dorm import (
    Booking,
    Charge,
    Dormitory,
    Guest,
    GuestReview,
    GuestReviewArchive,
    Region,
    Room,
)
from tests.test_support.factories import create_dorm_schema, seed_full_dorm


async def _seed_docs(dorm_db: pgd.Pool) -> tuple[Guest, Guest]:
    g1, g2 = await make_factory(Guest).create_many(
        dorm_db,
        [
            {
                "email": "rust-pg@dorm.test",
                "first_name": "rust-pg",
                "peanut_points": 4,
                "birth_date": date(2026, 5, 1),
            },
            {
                "email": "python-typing@dorm.test",
                "first_name": "python-typing",
                "peanut_points": 2,
                "birth_date": date(2026, 5, 3),
            },
        ],
        last_name="systems",
    )
    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {
                "guest": g1,
                "title": "rust-pg",
                "body": "Rust and PostgreSQL 18 Wire Protocol",
                "score": Decimal("25.50"),
            },
            {
                "guest": g2,
                "title": "python-typing",
                "body": "Typed Python ORM Queries",
                "score": Decimal("10.00"),
            },
        ],
    )
    return g1, g2


async def test_server_side_json_mode_and_json_object_chunking(dorm_db: pgd.Pool) -> None:
    await _seed_docs(dorm_db)
    q = (
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.last_name, Guest.peanut_points)
        .order_by(Guest.guest_id.asc())
        .tag("docs.list")
    )

    async with dorm_db.trace() as tr:
        client_bytes = await dorm_db.json(q, mode=pgd.enums.JsonMode.CLIENT)
        server_bytes = await dorm_db.json(q, mode=pgd.enums.JsonMode.SERVER)
    assert tr.rtts == 2
    assert json.loads(server_bytes) == json.loads(client_bytes)
    assert len(json.loads(server_bytes)) == 2

    # Empty result returns b"[]" in server mode
    empty_bytes = await dorm_db.json(
        pgd.select(Guest).where(Guest.peanut_points < 0), mode=pgd.enums.JsonMode.SERVER
    )
    assert json.loads(empty_bytes) == []

    # json_one(JsonMode.SERVER): 1 row ok, 0 -> NoResultError, >1 -> MultipleResultsError
    one_q = (
        pgd.select(Guest)
        .columns(Guest.first_name, Guest.peanut_points)
        .where(Guest.first_name == "rust-pg")
    )
    assert json.loads(await dorm_db.json_one(one_q, mode=pgd.enums.JsonMode.SERVER)) == json.loads(
        await dorm_db.json_one(one_q, mode=pgd.enums.JsonMode.CLIENT)
    )
    with pytest.raises(pgd.errors.NoResultError):
        await dorm_db.json_one(
            pgd.select(Guest).where(Guest.peanut_points < 0), mode=pgd.enums.JsonMode.SERVER
        )
    with pytest.raises(pgd.errors.MultipleResultsError):
        await dorm_db.json_one(q, mode=pgd.enums.JsonMode.SERVER)

    # DML with RETURNING works in server mode; DML without RETURNING raises QueryBuildError
    ins_ret = (
        pgd.insert(Region)
        .values(Region(code="DML-JSON", name="7"))
        .returning(Region.code, Region.name)
    )
    dml_obj = json.loads(await dorm_db.json_one(ins_ret, mode=pgd.enums.JsonMode.SERVER))
    assert dml_obj == {"code": "DML-JSON", "name": "7"}

    with pytest.raises(pgd.errors.QueryBuildError, match="returning"):
        await dorm_db.json(
            pgd.delete(GuestReview).where(GuestReview.title == "rust-pg"),
            mode=pgd.enums.JsonMode.SERVER,
        )
    with pytest.raises(TypeError, match="JsonMode"):
        await dorm_db.json(q, mode="bogus")  # ty: ignore[invalid-argument-type]

    # Transaction & ReadPool support mode=pg.enums.JsonMode.SERVER (and default to SERVER)
    async with dorm_db.transaction() as tx:
        tx_rows = json.loads(await tx.json(q, mode=pgd.enums.JsonMode.SERVER))
        assert len(tx_rows) == 2
        assert json.loads(await tx.json(q)) == tx_rows
    async with dorm_db.read_only() as ro:
        ro_one = json.loads(await ro.json_one(one_q, mode=pgd.enums.JsonMode.SERVER))
        assert ro_one["first_name"] == "rust-pg"
        assert json.loads(await ro.json_one(one_q)) == ro_one

    # Flat .into(PydanticDto) with Field(alias=...) matches between SERVER (default) and CLIENT
    from pydantic import BaseModel, Field

    class _GuestAliasedDto(BaseModel):
        given_name: str = Field(alias="first_name")
        points: int = Field(alias="peanut_points")

    dto_q = pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_GuestAliasedDto)
    dto_server = json.loads(await dorm_db.json(dto_q))
    dto_client = json.loads(await dorm_db.json(dto_q, mode=pgd.enums.JsonMode.CLIENT))
    assert dto_server == dto_client
    assert dto_server[0] == {"given_name": "rust-pg", "points": 4}

    # pg.json_object with <=50 and 60 (>50 auto-chunked) fields
    small_obj = (
        await dorm_db.one(
            pgd.select(Guest)
            .columns(pgd.fn.json_object(slug=Guest.first_name, qty=Guest.peanut_points))
            .where(Guest.first_name == "rust-pg")
        )
    )[0]
    assert small_obj == {"slug": "rust-pg", "qty": 4}

    many_fields = {f"k{i}": i for i in range(60)}
    big_obj = (await dorm_db.one(pgd.select_expr(pgd.fn.json_object(**many_fields))))[0]
    assert_matches(big_obj, instance_of(dict) & has_length(60) & {"k0": 0, "k59": 59})


async def test_insert_from_select_and_pipeline_live(dorm_db: pgd.Pool) -> None:
    await _seed_docs(dorm_db)
    inserted = await dorm_db.all(
        pgd.insert(Region)
        .from_select(
            pgd.select(Guest)
            .columns(
                pgd.func(
                    "left", Guest.first_name, pgd.cast(pgd.lit(8), pgd.types.Int4), returns=str
                ),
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
        pgd.insert(Guest)
        .from_select(
            pgd.select(Guest)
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
            pgd.insert(Guest)
            .from_select(
                pgd.select(Guest).columns(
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
    dorm_db: pgd.Pool,
) -> None:
    await _seed_docs(dorm_db)

    # Mixed-type & nullable arithmetic + temporal arithmetic
    total_qty = pgd.fn.sum(Guest.peanut_points)
    dur = pgd.lit(timedelta(minutes=30))
    base_ts = pgd.lit(datetime(2026, 5, 1, 9, 0, tzinfo=UTC))
    arith_row = await dorm_db.one(
        pgd.select(GuestReview)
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
    assert arith_row == (
        Decimal("102.00"),
        datetime(2026, 5, 1, 11, 0, tzinfo=UTC),
        date(2026, 5, 6),
        timedelta(hours=1),
        timedelta(hours=1),
    )

    agg_row = await dorm_db.one(
        pgd.select(GuestReview)
        .join(Guest)
        .columns(total_qty + 10, pgd.fn.sum(GuestReview.score) / Decimal(2))
    )
    assert agg_row == (16, Decimal("17.75"))

    # Full-text search: tsvector @@ tsquery, to_tsvector, websearch_to_tsquery, ts_rank
    q_ts = pgd.fn.websearch_to_tsquery("rust postgresql", config="english")
    vec = pgd.fn.to_tsvector(GuestReview.body, config="english")
    fts_rows = await dorm_db.all(
        pgd.select(GuestReview)
        .columns(
            GuestReview.title,
            pgd.fn.ts_rank(vec, q_ts),
            pgd.fn.ts_rank_cd(vec, q_ts),
        )
        .where(vec.ts_match(q_ts))
    )
    assert_matches(fts_rows, [("rust-pg", gt(0.0), gt(0.0))])

    # Weighted full-text search: setweight() + tsvector_concat() ranks title ('A') above body ('D')
    weighted_vec = pgd.fn.tsvector_concat(
        pgd.fn.setweight(pgd.fn.to_tsvector(GuestReview.title, config="english"), "A"),
        pgd.fn.setweight(
            pgd.fn.to_tsvector(GuestReview.body, config="english"), pgd.enums.LexemeWeight.D
        ),
    )
    weighted_rows = await dorm_db.all(
        pgd.select(GuestReview)
        .columns(GuestReview.title, pgd.fn.ts_rank(weighted_vec, q_ts))
        .where(weighted_vec.ts_match(q_ts))
    )
    assert_matches(weighted_rows, [(anything(), gt(fts_rows[0][1]))])

    # Whole-row references: row_to_json(Table) & to_jsonb(alias)
    d_alias = Guest.alias("d")
    whole_row = await dorm_db.one(
        pgd.select(d_alias)
        .columns(pgd.fn.row_to_json(d_alias), pgd.fn.to_jsonb(d_alias))
        .where(d_alias.first_name == "rust-pg")
    )
    assert_matches(
        whole_row,
        (
            instance_of(dict, first_name="rust-pg"),
            instance_of(dict, peanut_points=4),
        ),
    )

    # Multi-column join_cte
    cnt = pgd.fn.count().alias("cnt")
    by_cat_slug = pgd.cte(
        "by_cat_slug",
        pgd.select(Guest)
        .columns(Guest.last_name, Guest.first_name, cnt)
        .group_by(Guest.last_name, Guest.first_name),
    )
    joined_cte = await dorm_db.all(
        pgd.with_(
            by_cat_slug,
            query=pgd.select(Guest)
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
        pgd.select(Guest)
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
    await make_factory(GuestReview).create_many(
        pg_db,
        [
            {
                "guest": jumbo,
                "title": "Warm Mud Spa",
                "body": "The warm mud spa soothed my tired feet.",
                "score": Decimal("92.00"),
            },
            {
                "guest": pip,
                "title": "Noisy Pipes",
                "body": "The water pipes rattled all night long.",
                "score": Decimal("41.00"),
            },
        ],
    )
    vec = pgd.fn.to_tsvector(GuestReview.body, config="english")
    spa = pgd.fn.websearch_to_tsquery("mud spa", config="english")
    hits = await pg_db.all(
        pgd.select(GuestReview).columns(GuestReview.title).where(vec.ts_match(spa))
    )
    assert hits == [("Warm Mud Spa",)]

    archived = await pg_db.all(
        pgd.insert(GuestReviewArchive)
        .from_select(
            pgd.select(GuestReview)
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
        pgd.update(Room)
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
    assert_matches(
        updated[0],
        contains("warm_mud_spa") & contains("skylight") & ~contains("draft") & ~contains("mud_spa"),
    )

    prep_append = pgd.prepare(
        pgd.update(Room)
        .where(Room.room_id == pgd.param("rid", int))
        .set(amenities=Room.amenities.array_append(pgd.param("tag", str)))
        .returning(Room.amenities)
    )
    after_prep = await pg_db.one(prep_append.bind(rid=room_id, tag="hammock"))
    assert after_prep[0][-1] == "hammock"

    # PEP 750 t-string helpers: concat_template + wildcard-safe like_template/ilike_template
    label_row = await pg_db.one(
        pgd.select(Guest)
        .columns(pgd.fn.concat_template(t"{Guest.first_name} {Guest.last_name} <{Guest.email}>"))
        .where(Guest.guest_id == jumbo.guest_id)
    )
    assert label_row[0] == f"{jumbo.first_name} {jumbo.last_name} <{jumbo.email}>"

    # Wildcard characters inside interpolated values are matched literally, never as wildcards.
    special = await create(
        pg_db, Guest, email="100%_vip@dorm.test", first_name="Percy", last_name="Wild"
    )
    needle = "100%_vip"
    matched_ids = await pg_db.all(
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .where(Guest.email.ilike_template(t"{needle}%@DORM.%"))
    )
    assert matched_ids == [(special.guest_id,)]
    # A non-matching literal containing '_' does NOT match normal emails like jumbo's.
    unmatched = await pg_db.all(
        pgd.select(Guest).columns(Guest.guest_id).where(Guest.email.like_template(t"{'100%'}@%"))
    )
    assert unmatched == []


async def test_server_json_include_unprojected_on_and_distinct_parity(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _ChargeOnBrief:
        charge_id: int
        description: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingOnUnproj:
        booking_id: int
        charges: list[_ChargeOnBrief]

    on_unproj_q = (
        pgd.select(Booking)
        .include(
            Charge,
            alias="charges",
            on=(Charge.booking_id == Booking.booking_id) & (Booking.dormitory_id > 0),
            order_by=(Charge.charge_id.asc(),),
        )
        .order_by(Booking.booking_id.asc())
        .into(_BookingOnUnproj)
    )
    assert json.loads(
        await dorm_db.json(on_unproj_q, mode=pgd.enums.JsonMode.SERVER)
    ) == json.loads(await dorm_db.json(on_unproj_q, mode=pgd.enums.JsonMode.CLIENT))

    await dorm_db.execute(
        pgd.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="DUP1",
                    name="Dup Dorm 1",
                    city="DupCity",
                    country="PT",
                    timezone="UTC",
                    opened_on=date(2026, 1, 1),
                ),
                Dormitory(
                    code="DUP2",
                    name="Dup Dorm 2",
                    city="DupCity",
                    country="PT",
                    timezone="UTC",
                    opened_on=date(2026, 1, 1),
                ),
            ],
        )
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomNum:
        room_id: int
        number: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormCityRooms:
        city: str
        rooms: list[_RoomNum]

    distinct_inc_q = (
        pgd.select(Dormitory)
        .distinct()
        .where(Dormitory.city == "DupCity")
        .include(Room, alias="rooms", order_by=(Room.room_id.asc(),))
        .order_by(Dormitory.city.asc())
        .into(_DormCityRooms)
    )
    srv_dist = json.loads(await dorm_db.json(distinct_inc_q, mode=pgd.enums.JsonMode.SERVER))
    cli_dist = json.loads(await dorm_db.json(distinct_inc_q, mode=pgd.enums.JsonMode.CLIENT))
    assert srv_dist == [{"city": "DupCity", "rooms": []}]
    assert srv_dist == cli_dist
