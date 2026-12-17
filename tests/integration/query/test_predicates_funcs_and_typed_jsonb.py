from dataclasses import dataclass
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.model import InfixOp, int4
from pgdorm.query import (
    array_agg,
    avg,
    bool_and,
    bool_or,
    count,
    jsonb_agg,
    select_from_func,
    string_agg,
    ts_headline,
)
from pgdorm.query import max as pg_max
from pgdorm.query import min as pg_min
from pgdorm.query import sum as pg_sum
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, GuestReview, Species, StageGuestFeed
from tests.test_support.model_fixtures import (
    AuditTag,
    ClickPayload,
    MemberProfile,
    ProfilePrefs,
    ViewPayload,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestReviewsView:
    first_name: str
    guest_review: list[GuestReview]


@dataclass(frozen=True, kw_only=True, slots=True)
class SeriesItem:
    n: int


@dataclass(frozen=True, kw_only=True, slots=True)
class KvItem:
    key: str
    value: str


STARTS_WITH = InfixOp("^@", returns=bool)


async def test_bare_bool_predicates_order_by_expr_and_dml_live(dorm_db: TestDB) -> None:
    ada = await dorm_db.one(
        pg.insert(Guest)
        .values(
            email="ada@dorm.test",
            first_name=pg.func("initcap", "ada"),
            last_name="Tusk",
            peanut_points=pg.lit(20) + 5,
            extra_peanuts=True,
            mud_bath_access=True,
        )
        .returning(Guest)
    )
    assert ada.first_name == "Ada"
    assert ada.peanut_points == 25

    bob = await dorm_db.one(
        pg.insert(Guest)
        .values(
            email="bob@dorm.test",
            first_name="Bob",
            last_name="Tusk",
            peanut_points=10,
            extra_peanuts=False,
            mud_bath_access=True,
        )
        .returning(Guest)
    )

    await dorm_db.insert_many(
        [
            GuestReview(
                guest_id=ada.guest_id,
                title="Warm Mud",
                body="The warm mud bath and elephant spa were wonderful.",
                score=Decimal("95.00"),
                featured=True,
            ),
            GuestReview(
                guest_id=ada.guest_id,
                title="Draft Note",
                body="Quiet hallway near the south wing.",
                score=Decimal("70.00"),
                featured=False,
            ),
            GuestReview(
                guest_id=bob.guest_id,
                title="Soft Hay",
                body="Fresh hay every morning.",
                score=Decimal("88.00"),
                featured=True,
            ),
        ]
    )

    # Bare Col[bool] in where, having, aggregates, include, and bare Expr in order_by
    vip_names = await dorm_db.scalars(
        pg.select(Guest)
        .columns(Guest.first_name)
        .where(Guest.extra_peanuts, Guest.mud_bath_access)
        .order_by(Guest.peanut_points * -1)
    )
    assert vip_names == ["Ada"]

    agg_row = await dorm_db.one(
        pg.select(Guest)
        .columns(
            count(filter=Guest.extra_peanuts),
            pg_sum(Guest.peanut_points, filter=Guest.extra_peanuts),
            avg(Guest.peanut_points, filter=Guest.extra_peanuts),
            pg_min(Guest.peanut_points, filter=Guest.extra_peanuts),
            pg_max(Guest.peanut_points, filter=Guest.extra_peanuts),
            array_agg(Guest.first_name, filter=Guest.extra_peanuts),
            string_agg(Guest.first_name, ",", filter=Guest.extra_peanuts),
            jsonb_agg(Guest.first_name, filter=Guest.extra_peanuts),
            bool_and(Guest.mud_bath_access, filter=Guest.extra_peanuts),
            bool_or(Guest.marketing_opt_in, filter=Guest.extra_peanuts),
        )
        .group_by(Guest.last_name, Guest.mud_bath_access)
        .having(Guest.mud_bath_access)
    )
    assert agg_row[0] == 1
    assert agg_row[1] == 25
    assert agg_row[3] == 25
    assert agg_row[4] == 25
    assert agg_row[5] == ["Ada"]
    assert agg_row[6] == "Ada"
    assert agg_row[7] == ["Ada"]
    assert agg_row[8] is True
    assert agg_row[9] is False

    # Bare Expr in Select.order_by + include(where=Col[bool])
    included = await dorm_db.all(
        pg.select(Guest)
        .include(GuestReview, where=GuestReview.featured, order_by=GuestReview.title)
        .order_by(pg.func("length", Guest.first_name), Guest.first_name)
        .into(GuestReviewsView)
    )
    assert [row.first_name for row in included] == ["Ada", "Bob"]
    assert [r.title for r in included[0].guest_review] == ["Warm Mud"]
    assert [r.title for r in included[1].guest_review] == ["Soft Hay"]

    # Custom InfixOp via Expr.op(InfixOp, rhs)
    prefix_hits = await dorm_db.scalars(
        pg.select(Guest).columns(Guest.first_name).where(Guest.first_name.op(STARTS_WITH, "Ad"))
    )
    assert prefix_hits == ["Ada"]

    # Bare Col[bool] in on_conflict_do_update, Update.where, Merge.when_*, Delete.where
    upserted = await dorm_db.one_or_none(
        pg.insert(Guest)
        .values(email="ada@dorm.test", first_name="Ada2", last_name="Tusk", peanut_points=99)
        .on_conflict_do_update(
            Guest.email,
            update_cols=(Guest.peanut_points,),
            where=Guest.extra_peanuts,
        )
        .returning(Guest.peanut_points)
    )
    assert upserted == (99,)

    updated_pts = await dorm_db.scalars(
        pg.update(Guest)
        .set(peanut_points=100)
        .where(Guest.extra_peanuts)
        .returning(Guest.peanut_points)
    )
    assert updated_pts == [100]

    merged = await dorm_db.all(
        pg.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="ada@dorm.test",
                    first_name="AdaMerged",
                    last_name="Tusk",
                    species_type_id=Species.SAVANNA,
                    extra_peanuts=True,
                ),
                StageGuestFeed(
                    email="bob@dorm.test",
                    first_name="BobIgnored",
                    last_name="Tusk",
                    species_type_id=Species.SAVANNA,
                    extra_peanuts=False,
                ),
            ]
        )
        .on(Guest.email)
        .when_matched_update(
            Guest.first_name.to(StageGuestFeed.first_name),
            where=Guest.extra_peanuts,
        )
        .returning(Guest.email, Guest.first_name)
    )
    assert merged == [("ada@dorm.test", "AdaMerged")]

    deleted_ids = await dorm_db.scalars(
        pg.delete(Guest).where(Guest.extra_peanuts).returning(Guest.guest_id)
    )
    assert deleted_ids == [ada.guest_id]


