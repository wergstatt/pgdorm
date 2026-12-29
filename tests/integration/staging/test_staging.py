from datetime import date
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.query import StageOptions
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.staging.schema import StageDormitoryDeleteRows
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Region,
    Species,
    StageGuestFeed,
)
from tests.test_support.factories import seed_full_dorm


@pytest.mark.pool_mode("direct")
async def test_pg_temp_delete_rows_zero_catalog_churn_and_1rtt_merge(
    pg_db: TestDB, pg_info: PgContainerInfo, pg_snapshot: Any
) -> None:
    _ = pg_info
    await pg_db.create_all(Region, Dormitory)

    merge_stmt = (
        pgd.merge(Dormitory)
        .using(StageDormitoryDeleteRows)
        .on(Dormitory.code)
        .when_matched_update(
            name=StageDormitoryDeleteRows.name,
            city_tax=StageDormitoryDeleteRows.city_tax,
        )
        .when_not_matched_insert(
            code=StageDormitoryDeleteRows.code,
            name=StageDormitoryDeleteRows.name,
            city=StageDormitoryDeleteRows.city,
            country=StageDormitoryDeleteRows.country,
            timezone=StageDormitoryDeleteRows.timezone,
            check_in=StageDormitoryDeleteRows.check_in,
            check_out=StageDormitoryDeleteRows.check_out,
            city_tax=StageDormitoryDeleteRows.city_tax,
            opened_on=StageDormitoryDeleteRows.opened_on,
        )
        .returning(
            pgd.fn.merge_action(),
            Dormitory.code,
            pgd.old(Dormitory.city_tax),
            pgd.new(Dormitory.city_tax),
        )
        .tag("staging.upsert_dormitories")
    )

    # Wave 1 (cold connection): BEGIN + CREATE TEMP TABLE + UNNEST + CREATE INDEX + ANALYZE +
    # MERGE ... RETURNING + COMMIT -> ALL in 1 SINGLE RTT!
    async with pg_db.trace() as cold, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageDormitoryDeleteRows,
            [
                StageDormitoryDeleteRows(
                    code="LIS",
                    name="Lisbon Dorm",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("10.00"),
                    opened_on=date(2024, 5, 1),
                ),
                StageDormitoryDeleteRows(
                    code="OPO",
                    name="Porto Dorm",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("25.00"),
                    opened_on=date(2025, 3, 15),
                ),
            ],
            StageOptions(index_on=(StageDormitoryDeleteRows.code,), analyze=True),
        )
        h_wave1 = pipe.add(merge_stmt)

    assert cold.rtts == 1
    # BEGIN + CREATE TEMP + UNNEST + CREATE IDX + ANALYZE + MERGE + COMMIT
    assert cold.statement_count == 7
    assert h_wave1.all() == pg_snapshot(name="merge_wave1_inserts")

    # Wave 2 (warm connection): `StageDormitoryDeleteRows` is already initialized on this
    # connection, so CREATE TEMP TABLE and CREATE INDEX are SKIPPED (zero pg_attribute catalog
    # churn!), while PG 18 `MERGE ... RETURNING merge_action(), OLD.city_tax, NEW.city_tax`
    # returns exact deltas!
    async with pg_db.trace() as warm, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageDormitoryDeleteRows,
            [
                StageDormitoryDeleteRows(
                    code="LIS",
                    name="Lisbon Dorm Pro",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("14.50"),
                    opened_on=date(2024, 5, 1),
                ),
                StageDormitoryDeleteRows(
                    code="MAD",
                    name="Madrid Dorm",
                    city="Madrid",
                    country="ES",
                    timezone="Europe/Madrid",
                    city_tax=Decimal("7.25"),
                    opened_on=date(2025, 9, 1),
                ),
            ],
            StageOptions(index_on=(StageDormitoryDeleteRows.code,), analyze=True),
        )
        h_wave2 = pipe.add(merge_stmt)

    assert warm.rtts == 1
    assert warm.statement_count == 5  # BEGIN + UNNEST + ANALYZE + MERGE + COMMIT (0 DDL!)
    assert not any("CREATE TEMP TABLE" in s.sql for s in warm.statements)
    assert h_wave2.all() == pg_snapshot(name="merge_wave2_upsert_deltas")
    assert warm == pg_snapshot(name="merge_warm_1rtt_trace")

    # Verify `ON COMMIT DELETE ROWS` emptied the temp table after commit
    async with pg_db.transaction() as tx:
        leftover = await tx.all(pgd.select(StageDormitoryDeleteRows))
        assert leftover == []

    all_dorms = await pg_db.all(pgd.select(Dormitory).order_by(Dormitory.code.asc()))
    assert all_dorms == pg_snapshot(name="final_dormitories")


