"""Live PostgreSQL 19 matrix for prepared slot binders, `SYSTEM_XID_COLS`, and `pg.case`."""

from datetime import date
from typing import cast

import pgdorm as pgd
from pgdorm.model import Box, Point
from pgdorm.testing import TestDB, assert_matches, each, ge, gt, has_length, instance_of
from tests.test_support.dorm import Booking, Dormitory, Email, Guest, Region
from tests.test_support.factories import seed_full_dorm
from tests.test_support.model_fixtures import AuditTag, ClickPayload, MemberProfile, ProfilePrefs


async def test_live_prepared_type_decorator_select_update_and_insert(dorm_db: TestDB) -> None:
    env = await seed_full_dorm(dorm_db)
    target = env.guests[0]
    upper_email = target.email.upper()

    pq_typed = pgd.prepare(pgd.select(Guest).where(Guest.email == pgd.param("e", Email)))
    pq_str = pgd.prepare(pgd.select(Guest).where(Guest.email == pgd.param("e", str)))
    pq_fn = pgd.prepare(lambda e: pgd.select(Guest).where(Guest.email == e))
    pq_any = pgd.prepare(
        pgd.select(Guest)
        .where(Guest.email.in_any(pgd.param("es", list[str])))
        .order_by(Guest.guest_id.asc())
    )

    assert (await dorm_db.one(pq_typed.bind(e=upper_email))).guest_id == target.guest_id
    assert (await dorm_db.one(pq_str.bind(upper_email))).guest_id == target.guest_id
    assert (await dorm_db.one(pq_fn.bind(upper_email))).guest_id == target.guest_id
    two_upper = [env.guests[0].email.upper(), env.guests[1].email.upper()]
    got_any = await dorm_db.all(pq_any.bind(es=two_upper))
    assert [g.guest_id for g in got_any] == sorted([env.guests[0].guest_id, env.guests[1].guest_id])

    pq_ins = pgd.prepare(
        pgd.insert(Guest)
        .values(first_name="Prep", last_name="Guest", email=pgd.param("e", str))
        .returning(Guest)
    )
    created = await dorm_db.one(pq_ins.bind(e="PREP.ONE@HERD.ORG"))
    assert created.email == "prep.one@herd.org"

    pq_ins_fn = pgd.prepare(
        lambda e: (
            pgd.insert(Guest)
            .values(Guest(first_name="Prep", last_name="Lambda", email=e))
            .on_conflict_do_update(Guest.email, first_name="Updated", email=e)
            .returning(Guest)
        )
    )
    created2 = await dorm_db.one(pq_ins_fn.bind("PREP.TWO@HERD.ORG"))
    assert created2.email == "prep.two@herd.org"
    upserted = await dorm_db.one(pq_ins_fn.bind("PREP.TWO@HERD.ORG"))
    assert upserted.guest_id == created2.guest_id
    assert upserted.first_name == "Updated"
    assert upserted.email == "prep.two@herd.org"

    pq_upd = pgd.prepare(
        pgd.update(Guest)
        .set(email=pgd.param("new_e", str))
        .where(Guest.email == pgd.param("old_e", str))
        .returning(Guest)
    )
    updated = await dorm_db.one(
        pq_upd.bind(new_e="PREP.RENAMED@HERD.ORG", old_e="PREP.ONE@HERD.ORG")
    )
    assert updated.guest_id == created.guest_id
    assert updated.email == "prep.renamed@herd.org"


