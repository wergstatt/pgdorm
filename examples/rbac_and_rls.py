# Declarative RBAC roles, grants, subquery RLS policies, ScopedPool, and RBAC migrations.

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import assert_rls_coverage
from schema import DATABASE_URL

SCHEMA = "rbac_wing"

CURRENT_WING = pg.setting("app.wing_id", int)
CURRENT_STAFF = pg.setting("app.staff_handle", str)

WING_APP_ROLE = pg.Role("dorm_wing_app").grant(pg.Grant.tables(SCHEMA))
_AUDITOR_BASE = pg.Role("dorm_wing_auditor").grant(
    pg.Grant.schema(SCHEMA, include_sequences=False),
    pg.Grant.sequences(SCHEMA, privileges=(pg.enums.Privilege.USAGE, pg.enums.Privilege.SELECT)),
)


class DormWing(pg.Table, schema=SCHEMA):
    dorm_wing_id: pg.Col[int] = pg.pk()
    code: pg.Col[str] = pg.col(unique=True)


class WingStaff(pg.Table, schema=SCHEMA):
    wing_staff_id: pg.Col[int] = pg.pk()
    dorm_wing_id: pg.Col[int] = pg.fk(DormWing, on_delete=pg.enums.OnDelete.CASCADE)
    staff_handle: pg.Col[str] = pg.col(unique=True)


class WingJournal(pg.Table, schema=SCHEMA):
    wing_journal_id: pg.Col[int] = pg.pk()
    dorm_wing_id: pg.Col[int] = pg.fk(DormWing, on_delete=pg.enums.OnDelete.CASCADE)
    is_public: pg.Col[bool] = pg.col(default=False)
    entry: pg.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "wing_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(WING_APP_ROLE, _AUDITOR_BASE),
                using=cls.is_public
                | pg.exists(
                    pg.select(WingStaff)
                    .columns(WingStaff.wing_staff_id)
                    .where(
                        (WingStaff.dorm_wing_id == cls.dorm_wing_id)
                        & (WingStaff.staff_handle == CURRENT_STAFF.current())
                    )
                ),
            ),
            pg.Policy(
                "wing_write",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=(WING_APP_ROLE,),
                with_check=cls.dorm_wing_id == CURRENT_WING.current(),
            ),
        )


class WingJournalNote(pg.Table, schema=SCHEMA):
    wing_journal_note_id: pg.Col[int] = pg.pk()
    wing_journal_id: pg.Col[int] = pg.fk(WingJournal, on_delete=pg.enums.OnDelete.CASCADE)
    note: pg.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "note_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(WING_APP_ROLE,),
                using=pg.policy_of(WingJournal, cmd=pg.enums.PolicyCmd.SELECT),
            ),
        )


WING_AUDITOR_ROLE = _AUDITOR_BASE.grant(
    pg.Grant.table(WingStaff, privileges=(pg.enums.Privilege.SELECT,)),
    pg.Grant.table(WingJournal, privileges=(pg.enums.Privilege.SELECT,)),
)

RBAC_REGISTRY = pg.Registry(
    DormWing,
    WingStaff,
    WingJournal,
    WingJournalNote,
    roles=(WING_APP_ROLE, WING_AUDITOR_ROLE),
)