async def test_select_from_func_ts_headline_and_params_live(dorm_db: TestDB) -> None:
    guest = await dorm_db.one(
        pg.insert(Guest)
        .values(email="fts@dorm.test", first_name="Fts", last_name="Elephant")
        .returning(Guest)
    )
    await dorm_db.execute(
        pg.insert(GuestReview).values(
            guest_id=guest.guest_id,
            title="Mud Spa Review",
            body="The warm mud bath refreshed our elephants after a dusty trek.",
            score=Decimal("94.00"),
        )
    )

    # ts_headline with RegConfig + options + CompiledQuery.params inspection
    headline_stmt = pg.select(GuestReview).columns(
        ts_headline(
            GuestReview.body,
            pg.plainto_tsquery("mud elephant", config="english"),
            config="english",
            options="StartSel=[, StopSel=]",
        ).alias("snippet")
    )
    compiled_hl = pg.compile(headline_stmt)
    assert compiled_hl.params == ("english", "english", "mud elephant", "StartSel=[, StopSel=]")
    snippet = await dorm_db.scalar(headline_stmt)
    assert isinstance(snippet, str)
    assert "[mud]" in snippet
    assert "[elephants]" in snippet

    # select_from_func with scalar SRF (generate_series) + where/order_by/limit/into
    gen = select_from_func(pg.func("generate_series", int4(1), int4(5)), alias="n")
    n_col = gen.col("n", int)
    filtered_gen = gen.where(n_col >= 2).order_by(n_col.desc()).limit(3).into(SeriesItem)
    assert pg.compile(filtered_gen).params == (1, 5, 2, 3)
    items = await dorm_db.all(filtered_gen)
    assert items == [SeriesItem(n=5), SeriesItem(n=4), SeriesItem(n=3)]

    # select_from_func with composite SRF (jsonb_each_text) + .columns + .into
    kv = select_from_func(
        pg.func("jsonb_each_text", pg.lit({"b": "two", "a": "one"}, "jsonb")),
        alias="kv",
    )
    kv_rows = await dorm_db.all(
        kv.columns(kv.col("key", str), kv.col("value", str))
        .order_by(kv.col("key", str))
        .into(KvItem)
    )
    assert kv_rows == [KvItem(key="a", value="one"), KvItem(key="b", value="two")]


