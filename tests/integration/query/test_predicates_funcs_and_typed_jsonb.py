from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate import _catalog as pgm_catalog
from pgdorm.model import InfixOp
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
from pgdorm.testing import (
    TestDB,
    anything,
    assert_matches,
    contains,
    create,
    instance_of,
    is_,
    make_factory,
    not_none,
)
from tests.test_support.dorm import Guest, GuestReview, Region, Species, StageGuestFeed
from tests.test_support.external_fk_fixtures import (
    ExternalCustomerNote,
    ExternalOrder,
    LegacyCustomer,
    OrderAuditMeta,
    TempTreeNode,
    make_writable_legacy_customer,
)
from tests.test_support.model_fixtures import (
    AuditTag,
    ClickPayload,
    MemberProfile,
    MemberProfileNote,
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
        pgd.insert(Guest)
        .values(
            email="ada@dorm.test",
            first_name=pgd.func("initcap", "ada"),
            last_name="Tusk",
            peanut_points=pgd.lit(20) + 5,
            extra_peanuts=True,
            mud_bath_access=True,
        )
        .returning(Guest)
    )
    assert_matches(ada, first_name="Ada", peanut_points=25)

    bob = await create(
        dorm_db,
        Guest,
        email="bob@dorm.test",
        first_name="Bob",
        last_name="Tusk",
        peanut_points=10,
        extra_peanuts=False,
        mud_bath_access=True,
    )

    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {
                "guest": ada,
                "title": "Warm Mud",
                "body": "The warm mud bath and elephant spa were wonderful.",
                "score": Decimal("95.00"),
                "featured": True,
            },
            {
                "guest": ada,
                "title": "Draft Note",
                "body": "Quiet hallway near the south wing.",
                "score": Decimal("70.00"),
                "featured": False,
            },
            {
                "guest": bob,
                "title": "Soft Hay",
                "body": "Fresh hay every morning.",
                "score": Decimal("88.00"),
                "featured": True,
            },
        ],
    )

    # Bare Col[bool] in where, having, aggregates, include, and bare Expr in order_by
    vip_names = await dorm_db.scalars(
        pgd.select(Guest)
        .columns(Guest.first_name)
        .where(Guest.extra_peanuts, Guest.mud_bath_access)
        .order_by(Guest.peanut_points * -1)
    )
    assert vip_names == ["Ada"]

    agg_row = await dorm_db.one(
        pgd.select(Guest)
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
    assert_matches(
        agg_row, (1, 25, anything(), 25, 25, ["Ada"], "Ada", ["Ada"], is_(True), is_(False))
    )

    # Bare Expr in Select.order_by + include(where=Col[bool])
    included = await dorm_db.all(
        pgd.select(Guest)
        .include(GuestReview, where=GuestReview.featured, order_by=GuestReview.title)
        .order_by(pgd.func("length", Guest.first_name), Guest.first_name)
        .into(GuestReviewsView)
    )
    assert_matches(
        included,
        [
            {"first_name": "Ada", "guest_review": [{"title": "Warm Mud"}]},
            {"first_name": "Bob", "guest_review": [{"title": "Soft Hay"}]},
        ],
    )

    # Custom InfixOp via Expr.op(InfixOp, rhs)
    prefix_hits = await dorm_db.scalars(
        pgd.select(Guest).columns(Guest.first_name).where(Guest.first_name.op(STARTS_WITH, "Ad"))
    )
    assert prefix_hits == ["Ada"]

    # Bare Col[bool] in on_conflict_do_update, Update.where, Merge.when_*, Delete.where
    upserted = await dorm_db.one_or_none(
        pgd.insert(Guest)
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
        pgd.update(Guest)
        .set(peanut_points=100)
        .where(Guest.extra_peanuts)
        .returning(Guest.peanut_points)
    )
    assert updated_pts == [100]

    merged = await dorm_db.all(
        pgd.merge(Guest)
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
        pgd.delete(Guest).where(Guest.extra_peanuts).returning(Guest.guest_id)
    )
    assert deleted_ids == [ada.guest_id]


async def test_select_from_func_ts_headline_and_params_live(dorm_db: TestDB) -> None:
    guest = await create(
        dorm_db, Guest, email="fts@dorm.test", first_name="Fts", last_name="Elephant"
    )
    await create(
        dorm_db,
        GuestReview,
        guest=guest,
        title="Mud Spa Review",
        body="The warm mud bath refreshed our elephants after a dusty trek.",
        score=Decimal("94.00"),
    )

    # ts_headline with RegConfig + options + CompiledQuery.params inspection
    headline_stmt = pgd.select(GuestReview).columns(
        ts_headline(
            GuestReview.body,
            pgd.fn.plainto_tsquery("mud elephant", config="english"),
            config="english",
            options="StartSel=[, StopSel=]",
        ).alias("snippet")
    )
    compiled_hl = pgd.compile(headline_stmt)
    assert compiled_hl.params == ("english", "english", "mud elephant", "StartSel=[, StopSel=]")
    snippet = await dorm_db.scalar(headline_stmt)
    assert_matches(snippet, instance_of(str) & contains("[mud]") & contains("[elephants]"))

    # select_from_func with scalar SRF (generate_series) + where/order_by/limit/into
    gen = select_from_func(
        pgd.func(
            "generate_series",
            pgd.lit(1, pg_type=pgd.types.Int4),
            pgd.lit(5, pg_type=pgd.types.Int4),
        ),
        alias="n",
    )
    n_col = gen.col("n", int)
    filtered_gen = gen.where(n_col >= 2).order_by(n_col.desc()).limit(3).into(SeriesItem)
    assert pgd.compile(filtered_gen).params == (1, 5, 2, 3)
    items = await dorm_db.all(filtered_gen)
    assert items == [SeriesItem(n=5), SeriesItem(n=4), SeriesItem(n=3)]

    # select_from_func with composite SRF (jsonb_each_text) + .columns + .into
    kv = select_from_func(
        pgd.func("jsonb_each_text", pgd.lit({"b": "two", "a": "one"}, "jsonb")),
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
    dark = ProfilePrefs(theme="dark", alerts=True, tags=["vip", "beta"])
    compact = ProfilePrefs(theme="compact", alerts=False, tags=[])
    web = AuditTag(source="web", score=9)
    backup = AuditTag(source="backup", score=3)
    click = ClickPayload(target="upgrade")
    view = ViewPayload(seconds=42)
    p1 = await pg_db.one(
        pgd.insert(MemberProfile)
        .values(
            MemberProfile(prefs=dark, opt_prefs=compact, audit=web, payload=click, plain_union=view)
        )
        .returning(MemberProfile)
    )
    assert_matches(p1, prefs=dark, opt_prefs=compact, audit=web, payload=click, plain_union=view)

    p2 = await pg_db.one(
        pgd.insert(MemberProfile)
        .values(
            prefs=pgd.func(
                "jsonb_build_object",
                "theme",
                "solarized",
                "alerts",
                False,
                "tags",
                pgd.func("jsonb_build_array", "nightly"),
            ),
            payload=ViewPayload(seconds=15),
        )
        .returning(MemberProfile)
    )
    assert_matches(
        p2,
        prefs=ProfilePrefs(theme="solarized", alerts=False, tags=["nightly"]),
        opt_prefs=None,
        audit=AuditTag(source="cli", score=1),
        payload=ViewPayload(seconds=15),
    )

    # 2. Live JSONB operators: ->, ->>, @>, ?, ?|, ?&
    row = await pg_db.one(
        pgd.select(MemberProfile)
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
        pgd.select(MemberProfile).order_by(MemberProfile.prefs.json_text("theme"))
    )
    assert_matches(
        hydrated,
        [
            {"prefs": {"theme": "dark"}, "payload": instance_of(ClickPayload)},
            {"prefs": {"theme": "solarized"}, "payload": instance_of(ViewPayload)},
        ],
    )

    # 4. Flat & nested .into(...) / .include(...).into(...) with Pydantic & stdlib dataclass jsonb
    await pg_db.create_all(MemberProfileNote)
    p3 = await create(
        pg_db,
        MemberProfile,
        prefs=ProfilePrefs(theme="forest", alerts=True, tags=["eco"]),
        opt_prefs=None,
        audit=AuditTag(source="api", score=7),
        opt_audit=backup,
        payload=ClickPayload(target="save"),
    )
    await make_factory(MemberProfileNote).create_many(
        pg_db,
        [
            {"member_profile": p1, "body": "first note"},
            {"member_profile": p1, "body": "second note"},
            {"member_profile": p3, "body": "forest note"},
        ],
    )

    class _FlatProfileModel(BaseModel):
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _FlatProfileDc:
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None

    class _ProfileWithNotesModel(BaseModel):
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None
        notes: list[MemberProfileNote]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _ProfileWithNotesDc:
        member_profile_id: int
        prefs: ProfilePrefs
        opt_prefs: ProfilePrefs | None
        audit: AuditTag
        opt_audit: AuditTag | None
        notes: list[MemberProfileNote]

    flat_models = await pg_db.all(
        pgd.select(MemberProfile).order_by(MemberProfile.member_profile_id).into(_FlatProfileModel)
    )
    assert_matches(
        flat_models,
        [
            {"prefs": dark, "opt_prefs": compact, "audit": web, "opt_audit": None},
            anything(),
            {"opt_prefs": None, "opt_audit": backup},
        ],
    )

    flat_dcs = await pg_db.all(
        pgd.select(MemberProfile).order_by(MemberProfile.member_profile_id).into(_FlatProfileDc)
    )
    assert_matches(flat_dcs, [{"prefs": dark}, anything(), {"opt_audit": backup}])

    async with pg_db.trace() as tr_pyd:
        nested_models = await pg_db.all(
            pgd.select(MemberProfile)
            .include(
                MemberProfileNote,
                alias="notes",
                order_by=MemberProfileNote.member_profile_note_id,
            )
            .order_by(MemberProfile.member_profile_id)
            .into(_ProfileWithNotesModel)
        )
    assert tr_pyd.rtts == 1
    first_two_notes = [{"body": "first note"}, {"body": "second note"}]
    assert_matches(
        nested_models,
        [
            {"prefs": dark, "notes": first_two_notes},
            {"notes": []},
            {"opt_audit": backup, "notes": [{"body": "forest note"}]},
        ],
    )

    async with pg_db.trace() as tr_dc:
        nested_dcs = await pg_db.all(
            pgd.select(MemberProfile)
            .include(
                MemberProfileNote,
                alias="notes",
                order_by=MemberProfileNote.member_profile_note_id,
            )
            .order_by(MemberProfile.member_profile_id)
            .into(_ProfileWithNotesDc)
        )
    assert tr_dc.rtts == 1
    assert_matches(nested_dcs[0], audit=web, notes=first_two_notes)


async def test_logical_fk_immutable_public_id_uuid_str_unary_neg_and_alias_dml_live(
    pg_db: TestDB,
) -> None:
    # 1. Seed read-only LegacyCustomer + managed ExternalCustomerNote
    writable_customer = make_writable_legacy_customer()
    await pg_db.create_all(Region, writable_customer, ExternalCustomerNote)
    reg = await create(pg_db, Region, code="EXT-REG", name="External Region")
    cust = await pg_db.one(pgd.insert(writable_customer).returning(writable_customer))
    cust_id: int = cust.legacy_customer_id  # ty: ignore[missing-attribute]
    await make_factory(ExternalCustomerNote).create_many(
        pg_db,
        [{"label": "alpha"}, {"label": "beta"}],
        owner_legacy_customer_id=cust_id,
    )

    # Auto-resolved logical_fk join (ON owner_legacy_customer_id = legacy_customer_id)
    joined = await pg_db.all(
        pgd.select(ExternalCustomerNote)
        .join(LegacyCustomer)
        .columns(ExternalCustomerNote.label, LegacyCustomer.legacy_customer_id)
        .order_by(ExternalCustomerNote.label)
    )
    assert joined == [("alpha", cust_id), ("beta", cust_id)]

    # 1-RTT Select.include(...) across logical_fk from read_only target
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _CustomerWithNotes:
        legacy_customer_id: int
        notes: list[ExternalCustomerNote]

    async with pg_db.trace() as tr_inc:
        cust_rows = await pg_db.all(
            pgd.select(LegacyCustomer)
            .include(
                ExternalCustomerNote,
                alias="notes",
                order_by=ExternalCustomerNote.label,
            )
            .into(_CustomerWithNotes)
        )
    assert tr_inc.rtts == 1
    assert_matches(cust_rows, [{"notes": [{"label": "alpha"}, {"label": "beta"}]}])

    # baseline_schema + check_drift on managed logical_fk table reports in_sync=True, 0 physical FKs
    logical_reg = pgd.Registry(LegacyCustomer, ExternalCustomerNote)
    await pgdm.baseline_schema(pg_db, logical_reg, schema="ext", title="logical_fk_base")
    drift = await pgdm.check_drift(pg_db, tables=logical_reg, schema="ext")
    assert drift.in_sync

    ns_ext = await pg_db.one(pgd.select(pgdm.PgNamespace).where(pgdm.PgNamespace.nspname == "ext"))
    fk_constraints = await pg_db.all(
        pgd.select(pgm_catalog.PgConstraint)
        .join(pgdm.PgClass, on=pgm_catalog.PgConstraint.conrelid == pgdm.PgClass.oid)
        .where(
            (pgdm.PgClass.relnamespace == ns_ext.oid)
            & (pgdm.PgClass.relname == "external_customer_note")
            & (pgm_catalog.PgConstraint.contype == "f")
        )
    )
    assert fk_constraints == []

    # 2. Client-supplied public_id + UUID str coercion + immutable upsert auto-skip + unary negation
    await pg_db.create_all(ExternalOrder)
    client_uid = uuid4()
    inserted = await pg_db.one(
        pgd.insert(ExternalOrder)
        .values(
            ExternalOrder(
                order_uuid=client_uid,
                region_id=reg.region_id,
                auth_user_id=101,
                legacy_customer_id=cust_id,
                unique_auth_user_id=101,
                uq_auth_user_id=101,
                partial_auth_user_id=101,
                created_code="FIRST",
                audit_meta=OrderAuditMeta(actor="alice", seq=1),
                notes="v1",
            )
        )
        .returning(ExternalOrder)
    )
    assert_matches(inserted, order_uuid=client_uid, server_uuid=not_none())

    # UUID string coercion on scalar == and in_any([...]) + unary negation (-col)
    uid_str: Any = str(client_uid)
    found_uid, neg_id = await pg_db.one(
        pgd.select(ExternalOrder)
        .columns(ExternalOrder.order_uuid, -ExternalOrder.external_order_id)
        .where(
            ExternalOrder.order_uuid == uid_str,
            ExternalOrder.order_uuid.in_any([uid_str]),
        )
    )
    assert found_uid == client_uid
    assert neg_id == -inserted.external_order_id

    # Upsert(by_name=True) updates mutable `notes` while preserving immutable columns
    upserted = await pg_db.one(
        pgd.insert(ExternalOrder)
        .values(
            ExternalOrder(
                order_uuid=client_uid,
                region_id=reg.region_id,
                auth_user_id=999,
                legacy_customer_id=cust_id,
                unique_auth_user_id=101,
                uq_auth_user_id=101,
                partial_auth_user_id=101,
                created_code="SHOULD_NOT_OVERWRITE",
                audit_meta=OrderAuditMeta(actor="mallory", seq=99),
                notes="v2",
            )
        )
        .on_conflict_do_update(ExternalOrder.order_uuid, by_name=True)
        .returning(ExternalOrder)
    )
    assert_matches(
        upserted, notes="v2", created_code="FIRST", audit_meta=OrderAuditMeta(actor="alice", seq=1)
    )

    # 3. Self-join UPDATE ... FROM t AS gp and DELETE ... USING t AS gp via TableAlias
    async with pg_db.transaction() as tx:
        await tx.stage(
            TempTreeNode,
            [
                TempTreeNode(node_id=1, parent_id=1),
                TempTreeNode(node_id=2, parent_id=1),
                TempTreeNode(node_id=3, parent_id=2),
            ],
        )
        gp = TempTreeNode.alias("gp")
        updated = await tx.all(
            pgd.update(TempTreeNode)
            .from_(gp)
            .set(parent_id=gp.parent_id)
            .where(
                (TempTreeNode.parent_id == gp.node_id) & (gp.parent_id != TempTreeNode.parent_id)
            )
            .returning(TempTreeNode.node_id, TempTreeNode.parent_id)
        )
        assert updated == [(3, 1)]

        deleted = await tx.all(
            pgd.delete(TempTreeNode)
            .using(gp)
            .where((TempTreeNode.parent_id == gp.node_id) & (TempTreeNode.node_id != gp.node_id))
            .returning(TempTreeNode.node_id)
        )
        assert sorted(r[0] for r in deleted) == [2, 3]
