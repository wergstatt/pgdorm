import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import DoorEvent, Guest, GuestReview, Species, StageGuestFeed

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_merge_on_never_parent_child_bulk_insert_1rtt(dorm_db: TestDB) -> None:
    batch = [
        ("ada@dorm.test", "Ada", "Lovelace", "Spacious", "Loved the mud pool", Decimal("9.5")),
        ("ben@dorm.test", "Ben", "Trunk", "Quiet", "Great hay bales", Decimal("8.0")),
        ("cora@dorm.test", "Cora", "Tusk", "Sunny", "Warm morning breeze", Decimal("9.0")),
    ]
    u = pg.unnest(
        email=[r[0] for r in batch],
        first_name=[r[1] for r in batch],
        last_name=[r[2] for r in batch],
        title=[r[3] for r in batch],
        body=[r[4] for r in batch],
        score=[r[5] for r in batch],
    )
    inp = pg.cte("input", pg.select(u))
    ins_parent = pg.cte(
        "ins_parent",
        pg.merge(Guest)
        .using(inp)
        .on_never()
        .when_not_matched_insert(
            email=inp[Guest.email],
            first_name=inp[Guest.first_name],
            last_name=inp[Guest.last_name],
        )
        .returning(
            Guest.guest_id,
            inp[GuestReview.title],
            inp[GuestReview.body],
            inp[GuestReview.score],
        ),
    )
    stmt = pg.with_(
        inp,
        ins_parent,
        query=pg.insert(GuestReview)
        .from_select(
            pg.select(ins_parent).columns(
                ins_parent[Guest.guest_id],
                ins_parent[GuestReview.title],
                ins_parent[GuestReview.body],
                ins_parent[GuestReview.score],
            ),
            columns=[
                GuestReview.guest_id,
                GuestReview.title,
                GuestReview.body,
                GuestReview.score,
            ],
        )
        .returning(GuestReview),
    )

    async with dorm_db.trace() as tr:
        reviews = await dorm_db.all(stmt)

    assert tr.rtts == 1
    assert len(reviews) == 3

    guests_by_id = {g.guest_id: g for g in await dorm_db.all(pg.select(Guest))}
    assert len(guests_by_id) == 3
    linked = sorted((guests_by_id[rv.guest_id].email, rv.title, rv.score) for rv in reviews)
    assert linked == [
        ("ada@dorm.test", "Spacious", Decimal("9.5")),
        ("ben@dorm.test", "Quiet", Decimal("8.0")),
        ("cora@dorm.test", "Sunny", Decimal("9.0")),
    ]


async def test_insert_many_in_writable_cte_1rtt(dorm_db: TestDB) -> None:
    ins_guests = pg.cte(
        "ins_guests",
        pg.insert_many(
            Guest,
            [
                Guest(email="im1@dorm.test", first_name="Ivy", last_name="Ivory"),
                Guest(email="im2@dorm.test", first_name="Ollie", last_name="Oak"),
            ],
        ).returning(Guest.guest_id, Guest.first_name),
    )
    stmt = pg.with_(
        ins_guests,
        query=pg.insert(GuestReview)
        .from_select(
            pg.select(ins_guests).columns(
                ins_guests[Guest.guest_id],
                ins_guests[Guest.first_name],
                pg.lit("welcome review"),
                pg.lit(Decimal("10.0")),
            ),
            columns=[
                GuestReview.guest_id,
                GuestReview.title,
                GuestReview.body,
                GuestReview.score,
            ],
        )
        .returning(GuestReview.guest_id, GuestReview.title),
    )

    async with dorm_db.trace() as tr:
        created = await dorm_db.all(stmt)

    assert tr.rtts == 1
    assert sorted(title for _, title in created) == ["Ivy", "Ollie"]
    all_guests = await dorm_db.all(pg.select(Guest))
    assert {g.guest_id for g in all_guests} == {gid for gid, _ in created}


async def test_merge_source_col_returning_and_cte_upsert_live(dorm_db: TestDB) -> None:
    existing = await dorm_db.insert(
        Guest(email="existing@dorm.test", first_name="Old", last_name="Name")
    )

    # MERGE using_rows returning target + source columns + merge_action() across matched & inserted.
    feeds = [
        StageGuestFeed(
            email="existing@dorm.test",
            first_name="Updated",
            last_name="Name",
            species_type_id=Species.SAVANNA,
        ),
        StageGuestFeed(
            email="brandnew@dorm.test",
            first_name="Fresh",
            last_name="Guest",
            species_type_id=Species.FOREST,
        ),
    ]
    rows = await dorm_db.all(
        pg.merge(Guest)
        .using_rows(feeds)
        .on(Guest.email)
        .when_matched_update(first_name=StageGuestFeed.first_name)
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
        )
        .returning(Guest.guest_id, StageGuestFeed.email, pg.merge_action())
    )
    by_email = {email: (gid, action) for gid, email, action in rows}
    assert by_email["existing@dorm.test"] == (existing.guest_id, "UPDATE")
    assert by_email["brandnew@dorm.test"][1] == "INSERT"
    assert by_email["brandnew@dorm.test"][0] != existing.guest_id

    # MERGE using CTE returning target + cte[col] source column across matched & inserted.
    u = pg.unnest(
        email=["existing@dorm.test", "third@dorm.test"],
        first_name=["Final", "Third"],
        last_name=["Name", "Guest"],
        note=["matched-note", "inserted-note"],
    )
    stage_cte = pg.cte("stage_cte", pg.select(u))
    cte_rows = await dorm_db.all(
        pg.merge(Guest)
        .using(stage_cte)
        .on(Guest.email)
        .when_matched_update(first_name=stage_cte[Guest.first_name])
        .when_not_matched_insert(
            email=stage_cte[Guest.email],
            first_name=stage_cte[Guest.first_name],
            last_name=stage_cte[Guest.last_name],
        )
        .returning(Guest.guest_id, stage_cte[u.col("note", str)], pg.merge_action())
    )
    by_note = {note: action for _, note, action in cte_rows}
    assert by_note == {"matched-note": "UPDATE", "inserted-note": "INSERT"}

    # Standalone MERGE USING <cte> ON FALSE exercises the on_never SQL coverage probe live.
    u_never = pg.unnest(
        email=["never1@dorm.test", "never2@dorm.test"],
        first_name=["Nora", "Ned"],
        last_name=["Never", "Never"],
        tag=["t1", "t2"],
    )
    never_cte = pg.cte("never_stage", pg.select(u_never))
    never_rows = await dorm_db.all(
        pg.merge(Guest)
        .using(never_cte)
        .on_never()
        .when_not_matched_insert(
            email=never_cte[Guest.email],
            first_name=never_cte[Guest.first_name],
            last_name=never_cte[Guest.last_name],
        )
        .returning(Guest.guest_id, never_cte[u_never.col("tag", str)], pg.merge_action())
    )
    assert [(tag, act) for _, tag, act in never_rows] == [("t1", "INSERT"), ("t2", "INSERT")]