async def test_typed_jsonb_roundtrip_and_operators_live(pg_db: TestDB) -> None:
    await pg_db.create_all(MemberProfile)

    # 1. Insert typed Pydantic + dataclass + discriminated union + SQL-expr JSONB override
    p1 = await pg_db.one(
        pg.insert(MemberProfile)
        .values(
            MemberProfile(
                prefs=ProfilePrefs(theme="dark", alerts=True, tags=["vip", "beta"]),
                opt_prefs=ProfilePrefs(theme="compact", alerts=False, tags=[]),
                audit=AuditTag(source="web", score=9),
                payload=ClickPayload(target="upgrade"),
                plain_union=ViewPayload(seconds=42),
            )
        )
        .returning(MemberProfile)
    )
    assert p1.prefs == ProfilePrefs(theme="dark", alerts=True, tags=["vip", "beta"])
    assert p1.opt_prefs == ProfilePrefs(theme="compact", alerts=False, tags=[])
    assert p1.audit == AuditTag(source="web", score=9)
    assert p1.payload == ClickPayload(target="upgrade")
    assert p1.plain_union == ViewPayload(seconds=42)

    p2 = await pg_db.one(
        pg.insert(MemberProfile)
        .values(
            prefs=pg.func(
                "jsonb_build_object",
                "theme",
                "solarized",
                "alerts",
                False,
                "tags",
                pg.func("jsonb_build_array", "nightly"),
            ),
            payload=ViewPayload(seconds=15),
        )
        .returning(MemberProfile)
    )
    assert p2.prefs == ProfilePrefs(theme="solarized", alerts=False, tags=["nightly"])
    assert p2.opt_prefs is None
    assert p2.audit == AuditTag(source="cli", score=1)
    assert p2.payload == ViewPayload(seconds=15)

    # 2. Live JSONB operators: ->, ->>, @>, ?, ?|, ?&
    row = await pg_db.one(
        pg.select(MemberProfile)
        .columns(
            MemberProfile.prefs.json_text("theme"),
            MemberProfile.prefs.json_get("alerts"),
        )
        .where(
            MemberProfile.prefs.json_contains({"theme": "dark"}),
            MemberProfile.prefs.json_has_key("tags"),
            MemberProfile.prefs.json_has_any_key(["missing", "theme"]),
            MemberProfile.prefs.json_has_all_keys(["theme", "alerts", "tags"]),
        )
    )
    assert row == ("dark", True)

    # 3. Hydrate full typed rows back via SELECT
    hydrated = await pg_db.all(
        pg.select(MemberProfile).order_by(MemberProfile.prefs.json_text("theme"))
    )
    assert [m.prefs.theme for m in hydrated] == ["dark", "solarized"]
    assert isinstance(hydrated[0].payload, ClickPayload)
    assert isinstance(hydrated[1].payload, ViewPayload)