async def test_pg_temp_on_commit_drop_and_readme(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    merge_drop = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_delete()
        .when_not_matched_insert(by_name=True)
        .returning(pgd.fn.merge_action(), Guest.email)
        .tag("staging.drop_stage_merge")
    )

    async with dorm_db.transaction() as tx:
        await tx.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="drop-1@herd.org",
                    first_name="Ephemeral",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                    peanut_points=1,
                )
            ],
            StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        res = await tx.all(merge_drop)
        assert res == [("INSERT", "drop-1@herd.org")]

    # After COMMIT, `ON COMMIT DROP` temp table is completely gone from pg_temp!
    exists = await dorm_db.all(
        pgd.select(pgm_catalog.PgClass)
        .join(
            pgm_catalog.PgNamespace,
            on=pgm_catalog.PgClass.relnamespace == pgm_catalog.PgNamespace.oid,
        )
        .columns(pgm_catalog.PgClass.relname)
        .where(
            pgm_catalog.PgNamespace.nspname.like("pg_temp_%")
            & (pgm_catalog.PgClass.relname == "stage_guest_feed")
        )
    )
    assert exists == []


async def test_merge_when_not_matched_do_nothing(dorm_db: TestDB) -> None:
    await dorm_db.execute(
        pgd.insert(Guest).values(
            Guest(
                email="exist-1@herd.org",
                first_name="Original",
                last_name="Herd",
                peanut_points=10,
            )
        )
    )

    async with dorm_db.pipeline() as pipe:
        pipe.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="exist-1@herd.org",
                    first_name="Updated",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                    peanut_points=15,
                ),
                StageGuestFeed(
                    email="skip-new@herd.org",
                    first_name="Ignored",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                    peanut_points=99,
                ),
            ],
        )
        h_merge = pipe.add(
            pgd.merge(Guest)
            .using(StageGuestFeed)
            .on((Guest.email, StageGuestFeed.email))
            .when_matched_update(
                first_name=StageGuestFeed.first_name,
                peanut_points=StageGuestFeed.peanut_points,
            )
            .when_not_matched_do_nothing()
            .returning(pgd.fn.merge_action(), Guest.email)
        )

    assert h_merge.all() == [("UPDATE", "exist-1@herd.org")]
    rows = await dorm_db.all(pgd.select(Guest).order_by(Guest.email.asc()))
    assert [(r.email, r.first_name, r.peanut_points) for r in rows] == [
        ("exist-1@herd.org", "Updated", 15)
    ]


