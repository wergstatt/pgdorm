from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.relations.links.schema import Member, Project, ProjectMembership, Role
from tests.test_support.dorm import Booking, BookingGuest, FrontDeskNote, Guest
from tests.test_support.factories import seed_full_dorm


async def test_ternary_link_auto_index_dedup_and_chained_using_joins(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Member, Project, Role, ProjectMembership)

    # Verify leftmost-prefix dedup in live PG 18 `pg_indexes`:
    # Own PK `project_membership_id` + `UNIQUE (tenant_id, member_id, project_id, role_id)`
    # covers `(tenant_id, member_id)` so NO redundant index is created, while
    # `(tenant_id, project_id)` and `(tenant_id, role_id)` ARE auto-indexed!
    idx_rows = await pg_db.all(
        pg.select(pgm.PgIndexes)
        .columns(pgm.PgIndexes.indexname)
        .where(
            (pgm.PgIndexes.schemaname == pg_db.schema)
            & (pgm.PgIndexes.tablename == "project_membership")
        )
        .order_by(pgm.PgIndexes.indexname.asc())
    )
    idx_names = [r[0] for r in idx_rows]
    pm_snap = pgm.snapshot_from_tables(
        Member, Project, Role, ProjectMembership, schema=pg_db.schema
    ).tables["project_membership"]
    assert pm_snap.primary_key_name is not None
    expected_idx_names = sorted(
        [
            pm_snap.primary_key_name,
            *(u.name for u in pm_snap.unique_constraints),
            *(i.name for i in pm_snap.indexes),
        ]
    )
    assert idx_names == expected_idx_names

    members = await pg_db.all(
        pg.insert_many(
            Member,
            [
                Member(tenant_id=1, email="alice@acme.io"),
                Member(tenant_id=1, email="bob@acme.io"),
            ],
        ).returning(Member)
    )
    proj = await pg_db.one(
        pg.insert(Project).values(Project(tenant_id=1, slug="core")).returning(Project)
    )
    roles = await pg_db.all(
        pg.insert_many(
            Role,
            [
                Role(tenant_id=1, name="owner"),
                Role(tenant_id=1, name="reviewer"),
            ],
        ).returning(Role)
    )
    await pg_db.all(
        pg.insert_many(
            ProjectMembership,
            [
                ProjectMembership(
                    tenant_id=1,
                    member_id=members[0].member_id,
                    project_id=proj.project_id,
                    role_id=roles[0].role_id,
                ),
                ProjectMembership(
                    tenant_id=1,
                    member_id=members[1].member_id,
                    project_id=proj.project_id,
                    role_id=roles[1].role_id,
                ),
            ],
        ).returning(ProjectMembership)
    )

    # Chained 4-table composite `JOIN ... USING (...)` with strict `require_using=True`!
    q_roster = (
        pg.select(ProjectMembership)
        .join(Member, require_using=True)
        .join(Project, require_using=True)
        .join(Role, require_using=True)
        .columns(Project.slug, Member.email, Role.name)
        .where(
            (ProjectMembership.tenant_id == 1) & (ProjectMembership.project_id == proj.project_id)
        )
        .order_by(Member.member_id.asc())
        .tag("links.project_roster")
    )
    roster = await pg_db.all(q_roster)
    assert roster == pg_snapshot(name="ternary_project_roster")

    plan_roster = await pg_db.explain(q_roster, disable_seqscan=True)
    plan_roster.assert_no_seq_scan()
    # Every table in the 4-way USING join uses an index (zero Seq Scans!)
    for tbl_cls in (Member, Project, Role):
        uq_name = tbl_cls.__pg_resolved_uniques__[0].name
        assert uq_name is not None
        plan_roster.assert_uses_index(uq_name)

    # Querying by the non-prefix composite FK `(tenant_id, project_id)` directly:
    q_by_project = (
        pg.select(ProjectMembership)
        .where(
            (ProjectMembership.tenant_id == 1) & (ProjectMembership.project_id == proj.project_id)
        )
        .tag("links.memberships_by_project")
    )
    plan_by_project = await pg_db.explain(q_by_project, disable_seqscan=True)
    plan_by_project.assert_no_seq_scan()
    proj_fk_idx = next(i.name for i in pm_snap.indexes if i.columns == ("tenant_id", "project_id"))
    plan_by_project.assert_uses_index(proj_fk_idx)