async def scoped_pool_isolation(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # Bind a zero-cost, PgBouncer-safe role + tenant view for request handlers.
    maya_db: pg.ScopedPool = pool.as_role(
        WING_APP_ROLE,
        local_settings={CURRENT_WING: lis_id, CURRENT_STAFF: "maya"},
    )
    maya_ro: pg.ScopedReadPool = maya_db.read_only()

    async with maya_db.trace() as tr_w:
        created = await maya_db.one(
            pg.insert(WingJournal)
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
        visible = await maya_ro.all(pg.select(WingJournal).order_by(WingJournal.entry.asc()))
    assert tr_r.rtts == 1
    print(f"Maya sees ({tr_r.rtts} RTT): {[r.entry for r in visible]}")
    # => Maya sees (1 RTT): ['Lisbon night shift handoff', 'Porto public menu']

    # Child table WingJournalNote inherits WingJournal's SELECT policy via pg.policy_of().
    visible_notes = await maya_ro.all(
        pg.select(WingJournalNote).order_by(WingJournalNote.note.asc())
    )
    assert [n.note for n in visible_notes] == ["Public menu note"]

    # Cross-wing INSERT fails WITH CHECK (SQLSTATE 42501).
    try:
        await maya_db.execute(
            pg.insert(WingJournal).values(
                WingJournal(dorm_wing_id=opo_id, is_public=False, entry="Cross-wing write")
            )
        )
    except pg.PostgresError as err:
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


async def typed_role_read_pipeline(pool: pg.Pool) -> None:
    # Combine typed role= with ReadTransaction.pipeline(commit=True) for 1-RTT audited reads.
    async with (
        pool.trace() as tr,
        pool.read_transaction(
            pg.TxOptions(local_settings={CURRENT_STAFF: "maya"}),
            role=WING_AUDITOR_ROLE,
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_entries = pipe.add(
            pg.select(WingJournal).columns(WingJournal.entry).order_by(WingJournal.entry.asc())
        )
        h_summary = pipe.add(
            pg.select(WingJournal).columns(
                pg.count(),
                pg.current_user(),
                pg.current_role(),
                pg.session_user(),
                pg.current_catalog(),
            )
        )

    assert tr.rtts == 1
    entries = h_entries.scalars()
    row_count, cur_user, cur_role, sess_user, catalog = h_summary.one()
    assert cur_user == cur_role == WING_AUDITOR_ROLE.name
    assert sess_user != cur_user and bool(catalog)
    print(f"auditor ({tr.rtts} RTT): count={row_count} entries={entries}")
    # => auditor (1 RTT): count=2 entries=['Lisbon night shift handoff', 'Porto public menu']


async def declarative_rbac_migrations(pool: pg.Pool) -> None:
    # MigrationApp diffs declarative roles, grants, FORCE RLS, and policies with zero drift.
    app = pgm.MigrationApp(RBAC_REGISTRY)
    plan = await app.plan(pool, title="verify_rbac_sync")
    assert plan.is_empty

    snap = pgm.snapshot_from_tables(RBAC_REGISTRY, schema=SCHEMA)
    assert all(isinstance(r, pgm.RoleSnapshot) for r in snap.roles)
    assert all(isinstance(g, pgm.GrantSnapshot) for g in snap.grants)

    # Every RBAC migration op compiles statically to canonical PostgreSQL DDL.
    compiled = pgm.compile_plan(
        (
            pgm.CreateRole(name=WING_APP_ROLE),
            pgm.GrantRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
            pgm.GrantSchema(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.USAGE,),
            ),
            pgm.GrantTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.SELECT,),
            ),
            pgm.GrantSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.USAGE, pg.enums.Privilege.SELECT),
            ),
            pgm.AlterDefaultPrivileges(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                object_kind=pg.enums.DefaultPrivilegeObject.TABLES,
                privileges=(pg.enums.Privilege.SELECT,),
            ),
            pgm.RevokeTable(
                table=WingJournal,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.SELECT,),
            ),
            pgm.RevokeSchemaSequences(
                schema=SCHEMA,
                role=WING_AUDITOR_ROLE,
                privileges=(pg.enums.Privilege.USAGE, pg.enums.Privilege.SELECT),
            ),
            pgm.RevokeSchema(
                schema=SCHEMA, role=WING_AUDITOR_ROLE, privileges=(pg.enums.Privilege.USAGE,)
            ),
            pgm.RevokeRole(role=WING_AUDITOR_ROLE, grantee=WING_APP_ROLE),
        ),
        schema=SCHEMA,
    )
    print(
        f"rbac sync empty={plan.is_empty} roles={len(snap.roles)} "
        f"grants={len(snap.grants)} compiled_ops={len(compiled.steps)}"
    )
    # => rbac sync empty=True roles=2 grants=12 compiled_ops=10


async def setup(pool: pg.Pool) -> tuple[int, int]:
    await pgm.ensure_pgdorm_schema(pool)
    await pool.create_all(RBAC_REGISTRY)
    lis, opo = await pool.all(
        pg.insert_many(
            DormWing,
            [DormWing(code="LIS"), DormWing(code="OPO")],
        ).returning(DormWing)
    )
    await pool.execute(
        pg.insert_many(
            WingStaff,
            [
                WingStaff(dorm_wing_id=lis.dorm_wing_id, staff_handle="maya"),
                WingStaff(dorm_wing_id=opo.dorm_wing_id, staff_handle="bram"),
            ],
        )
    )
    journals = await pool.all(
        pg.insert_many(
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
        pg.insert_many(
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


async def run(pool: pg.Pool, ctx: tuple[int, int]) -> None:
    lis_id, opo_id = ctx
    await scoped_pool_isolation(pool, lis_id, opo_id)
    await typed_role_read_pipeline(pool)
    await declarative_rbac_migrations(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