async def test_live_prepared_jsonb_insert_select_and_update(pg_db: TestDB) -> None:
    await pg_db.create_all(MemberProfile)

    pq_ins = pgd.prepare(
        pgd.insert(MemberProfile)
        .values(
            MemberProfile(
                prefs=cast(ProfilePrefs, pgd.param("p", ProfilePrefs)),
                audit=cast(AuditTag, pgd.param("a", AuditTag)),
                payload=ClickPayload(target="hero"),
            )
        )
        .returning(MemberProfile)
    )
    initial_prefs = ProfilePrefs(theme="dark", alerts=False, tags=["beta"])
    initial_audit = AuditTag(source="api", score=7)
    row = await pg_db.one(pq_ins.bind(p=initial_prefs, a=initial_audit))
    assert row.prefs == initial_prefs
    assert row.audit == initial_audit

    pq_sel = pgd.prepare(
        pgd.select(MemberProfile).where(
            (MemberProfile.prefs == pgd.param("p", ProfilePrefs))
            & (MemberProfile.prefs.json_text(pgd.param("k", str)) == "dark")
            & MemberProfile.prefs.json_contains(pgd.param("p_sub", ProfilePrefs))
        )
    )
    found = await pg_db.one(pq_sel.bind(p=initial_prefs, k="theme", p_sub=initial_prefs))
    assert found.member_profile_id == row.member_profile_id

    pq_upd = pgd.prepare(
        pgd.update(MemberProfile)
        .set(prefs=pgd.param("p", ProfilePrefs))
        .where(MemberProfile.member_profile_id == pgd.param("mid", int))
        .returning(MemberProfile)
    )
    next_prefs = ProfilePrefs(theme="solarized", alerts=True, tags=["prod"])
    updated = await pg_db.one(pq_upd.bind(p=next_prefs, mid=row.member_profile_id))
    assert updated.prefs == next_prefs


async def test_live_update_from_returning_xmax_and_case_geom_range_containment(
    dorm_db: TestDB,
) -> None:
    env = await seed_full_dorm(dorm_db)

    # UPDATE ... FROM ... RETURNING pg.xmax(Region), pg.xmin(Region) qualifies without PG 42702
    rows = await dorm_db.all(
        pgd.update(Region)
        .from_(Dormitory)
        .set(name=Region.name)
        .where(Region.region_id == Dormitory.region_id)
        .returning(Region.region_id, pgd.xmax(Region), pgd.xmin(Region))
    )
    assert_matches(
        rows,
        has_length(gt(0))
        & each([instance_of(int), instance_of(int, ge(0)), instance_of(int, gt(0))]),
    )

    # WriteCte returning pg.xmax(Region) exposes typed xid column to outer SELECT
    target_rid = env.regions[0].region_id
    wcte = pgd.cte(
        "upd_r",
        pgd.update(Region)
        .set(name=Region.name)
        .where(Region.region_id == target_rid)
        .returning(Region.region_id, pgd.xmax(Region), pgd.xmin(Region)),
    )
    cte_row = await dorm_db.one(
        pgd.with_(
            wcte,
            query=pgd.select(wcte).columns(
                wcte[Region.region_id], wcte[pgd.xmax(Region)], wcte[pgd.xmin(Region)]
            ),
        )
    )
    assert_matches(cte_row, [target_rid, instance_of(int, ge(0)), instance_of(int, gt(0))])

    # pg.case(...) infers daterange and geometric box/point types on live PG 19
    sample_booking = env.bookings[0]
    in_day = sample_booking.stay.lower
    assert isinstance(in_day, date)
    range_hit = await dorm_db.one(
        pgd.select(Booking)
        .columns(pgd.case((Booking.booking_id > 0, Booking.stay), else_=None).contains(in_day))
        .where(Booking.booking_id == sample_booking.booking_id)
    )
    assert range_hit[0] is True

    pq_box_case = pgd.prepare(
        pgd.select(Region)
        .columns(
            pgd.case(
                (Region.region_id > 0, pgd.cast(pgd.lit("((10,10),(0,0))"), Box)), else_=None
            ).contains(pgd.param("pt", Point))
        )
        .where(Region.region_id == target_rid)
    )
    assert (await dorm_db.one(pq_box_case.bind(pt=Point(5, 5))))[0] is True
    assert (await dorm_db.one(pq_box_case.bind(pt=Point(99, 99))))[0] is False

    pq_pt_case = pgd.prepare(
        pgd.select(Region)
        .columns(
            pgd.case(
                (Region.region_id > 0, pgd.cast(pgd.lit("(5,5)"), Point)), else_=None
            ).contained_by(pgd.param("bx", Box))
        )
        .where(Region.region_id == target_rid)
    )
    assert (await dorm_db.one(pq_pt_case.bind(bx=Box.from_bounds(0, 0, 10, 10))))[0] is True
    assert (await dorm_db.one(pq_pt_case.bind(bx=Box.from_bounds(20, 20, 30, 30))))[0] is False
