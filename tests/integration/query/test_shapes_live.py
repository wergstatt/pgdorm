"""Live PostgreSQL 18/19 integration tests for `pgd.Shape` CTEs, LATERAL, and table functions."""

import json
from dataclasses import dataclass
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.enums import LateralJoinKind
from pgdorm.testing import assert_wire, make_factory
from tests.test_support.dorm import Guest, GuestReview, Region


@dataclass(frozen=True, slots=True)
class CountryStatsDto:
    grp: str
    n: int
    top: Decimal | None


class CountryReviewStats(pgd.Shape):
    grp: pgd.Col[str]
    n: pgd.Col[int]
    top: pgd.Col[Decimal | None]


class CountryTierSummary(pgd.Shape):
    grp: pgd.Col[str]
    total_guests: pgd.Col[int]


class TopGuestReview(pgd.Shape):
    title: pgd.Col[str]
    score: pgd.Col[Decimal]


class UnnestedTag(pgd.Shape):
    tag: pgd.Col[str]
    ord: pgd.Col[int]


class PgOptionItem(pgd.Shape):
    option_name: pgd.Col[str]
    option_value: pgd.Col[str]


class RegionWalk(pgd.Shape):
    region_id: pgd.Col[int]
    code: pgd.Col[str]
    depth: pgd.Col[int]


class DeletedReviewShape(pgd.Shape):
    title: pgd.Col[str]
    score: pgd.Col[Decimal]


@pytest.mark.integration
async def test_shape_cte_chained_cte_alias_and_server_json_live(dorm_db: pgd.Pool) -> None:
    g_ke1, g_ke2, _g_pt = await make_factory(Guest).create_many(
        dorm_db,
        [
            {"email": "ke1@dorm.test", "first_name": "Kofi", "last_name": "KE"},
            {"email": "ke2@dorm.test", "first_name": "Amina", "last_name": "KE"},
            {"email": "pt1@dorm.test", "first_name": "Ines", "last_name": "PT"},
        ],
    )
    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {"guest": g_ke1, "title": "Spa", "body": "great", "score": Decimal("8.5")},
            {"guest": g_ke2, "title": "Pool", "body": "warm", "score": Decimal("9.5")},
        ],
    )

    stats_q = (
        pgd.select(Guest)
        .left_join(GuestReview)
        .columns(
            Guest.last_name.alias("grp"),
            pgd.fn.count(Guest.guest_id, distinct=True).alias("n"),
            pgd.fn.max(GuestReview.score).alias("top"),
        )
        .group_by(Guest.last_name)
    )
    per_country = pgd.cte(CountryReviewStats, stats_q)

    # 1. Direct tuple projection + WHERE (covers both n > 1 TRUE for KE and FALSE for PT) in 1 RTT
    q_all = (
        pgd.select(per_country)
        .columns(CountryReviewStats.grp, CountryReviewStats.n, CountryReviewStats.top)
        .order_by(CountryReviewStats.grp.asc())
    )
    async with assert_wire(dorm_db, rtts=1):
        rows_all = await dorm_db.all(q_all)
    assert rows_all == [("KE", 2, Decimal("9.5")), ("PT", 1, None)]

    q_filtered = (
        pgd.select(per_country)
        .columns(CountryReviewStats.grp, CountryReviewStats.n, CountryReviewStats.top)
        .where(CountryReviewStats.n > 1)
        .order_by(CountryReviewStats.grp.asc())
    )
    assert await dorm_db.all(q_filtered) == [("KE", 2, Decimal("9.5"))]

    # 2. DTO hydration (.into) and JsonMode.SERVER on Shape CTE
    dtos = await dorm_db.all(
        pgd.select(per_country).into(CountryStatsDto).order_by(CountryReviewStats.grp.asc())
    )
    assert dtos == [
        CountryStatsDto(grp="KE", n=2, top=Decimal("9.5")),
        CountryStatsDto(grp="PT", n=1, top=None),
    ]
    raw_json = await dorm_db.json(
        pgd.select(per_country).into(CountryStatsDto).order_by(CountryReviewStats.grp.asc())
    )
    parsed = json.loads(raw_json)
    assert [item["grp"] for item in parsed] == ["KE", "PT"]
    assert parsed[1]["top"] is None

    # 3. Chained CTE + same Shape used twice via CountryReviewStats.alias("peer_stats")
    summary_cte = pgd.cte(
        CountryTierSummary,
        pgd.select(per_country).columns(
            CountryReviewStats.grp,
            CountryReviewStats.n.alias("total_guests"),
        ),
    )
    peer_shape = CountryReviewStats.alias("peer_stats")
    peer_cte = pgd.cte(peer_shape, stats_q)
    chained_rows = await dorm_db.all(
        pgd.select(summary_cte)
        .join(peer_cte, on=CountryTierSummary.grp == peer_shape.grp)
        .columns(
            CountryTierSummary.grp,
            CountryTierSummary.total_guests,
            peer_cte[CountryReviewStats.top],
        )
        .order_by(CountryTierSummary.grp.asc())
    )
    assert chained_rows == [("KE", 2, Decimal("9.5")), ("PT", 1, None)]