async def test_merge_using_unnest_rows_and_select_subquery(dorm_db: TestDB) -> None:
    await dorm_db.execute(pgd.insert(Region).values(Region(code="P1", name="Old")))

    # Zero-staging-table 1-RTT MERGE directly from UNNEST rows!
    async with dorm_db.trace() as tr_unnest:
        actions = await dorm_db.all(
            pgd.merge(Region)
            .using_rows([Region(code="P1", name="New P1"), Region(code="P2", name="New P2")])
            .on(Region.code)
            .when_matched_update(name=Region.name)
            .when_not_matched_insert(code=Region.code, name=Region.name)
            .returning(pgd.fn.merge_action(), Region.code)
        )
    assert tr_unnest.rtts == 1
    assert actions == [("UPDATE", "P1"), ("INSERT", "P2")]

    # MERGE USING a typed SELECT subquery (deleting matched rows in 1 RTT)
    sub = pgd.select(Region).where(Region.code == "P2")
    async with dorm_db.trace() as tr_sel:
        sel_actions = await dorm_db.all(
            pgd.merge(Region)
            .using(sub)
            .on(Region.code)
            .when_matched_delete()
            .returning(pgd.fn.merge_action(), Region.code)
        )
    assert tr_sel.rtts == 1
    assert sel_actions == [("DELETE", "P2")]
    remaining = await dorm_db.all(pgd.select(Region))
    assert [(r.code, r.name) for r in remaining] == [("P1", "New P1")]


