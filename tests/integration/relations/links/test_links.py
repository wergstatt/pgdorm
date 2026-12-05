from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.relations.links.schema import Member, Project, ProjectMembership, Role
from tests.test_support.dorm import Booking, BookingGuest, FrontDeskNote, Guest, Region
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
        pg.select(pgm_catalog.PgIndexes)
        .columns(pgm_catalog.PgIndexes.indexname)
        .where(
            (pgm_catalog.PgIndexes.schemaname == pg_db.schema)
            & (pgm_catalog.PgIndexes.tablename == "project_membership")
        )
        .order_by(pgm_catalog.PgIndexes.indexname.asc())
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
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    dorm_id = seed.dormitories[0].dormitory_id

    # E9: INSERT RETURNING hydrates PostgreSQL system `xmin`
    ada = await dorm_db.one(
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm_id, message="Ada"))
        .returning(FrontDeskNote)
    )
    grace = await dorm_db.one(
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm_id, message="Grace"))
        .returning(FrontDeskNote)
    )
    assert isinstance(ada.xmin, int)
    assert ada.xmin > 0

    # E8: ty statically infers exact tuple element types for .columns(...) and .returning(...)
    proj_2: list[tuple[int, str]] = await dorm_db.all(
        pg.select(FrontDeskNote)
        .columns(FrontDeskNote.front_desk_note_id, FrontDeskNote.message)
        .where(
            FrontDeskNote.front_desk_note_id.in_any(
                [ada.front_desk_note_id, grace.front_desk_note_id]
            )
        )
        .order_by(FrontDeskNote.message.asc())
    )
    assert proj_2 == [(ada.front_desk_note_id, "Ada"), (grace.front_desk_note_id, "Grace")]

    ret_2: tuple[int, str] = await dorm_db.one(
        pg.update(FrontDeskNote)
        .set(message="Mathematician")
        .where(FrontDeskNote.front_desk_note_id == ada.front_desk_note_id)
        .returning(FrontDeskNote.front_desk_note_id, FrontDeskNote.message)
    )
    assert ret_2 == (ada.front_desk_note_id, "Mathematician")

    # E9: Stale `ada.xmin` after the concurrent UPDATE above MUST raise OptimisticLockError!
    with pytest.raises(pg.OptimisticLockError, match="Concurrent modification"):
        await dorm_db.update_versioned(ada, pg.Patch(FrontDeskNote, message="Stale write"))

    # Freshly loaded `ada_fresh` has updated `xmin`; update_versioned succeeds in 1 RTT!
    ada_fresh = await dorm_db.one(
        pg.select(FrontDeskNote).where(FrontDeskNote.front_desk_note_id == ada.front_desk_note_id)
    )
    assert ada_fresh.xmin is not None
    assert ada_fresh.xmin != ada.xmin
    async with dorm_db.trace() as tr_ver:
        ada_v2 = await dorm_db.update_versioned(
            ada_fresh, pg.Patch(FrontDeskNote, message="Analyst")
        )
    assert tr_ver.rtts == 1
    assert ada_v2.message == "Analyst"
    assert ada_v2.xmin is not None
    assert ada_v2.xmin != ada_fresh.xmin

    # E9 guardrails: unsaved instance (xmin=None) and non-locked table
    with pytest.raises(pg.OptimisticLockError, match="without a hydrated xmin"):
        await dorm_db.update_versioned(
            FrontDeskNote(dormitory_id=dorm_id, message="Unsaved"),
            pg.Patch(FrontDeskNote, message="x"),
        )

    with pytest.raises(pg.SchemaLintError, match="optimistic_lock=True"):
        await dorm_db.update_versioned(
            Region(region_id=1, code="EUR", name="Europe"),
            pg.Patch(Region, name="Updated"),
        )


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
