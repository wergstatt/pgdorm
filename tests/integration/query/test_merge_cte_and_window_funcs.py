import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import TestDB, anything, assert_matches, create, make_factory, ne, unordered
from tests.test_support.dorm import DoorEvent, Guest, GuestReview, StageGuestFeed

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


def _guest_merge_from_feeds(feeds: list[StageGuestFeed]) -> pgt.Merge[Guest, StageGuestFeed]:
    return (
        pgd.merge(Guest)
        .using_rows(feeds)
        .on(Guest.email)
        .when_matched_update(first_name=StageGuestFeed.first_name)
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
        )
    )


async def test_merge_on_never_parent_child_bulk_insert_1rtt(dorm_db: TestDB) -> None:
    batch = [
        ("ada@dorm.test", "Ada", "Lovelace", "Spacious", "Loved the mud pool", Decimal("9.5")),
        ("ben@dorm.test", "Ben", "Trunk", "Quiet", "Great hay bales", Decimal("8.0")),
        ("cora@dorm.test", "Cora", "Tusk", "Sunny", "Warm morning breeze", Decimal("9.0")),
    ]
    u = pgd.unnest(
        email=[r[0] for r in batch],
        first_name=[r[1] for r in batch],
        last_name=[r[2] for r in batch],
        title=[r[3] for r in batch],
        body=[r[4] for r in batch],
        score=[r[5] for r in batch],
    )
    inp = pgd.cte("input", pgd.select(u))
    ins_parent = pgd.cte(
        "ins_parent",
        pgd.merge(Guest)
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
    stmt = pgd.with_(
        inp,
        ins_parent,
        query=pgd.insert(GuestReview)
        .from_select(
            pgd.select(ins_parent).columns(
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

    guests_by_id = {g.guest_id: g for g in await dorm_db.all(pgd.select(Guest))}
    assert len(guests_by_id) == 3
    linked = sorted((guests_by_id[rv.guest_id].email, rv.title, rv.score) for rv in reviews)
    assert linked == [
        ("ada@dorm.test", "Spacious", Decimal("9.5")),
        ("ben@dorm.test", "Quiet", Decimal("8.0")),
        ("cora@dorm.test", "Sunny", Decimal("9.0")),
    ]


async def test_insert_many_in_writable_cte_1rtt(dorm_db: TestDB) -> None:
    ins_guests = pgd.cte(
        "ins_guests",
        pgd.insert(Guest)
        .values(
            make_factory(Guest).build_many([{"first_name": "Ivy"}, {"first_name": "Ollie"}]),
        )
        .returning(Guest.guest_id, Guest.first_name),
    )
    stmt = pgd.with_(
        ins_guests,
        query=pgd.insert(GuestReview)
        .from_select(
            pgd.select(ins_guests).columns(
                ins_guests[Guest.guest_id],
                ins_guests[Guest.first_name],
                pgd.lit("welcome review"),
                pgd.lit(Decimal("10.0")),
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
    all_guests = await dorm_db.all(pgd.select(Guest))
    assert {g.guest_id for g in all_guests} == {gid for gid, _ in created}


async def test_merge_source_col_returning_and_cte_upsert_live(dorm_db: TestDB) -> None:
    existing = await create(dorm_db, Guest, email="existing@dorm.test", first_name="Old")

    # MERGE using_rows returning target + source columns + merge_action() across matched & inserted.
    feeds = make_factory(StageGuestFeed).build_many(
        [
            {"email": "existing@dorm.test", "first_name": "Updated"},
            {"email": "brandnew@dorm.test", "first_name": "Fresh"},
        ]
    )
    rows = await dorm_db.all(
        _guest_merge_from_feeds(feeds).returning(
            Guest.guest_id, StageGuestFeed.email, pgd.fn.merge_action()
        )
    )
    assert_matches(
        rows,
        unordered(
            [
                (existing.guest_id, "existing@dorm.test", "UPDATE"),
                (ne(existing.guest_id), "brandnew@dorm.test", "INSERT"),
            ]
        ),
    )

    # MERGE using CTE returning target + cte[col] source column across matched & inserted.
    u = pgd.unnest(
        email=["existing@dorm.test", "third@dorm.test"],
        first_name=["Final", "Third"],
        last_name=["Name", "Guest"],
        note=["matched-note", "inserted-note"],
    )
    stage_cte = pgd.cte("stage_cte", pgd.select(u))
    cte_rows = await dorm_db.all(
        pgd.merge(Guest)
        .using(stage_cte)
        .on(Guest.email)
        .when_matched_update(first_name=stage_cte[Guest.first_name])
        .when_not_matched_insert(
            email=stage_cte[Guest.email],
            first_name=stage_cte[Guest.first_name],
            last_name=stage_cte[Guest.last_name],
        )
        .returning(Guest.guest_id, stage_cte[u.col("note", str)], pgd.fn.merge_action())
    )
    assert_matches(
        cte_rows,
        unordered(
            [
                (anything(), "matched-note", "UPDATE"),
                (anything(), "inserted-note", "INSERT"),
            ]
        ),
    )

    # Standalone MERGE USING <cte> ON FALSE exercises the on_never SQL coverage probe live.
    u_never = pgd.unnest(
        email=["never1@dorm.test", "never2@dorm.test"],
        first_name=["Nora", "Ned"],
        last_name=["Never", "Never"],
        tag=["t1", "t2"],
    )
    never_cte = pgd.cte("never_stage", pgd.select(u_never))
    never_rows = await dorm_db.all(
        pgd.merge(Guest)
        .using(never_cte)
        .on_never()
        .when_not_matched_insert(
            email=never_cte[Guest.email],
            first_name=never_cte[Guest.first_name],
            last_name=never_cte[Guest.last_name],
        )
        .returning(Guest.guest_id, never_cte[u_never.col("tag", str)], pgd.fn.merge_action())
    )
    assert [(tag, act) for _, tag, act in never_rows] == [("t1", "INSERT"), ("t2", "INSERT")]


async def test_percent_rank_and_cume_dist_live(dorm_db: TestDB) -> None:
    guest = await create(dorm_db, Guest)
    await make_factory(GuestReview).create_many(
        dorm_db,
        [
            {"title": "r1", "score": Decimal(10)},
            {"title": "r2", "score": Decimal(20)},
            {"title": "r3", "score": Decimal(20)},
            {"title": "r4", "score": Decimal(40)},
        ],
        guest=guest,
    )
    rows = await dorm_db.all(
        pgd.select(GuestReview)
        .columns(
            GuestReview.title,
            pgd.fn.percent_rank().over(order_by=[GuestReview.score.asc()]),
            pgd.fn.cume_dist().over(order_by=[GuestReview.score.asc()]),
        )
        .order_by(GuestReview.score.asc(), GuestReview.title.asc())
    )
    assert_matches(
        rows,
        [
            ("r1", 0.0, pytest.approx(0.25)),
            ("r2", pytest.approx(1.0 / 3.0), pytest.approx(0.75)),
            ("r3", pytest.approx(1.0 / 3.0), pytest.approx(0.75)),
            ("r4", 1.0, 1.0),
        ],
    )


async def test_create_partition_if_not_exists_live(dorm_db: TestDB) -> None:
    part_name = f"door_event_2031_{uuid.uuid4().hex[:6]}"
    bounds = pgd.PartitionBounds.range(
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
    with pytest.raises(pgd.errors.PostgresError) as exc_info:
        await dorm_db.create_partition(
            DoorEvent, name=part_name, bounds=bounds, if_not_exists=False
        )
    assert exc_info.value.sqlstate == "42P07"


async def test_merge_returning_qualified_overlapping_expressions_live(dorm_db: TestDB) -> None:
    await create(dorm_db, Guest, email="overlap@dorm.test", first_name="Old")
    feeds = make_factory(StageGuestFeed).build_many(
        [
            {"email": "overlap@dorm.test", "first_name": "New"},
            {"email": "fresh@dorm.test", "first_name": "Fresh"},
        ]
    )
    stmt = _guest_merge_from_feeds(feeds).returning(
        pgd.fn.merge_action(),
        pgd.func(
            "concat", Guest.first_name, pgd.lit("/"), StageGuestFeed.first_name, returns=str
        ).alias("name_pair"),
        pgd.func("upper", Guest.email, returns=str).alias("upper_email"),
    )
    rows = await dorm_db.all(stmt)
    assert_matches(
        rows,
        unordered(
            [
                ("UPDATE", "New/New", "OVERLAP@DORM.TEST"),
                ("INSERT", "Fresh/Fresh", "FRESH@DORM.TEST"),
            ]
        ),
    )


async def test_merge_not_matched_by_source_preserves_other_variants_and_soft_deleted_rows_live(
    dorm_db: TestDB,
) -> None:
    from pgdorm.testing import SqlBranchKind, sql_coverage
    from tests.test_support.dorm import CleaningTask, MaintenanceTask, Room, Task
    from tests.test_support.model_fixtures import (
        ReadParityKindType,
        SoftDeleteBankPay,
        SoftDeleteCardPay,
        SoftDeleteNote,
        SoftDeletePay,
    )

    await dorm_db.create_all(
        SoftDeleteNote, ReadParityKindType, SoftDeletePay, SoftDeleteCardPay, SoftDeleteBankPay
    )
    room = await create(dorm_db, Room)

    with sql_coverage() as cov:
        # 1. STI variant only (CleaningTask vs MaintenanceTask): UPDATE & DELETE (where= & full)
        c_keep = await create(dorm_db, CleaningTask, room=room, summary="c-keep")
        c_stale = await create(dorm_db, CleaningTask, room=room, summary="c-stale")
        m_sib = await create(dorm_db, MaintenanceTask, room=room, summary="m-sibling")
        feed_task = pgd.select_expr(pgd.lit(c_keep.task_id).alias("task_id"))

        await dorm_db.execute(
            pgd.merge(CleaningTask)
            .using(feed_task)
            .on(CleaningTask.task_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_update(
                CleaningTask.summary.to("c-updated"),
                where=CleaningTask.summary == "c-stale",
            )
        )
        await dorm_db.execute(
            pgd.merge(CleaningTask)
            .using(feed_task)
            .on(CleaningTask.task_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_update(CleaningTask.summary.to("c-updated-all"))
            .allow_full_table(reason="sync cleaning tasks")
        )
        assert (
            await dorm_db.one(
                pgd.select(MaintenanceTask).where(MaintenanceTask.task_id == m_sib.task_id)
            )
        ).summary == "m-sibling"
        assert (
            await dorm_db.one(
                pgd.select(CleaningTask).where(CleaningTask.task_id == c_stale.task_id)
            )
        ).summary == "c-updated-all"

        c_del_w = await create(dorm_db, CleaningTask, room=room, summary="c-del-where")
        await dorm_db.execute(
            pgd.merge(CleaningTask)
            .using(feed_task)
            .on(CleaningTask.task_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete(where=CleaningTask.task_id == c_del_w.task_id)
        )
        await dorm_db.execute(
            pgd.merge(CleaningTask)
            .using(feed_task)
            .on(CleaningTask.task_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete()
            .allow_full_table(reason="prune missing cleaning tasks")
        )
        remaining_tasks = await dorm_db.all(pgd.select(Task).order_by(Task.task_id.asc()))
        assert [t.task_id for t in remaining_tasks] == [c_keep.task_id, m_sib.task_id]

        # 2. __default_filter__ only (SoftDeleteNote): UPDATE & DELETE (where= & full)
        ts = datetime(2026, 1, 1, tzinfo=UTC)
        n_keep = await dorm_db.insert(SoftDeleteNote(body="n-keep"))
        n_upd = await dorm_db.insert(SoftDeleteNote(body="n-stale"))
        n_soft = await dorm_db.insert(SoftDeleteNote(body="n-deleted", deleted_at=ts))
        feed_note = pgd.select_expr(
            pgd.lit(n_keep.soft_delete_note_id).alias("soft_delete_note_id")
        )

        await dorm_db.execute(
            pgd.merge(SoftDeleteNote)
            .using(feed_note)
            .on(SoftDeleteNote.soft_delete_note_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_update(
                SoftDeleteNote.body.to("n-upd-1"), where=SoftDeleteNote.body == "n-stale"
            )
        )
        await dorm_db.execute(
            pgd.merge(SoftDeleteNote)
            .using(feed_note)
            .on(SoftDeleteNote.soft_delete_note_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_update(SoftDeleteNote.body.to("n-upd-all"))
            .allow_full_table(reason="archive missing active notes")
        )
        assert (
            await dorm_db.one(
                pgd.select(SoftDeleteNote)
                .unfiltered(reason="verify soft-deleted note untouched")
                .where(SoftDeleteNote.soft_delete_note_id == n_soft.soft_delete_note_id)
            )
        ).body == "n-deleted"
        assert (
            await dorm_db.one(
                pgd.select(SoftDeleteNote).where(
                    SoftDeleteNote.soft_delete_note_id == n_upd.soft_delete_note_id
                )
            )
        ).body == "n-upd-all"

        n_del_w = await dorm_db.insert(SoftDeleteNote(body="n-del-w"))
        await dorm_db.execute(
            pgd.merge(SoftDeleteNote)
            .using(feed_note)
            .on(SoftDeleteNote.soft_delete_note_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete(
                where=SoftDeleteNote.soft_delete_note_id == n_del_w.soft_delete_note_id
            )
        )
        await dorm_db.execute(
            pgd.merge(SoftDeleteNote)
            .using(feed_note)
            .on(SoftDeleteNote.soft_delete_note_id)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete()
            .allow_full_table(reason="delete missing active notes")
        )
        all_notes = await dorm_db.all(
            pgd.select(SoftDeleteNote)
            .unfiltered(reason="verify soft-deleted note survived")
            .order_by(SoftDeleteNote.soft_delete_note_id.asc())
        )
        assert [(n.soft_delete_note_id, n.body) for n in all_notes] == [
            (n_keep.soft_delete_note_id, "n-keep"),
            (n_soft.soft_delete_note_id, "n-deleted"),
        ]

        # 3. Combined STI + __default_filter__ (SoftDeleteCardPay vs SoftDeleteBankPay + soft)
        p_keep = await dorm_db.insert(SoftDeleteCardPay(ref="c-keep", status="live"))
        p_upd = await dorm_db.insert(SoftDeleteCardPay(ref="c-stale", status="live"))
        p_soft = await dorm_db.insert(
            SoftDeleteCardPay(ref="c-soft", status="trash", deleted_at=ts)
        )
        b_sib = await dorm_db.insert(SoftDeleteBankPay(ref="b-sib", status="bank-live"))
        feed_card = pgd.select_expr(pgd.lit("c-keep").alias("ref"))

        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on(SoftDeleteCardPay.ref)
            .when_matched_do_nothing()
            .when_not_matched_by_source_update(
                SoftDeleteCardPay.status.to("card-stale"),
                where=SoftDeleteCardPay.ref == "c-stale",
            )
        )
        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on(SoftDeleteCardPay.ref)
            .when_matched_do_nothing()
            .when_not_matched_by_source_update(SoftDeleteCardPay.status.to("card-swept"))
            .allow_full_table(reason="sweep unmatched active card rows")
        )
        # on_never() update also scopes to active SoftDeleteCardPay only
        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on_never()
            .when_not_matched_by_source_update(
                SoftDeleteCardPay.status.to("card-never"),
                where=SoftDeleteCardPay.ref == "c-stale",
            )
        )
        p_del_w = await dorm_db.insert(SoftDeleteCardPay(ref="c-del-w", status="live"))
        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on(SoftDeleteCardPay.ref)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete(where=SoftDeleteCardPay.ref == p_del_w.ref)
        )
        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on(SoftDeleteCardPay.ref)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete()
            .allow_full_table(reason="delete unmatched active card rows")
        )
        surviving = await dorm_db.all(
            pgd.select(SoftDeletePay)
            .unfiltered(reason="check all STI + soft-deleted rows")
            .order_by(SoftDeletePay.soft_delete_pay_id.asc())
        )
        assert [(r.ref, r.status) for r in surviving] == [
            (p_keep.ref, "live"),
            (p_soft.ref, "trash"),
            (b_sib.ref, "bank-live"),
        ]
        _ = p_upd

        # .unfiltered(reason=...) reaches soft-deleted card rows while sparing sibling bank rows.
        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on(SoftDeleteCardPay.ref)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete()
            .allow_full_table(reason="purge soft-deleted card rows too")
            .unfiltered(reason="include soft-deleted card rows")
        )
        after_unf = await dorm_db.all(
            pgd.select(SoftDeletePay)
            .unfiltered(reason="verify sibling bank variant still intact")
            .order_by(SoftDeletePay.soft_delete_pay_id.asc())
        )
        assert [(r.ref, r.status) for r in after_unf] == [
            ("c-keep", "live"),
            ("b-sib", "bank-live"),
        ]
    report = cov.report()
    merge_qs = [q for q in report.queries if q.sql.startswith("MERGE INTO")]
    assert len(merge_qs) == 14
    for q in report.queries:
        assert q.probe_errors == ()

    # Probe accuracy: when only sibling bank row is unmatched, by-source arm stays unhit.
    with sql_coverage() as cov_empty:
        await dorm_db.execute(
            pgd.merge(SoftDeleteCardPay)
            .using(feed_card)
            .on(SoftDeleteCardPay.ref)
            .when_matched_do_nothing()
            .when_not_matched_by_source_delete()
            .allow_full_table(reason="no unmatched card rows left")
        )
    q_empty = next(q for q in cov_empty.report().queries if not q.sql.startswith("-- "))
    assert q_empty.probe_errors == ()
    covered_outcomes = {
        b.outcome for b in q_empty.covered_branches if b.kind == SqlBranchKind.MERGE_ARM
    }
    assert covered_outcomes == {"clause[0]:matched"}