async def test_typed_projections_and_xmin_optimistic_locking(
    pg_db: TestDB,
) -> None:
    class NrAuthor(pg.Table, optimistic_lock=True, schema="public"):
        nr_author_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col()
        bio: pg.Col[str | None] = pg.col(default=None)

    Author = NrAuthor

    await pg_db.create_all(Author)

    # E9: INSERT RETURNING hydrates PostgreSQL system `xmin`
    ada = await pg_db.one(
        pg.insert(Author).values(Author(name="Ada", bio="Pioneer")).returning(Author)
    )
    grace = await pg_db.one(
        pg.insert(Author).values(Author(name="Grace", bio="Compiler")).returning(Author)
    )
    assert isinstance(ada.xmin, int)
    assert ada.xmin > 0

    # E8: ty statically infers exact tuple element types for .columns(...) and .returning(...)
    proj_2: list[tuple[int, str]] = await pg_db.all(
        pg.select(Author).columns(Author.nr_author_id, Author.name).order_by(Author.name.asc())
    )
    assert proj_2 == [(ada.nr_author_id, "Ada"), (grace.nr_author_id, "Grace")]

    ret_2: tuple[int, str] = await pg_db.one(
        pg.update(Author)
        .set(bio="Mathematician")
        .where(Author.nr_author_id == ada.nr_author_id)
        .returning(Author.nr_author_id, Author.name)
    )
    assert ret_2 == (ada.nr_author_id, "Ada")

    # E9: Stale `ada.xmin` after the concurrent UPDATE above MUST raise OptimisticLockError!
    with pytest.raises(pg.OptimisticLockError, match="Concurrent modification"):
        await pg_db.update_versioned(ada, pg.Patch(Author, bio="Stale write"))

    # Freshly loaded `ada_fresh` has updated `xmin`; update_versioned succeeds in 1 RTT!
    ada_fresh = await pg_db.one(pg.select(Author).where(Author.nr_author_id == ada.nr_author_id))
    assert ada_fresh.xmin is not None
    assert ada_fresh.xmin != ada.xmin
    async with pg_db.trace() as tr_ver:
        ada_v2 = await pg_db.update_versioned(ada_fresh, pg.Patch(Author, bio="Analyst"))
    assert tr_ver.rtts == 1
    assert ada_v2.bio == "Analyst"
    assert ada_v2.xmin is not None
    assert ada_v2.xmin != ada_fresh.xmin

    # E9 guardrails: unsaved instance (xmin=None) and non-locked table
    with pytest.raises(pg.OptimisticLockError, match="without a hydrated xmin"):
        await pg_db.update_versioned(Author(name="Unsaved"), pg.Patch(Author, bio="x"))

    class NrPlain(pg.Table, schema="public"):
        nr_plain_id: pg.Col[int] = pg.pk(default=pg.identity())
        val: pg.Col[str] = pg.col()

    PlainRow = NrPlain

    with pytest.raises(pg.SchemaLintError, match="optimistic_lock=True"):
        await pg_db.update_versioned(PlainRow(nr_plain_id=1, val="a"), pg.Patch(PlainRow, val="b"))


async def test_booking_guests_link_many_guests_to_many_bookings(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    async with dorm_db.trace() as tr:
        party = await dorm_db.all(
            pg.select(Booking)
            .join(BookingGuest)
            .join(Guest, via=BookingGuest.guest_id)
            .columns(Booking.reference_code, Guest.first_name)
            .where(Booking.booking_id == seed.bookings[0].booking_id)
            .order_by(Guest.first_name.asc())
        )
    assert tr.rtts == 1
    assert [name for _, name in party] == ["Jumbo", "Pip"]


async def test_front_desk_note_rejects_stale_xmin_updates(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    note = await dorm_db.one(
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=seed.dormitories[0].dormitory_id, message="Extra hay"))
        .returning(FrontDeskNote)
    )
    by_id = pg.select(FrontDeskNote).where(
        FrontDeskNote.front_desk_note_id == note.front_desk_note_id
    )
    first, stale = await dorm_db.one(by_id), await dorm_db.one(by_id)
    await dorm_db.update_versioned(first, pg.Patch(FrontDeskNote, message="Extra hay + peanuts"))
    with pytest.raises(pg.OptimisticLockError):
        await dorm_db.update_versioned(stale, pg.Patch(FrontDeskNote, message="Quiet floor"))
    assert (await dorm_db.one(by_id)).message == "Extra hay + peanuts"
