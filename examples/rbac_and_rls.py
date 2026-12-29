# Declarative RBAC roles, grants, subquery RLS policies, ScopedPool, and RBAC migrations.

import asyncio

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import assert_rls_coverage
from schema import DATABASE_URL

SCHEMA = "rbac_wing"

CURRENT_WING = pgd.setting("app.wing_id", int)
CURRENT_STAFF = pgd.setting("app.staff_handle", str)

WING_APP_ROLE = pgd.Role("dorm_wing_app")
WING_AUDITOR_ROLE = pgd.Role("dorm_wing_auditor")


class DormWing(pgd.Table, schema=SCHEMA):
    dorm_wing_id: pgd.Col[int] = pgd.pk()
    code: pgd.Col[str] = pgd.col(unique=True)


class WingStaff(pgd.Table, schema=SCHEMA):
    wing_staff_id: pgd.Col[int] = pgd.pk()
    dorm_wing_id: pgd.Col[int] = pgd.fk(DormWing, on_delete=pgd.enums.OnDelete.CASCADE)
    staff_handle: pgd.Col[str] = pgd.col(unique=True)


class WingJournal(pgd.Table, schema=SCHEMA):
    wing_journal_id: pgd.Col[int] = pgd.pk()
    dorm_wing_id: pgd.Col[int] = pgd.fk(DormWing, on_delete=pgd.enums.OnDelete.CASCADE)
    is_public: pgd.Col[bool] = pgd.col(default=False)
    entry: pgd.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "wing_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(WING_APP_ROLE, WING_AUDITOR_ROLE),
                using=cls.is_public
                | pgd.exists(
                    pgd.select(WingStaff)
                    .columns(WingStaff.wing_staff_id)
                    .where(
                        (WingStaff.dorm_wing_id == cls.dorm_wing_id)
                        & (WingStaff.staff_handle == CURRENT_STAFF.current())
                    )
                ),
            ),
            pgd.Policy(
                "wing_write",
                cmd=pgd.enums.PolicyCmd.INSERT,
                roles=(WING_APP_ROLE,),
                with_check=cls.dorm_wing_id == CURRENT_WING.current(),
            ),
        )


class WingJournalNote(pgd.Table, schema=SCHEMA):
    wing_journal_note_id: pgd.Col[int] = pgd.pk()
    wing_journal_id: pgd.Col[int] = pgd.fk(WingJournal, on_delete=pgd.enums.OnDelete.CASCADE)
    note: pgd.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "note_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(WING_APP_ROLE,),
                using=pgd.policy_of(WingJournal, cmd=pgd.enums.PolicyCmd.SELECT),
            ),
        )


RBAC_REGISTRY = pgd.Registry(
    DormWing,
    WingStaff,
    WingJournal,
    WingJournalNote,
    roles={
        WING_APP_ROLE: (pgd.Grant.tables(SCHEMA),),
        WING_AUDITOR_ROLE: (
            pgd.Grant.schema(SCHEMA, include_sequences=False),
            pgd.Grant.sequences(
                SCHEMA, privileges=(pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT)
            ),
            pgd.Grant.table(WingStaff, privileges=(pgd.enums.Privilege.SELECT,)),
            pgd.Grant.table(WingJournal, privileges=(pgd.enums.Privilege.SELECT,)),
        ),
    },
)


async def scoped_pool_isolation(pool: pgd.Pool, lis_id: int, opo_id: int) -> None:
    # Bind a zero-cost, PgBouncer-safe role + tenant view for request handlers.
    maya_db: pgd.ScopedPool = pool.as_role(
        WING_APP_ROLE,
        local_settings={CURRENT_WING: lis_id, CURRENT_STAFF: "maya"},
    )
    maya_ro: pgd.ScopedReadPool = maya_db.read_only()

    async with maya_db.trace() as tr_w:
        created = await maya_db.one(
            pgd.insert(WingJournal)
            .values(
                WingJournal(
                    dorm_wing_id=lis_id,
                    is_public=False,
                    entry="Lisbon night shift handoff",
                )
            )
            .returning(WingJournal)
        )
    assert tr_w.rtts == 1
    print(f"scoped write in {tr_w.rtts} RTT: {created.entry}")
    # => scoped write in 1 RTT: Lisbon night shift handoff

    # Correlated EXISTS policy exposes Lisbon private rows + public announcements only.
    async with maya_ro.trace() as tr_r:
        visible = await maya_ro.all(pgd.select(WingJournal).order_by(WingJournal.entry.asc()))
    assert tr_r.rtts == 1
    print(f"Maya sees ({tr_r.rtts} RTT): {[r.entry for r in visible]}")
    # => Maya sees (1 RTT): ['Lisbon night shift handoff', 'Porto public menu']

    # Child table WingJournalNote inherits WingJournal's SELECT policy via pgd.policy_of().
    visible_notes = await maya_ro.all(
        pgd.select(WingJournalNote).order_by(WingJournalNote.note.asc())
    )
    assert [n.note for n in visible_notes] == ["Public menu note"]

    # Cross-wing INSERT fails WITH CHECK (SQLSTATE 42501).
    try:
        await maya_db.execute(
            pgd.insert(WingJournal).values(
                WingJournal(dorm_wing_id=opo_id, is_public=False, entry="Cross-wing write")
            )
        )
    except pgd.errors.PostgresError as err:
        print(f"cross-wing insert blocked: sqlstate={err.sqlstate}")
        # => cross-wing insert blocked: sqlstate=42501

    # Verify both `allowed` and `filtered_out` branches of `wing_read` USING policy via admin_pool.
    rls_report = await assert_rls_coverage(
        pool,
        WingJournal,
        role=WING_APP_ROLE,
        local_settings={CURRENT_STAFF: "maya"},
    )
    assert rls_report.coverage_pct == 100.0