async def test_merge_by_name_live_stage_unnest_select_and_schema_evolution(
    dorm_db: TestDB,
) -> None:
    await dorm_db.execute(
        pgd.insert(Guest).values(
            Guest(
                email="c1@savanna.org",
                first_name="Original",
                last_name="Elephant",
                country="BW",
                peanut_points=10,
            )
        )
    )

    # 1. Stage + MERGE by_name=True in 1 RTT (new optional `country` auto-propagates!)
    merge_stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(by_name=True)
        .returning(pgd.fn.merge_action(), Guest.email, Guest.country)
    )
    async with (
        dorm_db.trace() as tr,
        dorm_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="c1@savanna.org",
                    first_name="Updated",
                    last_name="Elephant",
                    species_type_id=Species.SAVANNA,
                    country="KE",
                ),
                StageGuestFeed(
                    email="c2@savanna.org",
                    first_name="Added",
                    last_name="Elephant",
                    species_type_id=Species.SAVANNA,
                    country="TZ",
                ),
            ],
            StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        h_res = pipe.add(merge_stmt)

    assert tr.rtts == 1
    assert sorted(h_res.all()) == [
        ("INSERT", "c2@savanna.org", "TZ"),
        ("UPDATE", "c1@savanna.org", "KE"),
    ]

    # 2. Inline UNNEST using_rows(...) + by_name=True in 1 RTT
    async with dorm_db.trace() as tr_rows:
        res_rows = await dorm_db.all(
            pgd.merge(Guest)
            .using_rows(
                [
                    Guest(
                        email="c2@savanna.org",
                        first_name="Added v2",
                        last_name="Elephant",
                        country="NA",
                        peanut_points=30,
                    ),
                    Guest(
                        email="c3@savanna.org",
                        first_name="Third",
                        last_name="Elephant",
                        country=None,
                        peanut_points=5,
                    ),
                ]
            )
            .on(Guest.email)
            .when_matched_update(by_name=True)
            .when_not_matched_insert(by_name=True)
            .returning(pgd.fn.merge_action(), Guest.email, Guest.peanut_points)
        )
    assert tr_rows.rtts == 1
    assert res_rows == [("UPDATE", "c2@savanna.org", 30), ("INSERT", "c3@savanna.org", 5)]

    # 3. Select projection with computed .alias(...) + by_name=True in 1 RTT
    sub = (
        pgd.select(Guest)
        .columns(
            Guest.email,
            Guest.first_name,
            (Guest.peanut_points + 1).alias("peanut_points"),
        )
        .where(Guest.email == "c3@savanna.org")
    )
    async with dorm_db.trace() as tr_sel:
        res_sel = await dorm_db.all(
            pgd.merge(Guest)
            .using(sub)
            .on(Guest.email)
            .when_matched_update(by_name=True)
            .returning(pgd.fn.merge_action(), Guest.email, Guest.peanut_points)
        )
    assert tr_sel.rtts == 1
    assert res_sel == [("UPDATE", "c3@savanna.org", 6)]

    final = await dorm_db.all(pgd.select(Guest).order_by(Guest.email.asc()))
    assert [(r.email, r.first_name, r.peanut_points, r.country) for r in final] == [
        ("c1@savanna.org", "Updated", 0, "KE"),
        ("c2@savanna.org", "Added v2", 30, "NA"),
        ("c3@savanna.org", "Third", 6, None),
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
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name)
        .when_not_matched_insert(by_name=True)
        .returning(pgd.fn.merge_action(), Guest.email)
    )
    async with (
        dorm_db.trace() as tr,
        dorm_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(StageGuestFeed, feed, StageOptions(index_on=(StageGuestFeed.email,)))
        actions = pipe.add(merge)
    assert tr.rtts == 1
    assert sorted(actions.all()) == [
        ("INSERT", "zuri@serengeti.org"),
        ("UPDATE", "jumbo@savanna.org"),
    ]


async def test_temp_table_identity_pk_insert_copy_in_and_stage_live(dorm_db: TestDB) -> None:
    from tests.test_support.external_fk_fixtures import TempTreeNode

    # 1. pipe.stage with omitted identity PKs + insert with explicit and omitted PKs
    async with dorm_db.transaction() as tx:
        async with tx.pipeline() as pipe:
            pipe.stage(TempTreeNode, [TempTreeNode(parent_id=100), TempTreeNode(parent_id=200)])
            h_staged = pipe.add(pgd.select(TempTreeNode).order_by(TempTreeNode.node_id.asc()))
        staged = h_staged.all()
        assert [(r.node_id, r.parent_id) for r in staged] == [(1, 100), (2, 200)]

        ins_omit = await tx.one(
            pgd.insert(TempTreeNode).values(TempTreeNode(parent_id=300)).returning(TempTreeNode)
        )
        assert (ins_omit.node_id, ins_omit.parent_id) == (3, 300)

        ins_exp = await tx.one(
            pgd.insert(TempTreeNode)
            .values(TempTreeNode(node_id=42, parent_id=400))
            .returning(TempTreeNode)
        )
        assert (ins_exp.node_id, ins_exp.parent_id) == (42, 400)

        # copy_in with omitted PKs and explicit PKs
        await tx.copy_in(TempTreeNode, [TempTreeNode(parent_id=500), TempTreeNode(parent_id=600)])
        await tx.copy_in(
            TempTreeNode,
            [TempTreeNode(node_id=99, parent_id=700), TempTreeNode(node_id=100, parent_id=800)],
        )
        all_rows = await tx.all(pgd.select(TempTreeNode).order_by(TempTreeNode.node_id.asc()))
        assert [(r.node_id, r.parent_id) for r in all_rows] == [
            (1, 100),
            (2, 200),
            (3, 300),
            (4, 500),
            (5, 600),
            (42, 400),
            (99, 700),
            (100, 800),
        ]

        # Mixed omitted + explicit PKs raise QueryBuildError on both copy_in and pipe.stage
        mixed = [TempTreeNode(parent_id=1), TempTreeNode(node_id=77, parent_id=2)]
        with pytest.raises(pgd.errors.QueryBuildError, match="cannot mix"):
            await tx.copy_in(TempTreeNode, mixed)
        with pytest.raises(pgd.errors.QueryBuildError, match="cannot mix"):
            await tx.stage(TempTreeNode, mixed)

    # 2. pipe.stage with all-explicit PKs preserves explicit IDs
    async with dorm_db.transaction() as tx2:
        async with tx2.pipeline() as pipe2:
            pipe2.stage(
                TempTreeNode,
                [TempTreeNode(node_id=10, parent_id=1), TempTreeNode(node_id=20, parent_id=10)],
            )
            h_exp = pipe2.add(pgd.select(TempTreeNode).order_by(TempTreeNode.node_id.asc()))
        assert [(r.node_id, r.parent_id) for r in h_exp.all()] == [(10, 1), (20, 10)]