async def test_percent_rank_and_cume_dist_live(dorm_db: TestDB) -> None:
    guest = await dorm_db.insert(Guest(email="rank@dorm.test", first_name="Rank", last_name="Test"))
    await dorm_db.insert_many(
        [
            GuestReview(guest_id=guest.guest_id, title="r1", body="b", score=Decimal(10)),
            GuestReview(guest_id=guest.guest_id, title="r2", body="b", score=Decimal(20)),
            GuestReview(guest_id=guest.guest_id, title="r3", body="b", score=Decimal(20)),
            GuestReview(guest_id=guest.guest_id, title="r4", body="b", score=Decimal(40)),
        ]
    )
    rows = await dorm_db.all(
        pg.select(GuestReview)
        .columns(
            GuestReview.title,
            pg.percent_rank().over(order_by=[GuestReview.score.asc()]),
            pg.cume_dist().over(order_by=[GuestReview.score.asc()]),
        )
        .order_by(GuestReview.score.asc(), GuestReview.title.asc())
    )
    assert len(rows) == 4
    expected = [
        ("r1", 0.0, 0.25),
        ("r2", 1.0 / 3.0, 0.75),
        ("r3", 1.0 / 3.0, 0.75),
        ("r4", 1.0, 1.0),
    ]
    for (title, pr, cd), (exp_t, exp_pr, exp_cd) in zip(rows, expected, strict=True):
        assert title == exp_t
        assert pr == pytest.approx(exp_pr)
        assert cd == pytest.approx(exp_cd)


async def test_create_partition_if_not_exists_live(dorm_db: TestDB) -> None:
    part_name = f"door_event_2031_{uuid.uuid4().hex[:6]}"
    bounds = pgm.PartitionBounds.range(
        datetime(2031, 1, 1, tzinfo=UTC),
        datetime(2031, 2, 1, tzinfo=UTC),
    )
    sql1 = await dorm_db.create_partition(
        DoorEvent, name=part_name, bounds=bounds, if_not_exists=True
    )
    assert "IF NOT EXISTS" in sql1
    # Idempotent re-run succeeds cleanly.
    await dorm_db.create_partition(DoorEvent, name=part_name, bounds=bounds, if_not_exists=True)

    # Strict mode raises PostgreSQL 42P07 duplicate_table.
    with pytest.raises(pg.PostgresError) as exc_info:
        await dorm_db.create_partition(
            DoorEvent, name=part_name, bounds=bounds, if_not_exists=False
        )
    assert exc_info.value.sqlstate == "42P07"


async def test_merge_returning_qualified_overlapping_expressions_live(dorm_db: TestDB) -> None:
    await dorm_db.insert(Guest(email="overlap@dorm.test", first_name="Old", last_name="Tusk"))
    feeds = [
        StageGuestFeed(
            email="overlap@dorm.test",
            first_name="New",
            last_name="Tusk",
            species_type_id=Species.SAVANNA,
        ),
        StageGuestFeed(
            email="fresh@dorm.test",
            first_name="Fresh",
            last_name="Trunk",
            species_type_id=Species.FOREST,
        ),
    ]
    stmt = (
        pg.merge(Guest)
        .using_rows(feeds)
        .on(Guest.email)
        .when_matched_update(first_name=StageGuestFeed.first_name)
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
        )
        .returning(
            pg.merge_action(),
            pg.func(
                "concat", Guest.first_name, pg.lit("/"), StageGuestFeed.first_name, returns=str
            ).alias("name_pair"),
            pg.func("upper", Guest.email, returns=str).alias("upper_email"),
        )
    )
    rows = await dorm_db.all(stmt)
    by_email = {upper_email: (action, pair) for action, pair, upper_email in rows}
    assert by_email["OVERLAP@DORM.TEST"] == ("UPDATE", "New/New")
    assert by_email["FRESH@DORM.TEST"] == ("INSERT", "Fresh/Fresh")