async def typed_role_read_pipeline(pool: pgd.Pool) -> None:
    # Combine typed role= with ReadTransaction.pipeline(commit=True) for 1-RTT audited reads.
    async with (
        pool.trace() as tr,
        pool.read_transaction(
            pgd.TxOptions(local_settings={CURRENT_STAFF: "maya"}),
            role=WING_AUDITOR_ROLE,
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_entries = pipe.add(
            pgd.select(WingJournal).columns(WingJournal.entry).order_by(WingJournal.entry.asc())
        )
        h_summary = pipe.add(
            pgd.select(WingJournal).columns(
                pgd.fn.count(),
                pgd.fn.current_user(),
                pgd.fn.current_role(),
                pgd.fn.session_user(),
                pgd.fn.current_catalog(),
            )
        )

    assert tr.rtts == 1
    entries = h_entries.scalars()
    row_count, cur_user, cur_role, sess_user, catalog = h_summary.one()
    assert cur_user == cur_role == WING_AUDITOR_ROLE.name
    assert sess_user != cur_user and bool(catalog)
    print(f"auditor ({tr.rtts} RTT): count={row_count} entries={entries}")
    # => auditor (1 RTT): count=2 entries=['Lisbon night shift handoff', 'Porto public menu']


async def declarative_rbac_migrations(pool: pgd.Pool) -> None:
    # MigrationApp diffs declarative roles, grants, FORCE RLS, and policies with zero drift.
    app = pgdm.MigrationApp(RBAC_REGISTRY)
    plan = await app.plan(pool, title="verify_rbac_sync")
    assert plan.is_empty

    snap = pgdm.snapshot_from_tables(RBAC_REGISTRY, schema=SCHEMA)
    assert all(isinstance(r, pgdm.RoleSnapshot) for r in snap.roles)
    assert all(isinstance(g, pgdm.GrantSnapshot) for g in snap.grants)

    # Every RBAC migration op compiles statically to canonical PostgreSQL DDL.
    compiled = pgdm.compile_plan(
        (
            pgdm.CreateRole(name=WING_APP_ROLE),
            pgdm.GrantRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
            pgdm.GrantSchema(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.USAGE,),
            ),
            pgdm.GrantTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            pgdm.GrantSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT),
            ),
            pgdm.AlterDefaultPrivileges(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                object_kind=pgd.enums.DefaultPrivilegeObject.TABLES,
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            pgdm.RevokeTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            pgdm.RevokeSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT),
            ),
            pgdm.RevokeSchema(
                schema=SCHEMA, role=WING_AUDITOR_ROLE, privileges=(pgd.enums.Privilege.USAGE,)
            ),
            pgdm.RevokeRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
            pgdm.UnmanageRole(name=WING_AUDITOR_ROLE),
        ),
        schema=SCHEMA,
    )
    print(
        f"rbac sync empty={plan.is_empty} roles={len(snap.roles)} "
        f"grants={len(snap.grants)} compiled_ops={len(compiled.steps)}"
    )
    # => rbac sync empty=True roles=2 grants=14 compiled_ops=10


async def setup(pool: pgd.Pool) -> tuple[int, int]:
    await pgdm.ensure_pgdorm_schema(pool)
    await pool.create_all(RBAC_REGISTRY)
    lis, opo = await pool.all(
        pgd.insert_many(
            DormWing,
            [DormWing(code="LIS"), DormWing(code="OPO")],
        ).returning(DormWing)
    )
    await pool.execute(
        pgd.insert_many(
            WingStaff,
            [
                WingStaff(dorm_wing_id=lis.dorm_wing_id, staff_handle="maya"),
                WingStaff(dorm_wing_id=opo.dorm_wing_id, staff_handle="bram"),
            ],
        )
    )
    journals = await pool.all(
        pgd.insert_many(
            WingJournal,
            [
                WingJournal(
                    dorm_wing_id=opo.dorm_wing_id,
                    is_public=False,
                    entry="Porto private safe code",
                ),
                WingJournal(
                    dorm_wing_id=opo.dorm_wing_id,
                    is_public=True,
                    entry="Porto public menu",
                ),
            ],
        ).returning(WingJournal)
    )
    await pool.execute(
        pgd.insert_many(
            WingJournalNote,
            [
                WingJournalNote(
                    wing_journal_id=journals[0].wing_journal_id,
                    note="Hidden private note",
                ),
                WingJournalNote(
                    wing_journal_id=journals[1].wing_journal_id,
                    note="Public menu note",
                ),
            ],
        )
    )
    return lis.dorm_wing_id, opo.dorm_wing_id


async def run(pool: pgd.Pool, ctx: tuple[int, int]) -> None:
    lis_id, opo_id = ctx
    await scoped_pool_isolation(pool, lis_id, opo_id)
    await typed_role_read_pipeline(pool)
    await declarative_rbac_migrations(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