@pytest.mark.integration
async def test_shape_lateral_recursive_writable_cte_and_func_live(dorm_db: pgd.Pool) -> None:
    g_a, _g_b = await make_factory(Guest).create_many(
        dorm_db,
        [
            {"email": "lat_a@dorm.test", "first_name": "Ada"},
            {"email": "lat_b@dorm.test", "first_name": "Bram"},
        ],
        last_name="Lateral",
    )
    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {"guest": g_a, "title": "First", "body": "ok", "score": Decimal("7.0")},
            {"guest": g_a, "title": "Best", "body": "top", "score": Decimal("9.8")},
        ],
    )

    # 1. Correlated LEFT JOIN LATERAL + aliased second LATERAL using the same Shape
    best_lat = pgd.lateral(
        pgd.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .where(GuestReview.guest_id == Guest.guest_id)
        .order_by(GuestReview.score.desc())
        .limit(1),
        TopGuestReview,
    )
    low_shape = TopGuestReview.alias("lowest_review")
    low_lat = pgd.lateral(
        pgd.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .where(GuestReview.guest_id == Guest.guest_id)
        .order_by(GuestReview.score.asc())
        .limit(1),
        low_shape,
    )
    lat_rows = await dorm_db.all(
        pgd.select(Guest)
        .join_lateral(best_lat)
        .join_lateral(low_lat, kind=LateralJoinKind.LEFT)
        .columns(
            Guest.first_name,
            TopGuestReview.title,
            TopGuestReview.score,
            low_lat[TopGuestReview.title],
        )
        .order_by(Guest.first_name.asc())
    )
    assert lat_rows == [
        ("Ada", "Best", Decimal("9.8"), "First"),
        ("Bram", None, None, None),
    ]

    # 2. Recursive CTE with Shape walking Region tree
    r_root = await dorm_db.one(pgd.insert(Region(code="AF", name="Africa")).returning(Region))
    r_child = await dorm_db.one(
        pgd.insert(
            Region(code="EAF", name="East Africa", parent_region_id=r_root.region_id)
        ).returning(Region)
    )
    walk = pgd.recursive_cte(
        RegionWalk,
        base=pgd.select(Region)
        .columns(Region.region_id, Region.code, pgd.lit(0).alias("depth"))
        .where(Region.parent_region_id.is_null()),
        step=lambda r: (
            pgd.select(Region)
            .join_cte(r, Region.parent_region_id, RegionWalk.region_id)
            .columns(Region.region_id, Region.code, (RegionWalk.depth + 1).alias("depth"))
        ),
    )
    walk_rows = await dorm_db.all(
        pgd.select(walk).columns(RegionWalk.code, RegionWalk.depth).order_by(RegionWalk.depth.asc())
    )
    assert walk_rows == [("AF", 0), ("EAF", 1)]
    assert r_child.parent_region_id == r_root.region_id

    # 3. Writable CTE (DELETE ... RETURNING) with Shape
    removed = pgd.cte(
        DeletedReviewShape,
        pgd.delete(GuestReview)
        .where(GuestReview.score < Decimal("8.0"))
        .returning(GuestReview.title, GuestReview.score),
    )
    removed_rows = await dorm_db.all(
        pgd.with_(
            removed,
            query=pgd.select(removed).columns(DeletedReviewShape.title, DeletedReviewShape.score),
        ).allow_unprobeable(reason="writable CTE mutates rows")
    )
    assert removed_rows == [("First", Decimal("7.0"))]

    # 4. select_from_func with Shape and columns= (unnest WITH ORDINALITY + pg_options_to_table)
    tag_base_q = pgd.select_from_func(
        pgd.func("unnest", pgd.lit(["alpha", "beta", "gamma"], pg_type=list[str])),
        UnnestedTag,
        with_ordinality=True,
    )
    assert await dorm_db.all(
        tag_base_q.columns(UnnestedTag.tag, UnnestedTag.ord).order_by(UnnestedTag.ord.asc())
    ) == [("alpha", 1), ("beta", 2), ("gamma", 3)]
    assert await dorm_db.all(
        tag_base_q.columns(UnnestedTag.tag, UnnestedTag.ord)
        .where(UnnestedTag.ord >= 2)
        .order_by(UnnestedTag.ord.asc())
    ) == [("beta", 2), ("gamma", 3)]
    tagged_ord = UnnestedTag.alias("tagged_ord")
    tag_cte = pgd.cte(tagged_ord, tag_base_q)
    tag_q = (
        pgd.select(tag_cte)
        .columns(tagged_ord.tag, tagged_ord.ord)
        .where(tagged_ord.ord >= 2)
        .order_by(tagged_ord.ord.asc())
    )
    assert await dorm_db.all(tag_q) == [("beta", 2), ("gamma", 3)]

    cols_fn = pgd.select_from_func(
        pgd.func("unnest", pgd.lit(["alpha", "beta", "gamma"], pg_type=list[str])),
        alias="u_cols",
        columns=[("val", str)],
        with_ordinality=True,
    )
    assert await dorm_db.all(
        cols_fn.columns(cols_fn.col("val", str), cols_fn.col("ord", int))
        .where(cols_fn.col("ord", int) >= 2)
        .order_by(cols_fn.col("ord", int).asc())
    ) == [("beta", 2), ("gamma", 3)]

    opt_q = (
        pgd.select_from_func(
            pgd.func(
                "pg_options_to_table",
                pgd.lit(["fillfactor=90", "autovacuum_enabled=true"], pg_type=list[str]),
            ),
            PgOptionItem,
        )
        .columns(PgOptionItem.option_name, PgOptionItem.option_value)
        .order_by(PgOptionItem.option_name.asc())
    )
    assert await dorm_db.all(opt_q) == [
        ("autovacuum_enabled", "true"),
        ("fillfactor", "90"),
    ]

    # 5. Pool.create_all rejects pgd.Shape at runtime with a clear TypeError
    with pytest.raises(TypeError, match="create_all\\(\\) expects Table classes or Registry"):
        await dorm_db.create_all(CountryReviewStats)  # ty: ignore[invalid-argument-type]
