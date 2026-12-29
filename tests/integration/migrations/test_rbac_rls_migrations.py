"""Live PostgreSQL 19 integration tests for declarative RBAC & RLS migrations."""

import importlib
from pathlib import Path
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.runtime import Connection
from pgdorm.testing import TestDB
from tests.integration.migrations.schema import V2, Account, AuditLog
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    Document,
    DocumentTemporalAccess,
    DocumentUnforced,
    Member,
    MembershipWindow,
    Workspace,
)

pytestmark = pytest.mark.integration


async def test_declarative_rbac_and_correlated_rls_full_lifecycle_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("workspace", cascade=True)
    suffix = uuid4().hex[:8]
    auditor_role = pgd.Role(
        f"rbac_auditor_{suffix}",
        grants=(pgd.Grant.schema("workspace", include_sequences=False),),
    )

    reg = pgd.Registry(Workspace, Member, Document, roles=(APP_ROLE, auditor_role))
    plan = await pgdm.plan_migration(pg_db, reg, title="init_rbac_workspace")
    assert not plan.is_empty
    assert not plan.has_breaking
    assert not plan.has_destructive

    op_kinds = [op.op_kind for op in plan.ops]
    assert "create_role" in op_kinds
    assert "create_schema" in op_kinds
    assert "create_table" in op_kinds
    assert "grant_schema" in op_kinds
    assert "grant_table" in op_kinds
    assert "grant_schema_sequences" in op_kinds
    assert "alter_default_privileges" in op_kinds
    assert "enable_rls" in op_kinds
    assert "create_policy" in op_kinds

    # Topological ordering: roles -> schema -> tables -> grants/defaults -> RLS -> policies
    idx_schema = op_kinds.index("create_schema")
    last_table = max(i for i, k in enumerate(op_kinds) if k == "create_table")
    first_grant = min(
        i
        for i, k in enumerate(op_kinds)
        if k
        in {"grant_schema", "grant_table", "grant_schema_sequences", "alter_default_privileges"}
    )
    last_grant = max(
        i
        for i, k in enumerate(op_kinds)
        if k
        in {"grant_schema", "grant_table", "grant_schema_sequences", "alter_default_privileges"}
    )
    first_rls = min(i for i, k in enumerate(op_kinds) if k == "enable_rls")
    first_policy = min(i for i, k in enumerate(op_kinds) if k == "create_policy")
    assert idx_schema < last_table < first_grant <= last_grant < first_rls < first_policy

    # Apply via versioned upgrade_schema WITH before/after snapshot hash verification!
    m_init = pgdm.Migration(
        version="20260710_aaaaaa",
        title="init_rbac_workspace",
        ops=plan.ops,
        before_snapshot_hash=plan.before_snapshot_hash,
        after_snapshot_hash=plan.after_snapshot_hash,
    )
    applied = await pgdm.upgrade_schema(pg_db, (m_init,), tables=reg)
    assert [r.version for r in applied] == ["20260710_aaaaaa"]

    # Immediate re-plan MUST be 100% empty (including correlated EXISTS & current_setting policies!)
    replan = await pgdm.plan_migration(pg_db, reg, title="noop_replan")
    assert replan.ops == (), f"Expected idempotent empty plan, got: {replan.ops}"
    assert replan.is_empty
    assert replan.before_snapshot_hash == replan.after_snapshot_hash

    # Live check_drift reports clean in_sync
    drift_clean = await pgdm.check_drift(pg_db, tables=reg)
    assert drift_clean.in_sync, f"Unexpected drift: {drift_clean.items}"

    # Verify correlated EXISTS policy actually enforces row filtering under app_user!
    async with pg_db.transaction() as tx:
        ws1 = await tx.one(
            pgd.insert(Workspace).values(Workspace(slug="alpha")).returning(Workspace)
        )
        ws2 = await tx.one(
            pgd.insert(Workspace).values(Workspace(slug="beta")).returning(Workspace)
        )
        await tx.execute(
            pgd.insert(Member).values(
                Member(
                    workspace_id=ws1.workspace_id,
                    user_handle="alice",
                    badge_code="B1",
                    role_tag="owner",
                    email_lower="alice@example.com",
                )
            )
        )
        await tx.execute(
            pgd.insert(Document).values(
                Document(workspace_id=ws1.workspace_id, is_public=False, title="Alice Secret")
            )
        )
        await tx.execute(
            pgd.insert(Document).values(
                Document(workspace_id=ws2.workspace_id, is_public=False, title="Beta Secret")
            )
        )
        await tx.execute(
            pgd.insert(Document).values(
                Document(workspace_id=ws2.workspace_id, is_public=True, title="Beta Public")
            )
        )

    async with pg_db.transaction(role=APP_ROLE) as tx:
        visible = await tx.all(pgd.select(Document).order_by(Document.title.asc()))
        assert [d.title for d in visible] == ["Alice Secret", "Beta Public"]

    # Out-of-band grant revocation is detected by check_drift and repaired by sync_schema
    await pgdm.apply_ddl(
        pg_db,
        pgdm.RevokeTable(table=Document, role=APP_ROLE, privileges=(Privilege.DELETE,)),
        schema="workspace",
    )
    drift_after_revoke = await pgdm.check_drift(pg_db, tables=reg)
    assert not drift_after_revoke.in_sync
    assert any(it.kind in {"grant_table", "revoke_table"} for it in drift_after_revoke.items)

    repaired = await pgdm.sync_schema(
        pg_db, reg, title="restore_grant", policy=pgdm.MigrationPolicy(allow_drift=True)
    )
    assert repaired is not None
    assert (await pgdm.check_drift(pg_db, tables=reg)).in_sync

    # Declarative grant revocation diff narrows privileges and emits BREAKING Revoke* ops
    readonly_app = pgd.Role("app_user").grant(
        pgd.Grant.tables("workspace", privileges=(Privilege.SELECT,))
    )
    narrow_reg = pgd.Registry(Workspace, Member, Document, roles=(readonly_app, auditor_role))
    revoke_plan = await pgdm.plan_migration(pg_db, narrow_reg, title="narrow_app_user")
    assert revoke_plan.has_breaking
    assert any(isinstance(op, pgdm.RevokeTable) for op in revoke_plan.ops)
    assert any(isinstance(op, pgdm.AlterDefaultPrivileges) and op.revoke for op in revoke_plan.ops)
    await pgdm.sync_schema(
        pg_db, narrow_reg, title="narrow_app_user", policy=pgdm.MigrationPolicy(allow_breaking=True)
    )
    assert (await pgdm.plan_migration(pg_db, narrow_reg)).is_empty

    # Removing auditor_role from Registry NEVER emits DropRole (cluster-global safety)
    no_auditor_reg = pgd.Registry(Workspace, Member, Document, roles=(readonly_app,))
    rem_plan = await pgdm.plan_migration(pg_db, no_auditor_reg, title="drop_auditor_from_reg")
    assert all(op.op_kind != "drop_role" for op in rem_plan.ops)


async def test_create_role_tolerates_duplicate_object_concurrently_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("workspace", cascade=True)
    role_name = f"rbac_concurrent_{uuid4().hex[:8]}"
    dup_role = pgd.Role(role_name)

    # First creation succeeds
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=dup_role))
    # Second creation on Pool swallows PG 42710 cleanly
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=dup_role))
    # Inside an open Transaction, 42710 rolls back only the savepoint and keeps the tx healthy
    async with pg_db.transaction() as tx:
        await pgdm.apply_ddl(tx, pgdm.CreateRole(name=dup_role))
        await pgdm.apply_ddl(tx, pgdm.CreateSchema(schema="workspace", if_not_exists=True))

    # Inside upgrade_schema transactional batch alongside other DDL, 42710 is also tolerated
    m_dup = pgdm.Migration(
        version="20260711_aaaaaa",
        title="concurrent_create_role_batch",
        ops=(
            pgdm.CreateRole(name=dup_role),
            pgdm.GrantSchema(schema="workspace", role=dup_role, privileges=(Privilege.USAGE,)),
            pgdm.AlterDefaultPrivileges(
                schema="workspace",
                role=dup_role,
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.SELECT,),
            ),
        ),
    )
    recs = await pgdm.upgrade_schema(pg_db, (m_dup,), schema="workspace", schemas=("workspace",))
    assert [r.version for r in recs] == ["20260711_aaaaaa"]

    live = await pgdm.introspect_schema(pg_db, "workspace", roles=(role_name,))
    assert [r.name for r in live.roles] == [role_name]
    grant_map = {(g.role, g.target_kind, g.schema): g.privileges for g in live.grants}
    assert grant_map[(role_name, pgdm.enums.GrantTargetKind.SCHEMA, "workspace")] == (
        Privilege.USAGE,
    )
    assert grant_map[(role_name, pgdm.enums.GrantTargetKind.DEFAULT_TABLES, "workspace")] == (
        Privilege.SELECT,
    )


async def test_migration_app_preserves_roles_end_to_end_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("workspace", cascade=True)
    isolated_role = pgd.Role(f"rbac_app_{uuid4().hex[:8]}").grant(pgd.Grant.tables("workspace"))
    reg = pgd.Registry(Workspace, Member, DocumentUnforced, roles=(isolated_role,))
    app = pgdm.MigrationApp(reg)

    plan = await app.plan(pg_db, title="app_init")
    assert not plan.is_empty
    rec = await app.sync(pg_db, title="app_init")
    assert rec is not None
    assert (await app.plan(pg_db, title="app_noop")).is_empty
    assert (await app.check_drift(pg_db)).in_sync


async def test_rbac_introspection_filtering_policy_canon_and_role_errors_live(
    pg_db: TestDB,
) -> None:
    await pg_db.drop_schema("workspace", cascade=True)
    await pg_db.drop_schema("workspace_other", cascade=True)
    other_role_name = f"rbac_other_{uuid4().hex[:8]}"
    unpriv_role_name = f"rbac_unpriv_{uuid4().hex[:8]}"
    other_role = pgd.Role(other_role_name)
    unpriv_role = pgd.Role(unpriv_role_name)

    # 1. Policy-only table (no column defaults/checks/partial indexes) hits empty expr-canon path
    #    and adding a second policy table hits multi-table pg_policy.relname filtering.
    policy_only_reg = pgd.Registry(
        Workspace, MembershipWindow, DocumentTemporalAccess, roles=(APP_ROLE,)
    )
    await pgdm.sync_schema(pg_db, policy_only_reg, title="policy_only_init")
    assert (await pgdm.plan_migration(pg_db, policy_only_reg, title="policy_only_noop")).is_empty

    two_policy_reg = pgd.Registry(
        Workspace, MembershipWindow, DocumentTemporalAccess, DocumentUnforced, roles=(APP_ROLE,)
    )
    await pgdm.sync_schema(pg_db, two_policy_reg, title="add_second_policy_table")
    assert (await pgdm.plan_migration(pg_db, two_policy_reg, title="two_policy_noop")).is_empty

    # 2. Default privileges across another schema + untracked role + unprivileged tracked role
    #    exercise pg_default_acl schema filtering, ACL role filtering, and empty schema priv rows.
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema="workspace_other", if_not_exists=True))
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=other_role))
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=unpriv_role))
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AlterDefaultPrivileges(
            schema="workspace",
            role=other_role,
            object_kind=DefaultPrivilegeObject.TABLES,
            privileges=(Privilege.SELECT,),
        ),
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AlterDefaultPrivileges(
            schema="workspace_other",
            role=other_role,
            object_kind=DefaultPrivilegeObject.TABLES,
            privileges=(Privilege.SELECT,),
        ),
    )
    live = await pgdm.introspect_schema(pg_db, "workspace", roles=(APP_ROLE.name, unpriv_role_name))
    assert unpriv_role_name in {r.name for r in live.roles}
    assert all(g.role != other_role_name for g in live.grants)
    assert all(g.role != unpriv_role_name for g in live.grants)

    # 2b. Policy canonicalization succeeds when a new RLS policy references a newly added column
    #     on an existing table (rolled-back stub adds the missing column temporarily).
    #     Add + drop a scratch column so `_probe_existing_catalog` also filters `attisdropped=true`.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddColumn(
            table="workspace",
            column=pgdm.ColumnSnapshot(name="dropped_scratch", pg_type="text", nullable=True),
        ),
        pgdm.DropColumn(table="workspace", column="dropped_scratch"),
        schema="workspace",
    )
    base_snap = await pgdm.introspect_schema(pg_db, "workspace")
    ws_tbl = base_snap.tables["workspace"]
    doc_tbl = base_snap.tables["document_temporal_access"]
    new_col_ws = pgdm.ColumnSnapshot(name="tenant_flag", pg_type="boolean", nullable=True)
    ws_with_col = pgdm.TableSnapshot(
        name=ws_tbl.name,
        schema=ws_tbl.schema,
        columns=(*ws_tbl.columns, new_col_ws),
        primary_key_columns=ws_tbl.primary_key_columns,
        primary_key_name=ws_tbl.primary_key_name,
    )
    doc_with_pol = pgdm.TableSnapshot(
        name=doc_tbl.name,
        schema=doc_tbl.schema,
        columns=doc_tbl.columns,
        primary_key_columns=doc_tbl.primary_key_columns,
        primary_key_name=doc_tbl.primary_key_name,
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(
                name="pol_new_col_ref",
                using_sql=(
                    "EXISTS (SELECT 1 FROM workspace.workspace w "
                    "WHERE w.workspace_id = document_temporal_access.workspace_id "
                    "AND w.tenant_flag IS TRUE)"
                ),
            ),
        ),
    )
    desired_new_col = pgdm.SchemaSnapshot(
        schema="workspace",
        tables={"workspace": ws_with_col, "document_temporal_access": doc_with_pol},
    )
    canon_new = await pgdm.canonicalize_snapshot_with_pg(pg_db, desired_new_col)
    pol_using = canon_new.tables["document_temporal_access"].policies[0].using_sql
    assert pol_using is not None
    assert "tenant_flag" in pol_using

    # 3. Non-duplicate PostgresError (42501 InsufficientPrivilegeError) during CreateRole re-raises
    #    both in direct apply_ddl and inside transactional upgrade_schema batches.
    denied_role = pgd.Role(f"rbac_denied_{uuid4().hex[:8]}")
    async with pg_db.transaction(role=pgd.Role("pgdorm_rls_user")) as tx:
        with pytest.raises(pgd.errors.InsufficientPrivilegeError):
            await pgdm.apply_ddl(tx, pgdm.CreateRole(name=denied_role))

    await pgdm.ensure_pgdorm_schema(pg_db)
    await pgdm.apply_ddl(
        pg_db,
        pgdm.GrantSchema(schema="_pgdm", role="pgdorm_rls_user", privileges=(Privilege.USAGE,)),
    )

    async def _as_rls_user(conn: Connection) -> None:
        await conn.set_config("role", "pgdorm_rls_user")

    assert pg_db.dsn is not None
    nonpriv_pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=2, config=pgd.PoolConfig(after_connect=_as_rls_user)
    )
    try:
        m_denied = pgdm.Migration(
            version="20261231_aaaaaa",
            title="denied_create_role_in_tx",
            ops=(pgdm.CreateRole(name=denied_role),),
        )
        with pytest.raises(pgd.errors.InsufficientPrivilegeError):
            await pgdm.upgrade_schema(
                nonpriv_pool, (m_denied,), schema="workspace_other", schemas=("workspace_other",)
            )
    finally:
        await nonpriv_pool.close()


async def test_introspect_missing_roles_and_consecutive_create_role_ops_live(
    pg_db: TestDB,
) -> None:
    suffix = uuid4().hex[:8]
    role_a = pgd.Role(f"pgdorm_cov_a_{suffix}")
    role_b = pgd.Role(f"pgdorm_cov_b_{suffix}")

    missing = await pgdm.introspect_schema(pg_db, "public", roles=(role_a.name,))
    assert missing.roles == ()

    m_roles = pgdm.Migration(
        version="20260712_aaaaaa",
        title="consecutive_create_role_ops",
        ops=(pgdm.CreateRole(name=role_a), pgdm.CreateRole(name=role_b)),
    )
    recs = await pgdm.upgrade_schema(
        pg_db, (m_roles,), schema=f"cov_roles_{suffix}", schemas=(f"cov_roles_{suffix}",)
    )
    assert [r.version for r in recs] == ["20260712_aaaaaa"]

    created = await pgdm.introspect_schema(pg_db, "public", roles=(role_a.name, role_b.name))
    assert {r.name for r in created.roles} == {role_a.name, role_b.name}


async def test_removed_role_versioned_migrations_and_unrelated_column_change_live(
    pg_db: TestDB,
    tmp_path: Path,
) -> None:
    """Removing a role in versioned migrations revokes privs, fixes drift, and unblocks chains."""
    assert pg_db.schema is not None
    schema = pg_db.schema
    suffix = uuid4().hex[:8]
    rw_name = f"rm_rw_{suffix}"
    ro_name = f"rm_ro_{suffix}"
    dba_name = f"rm_dba_{suffix}"

    def _tbl_role(name: str, tbl: type[pgd.Table]) -> pgd.Role:
        return pgd.Role(
            name,
            grants=(
                pgd.Grant.schema(schema, include_sequences=False),
                pgd.Grant.table(tbl, privileges=(Privilege.SELECT,)),
            ),
        )

    # Create an unrelated DBA role outside pgdorm management; it must never be touched.
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=dba_name))

    reg_before = pgd.Registry(
        Account, roles=(_tbl_role(rw_name, Account), _tbl_role(ro_name, Account))
    )
    app_before = pgdm.MigrationApp(reg_before, schema=schema, schemas=(schema,))
    plan1 = await app_before.plan(pg_db, title="init_roles")
    m1_dir = tmp_path / "migs"
    m1_dir.mkdir()
    (m1_dir / f"{plan1.slug}.py").write_text(pgdm.render_python_migration(plan1), encoding="utf-8")
    migs1 = pgdm.discover_migrations(m1_dir)
    applied1 = await app_before.upgrade(pg_db, migrations=migs1)
    assert len(applied1) == 1
    assert applied1[0].managed_roles == sorted([rw_name, ro_name])

    # Grant manual SELECT to unmanaged DBA role AFTER initial upgrade.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.GrantTable(
            table="account", schema=schema, role=dba_name, privileges=(Privilege.SELECT,)
        ),
    )

    # Remove rw_name AND make an unrelated column change (Account -> V2.Account).
    reg_after = pgd.Registry(V2.Account, roles=(_tbl_role(ro_name, V2.Account),))
    app_after = pgdm.MigrationApp(
        reg_after, schema=schema, schemas=(schema,), migrations_dir=m1_dir
    )

    # Drift in a fresh process (cleared in-memory snapshot cache) AND same process reports
    # leftover privileges on rw_name without saying "Missing role".
    same_proc_drift = await app_after.check_drift(pg_db)
    assert not same_proc_drift.in_sync
    assert any(rw_name in it.detail and "SELECT" in it.detail for it in same_proc_drift.items)
    assert not any("Missing role" in it.detail for it in same_proc_drift.items)

    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    new_proc_drift = await app_after.check_drift(pg_db)
    assert not new_proc_drift.in_sync
    assert any(rw_name in it.detail and "SELECT" in it.detail for it in new_proc_drift.items)
    assert any(rw_name in it.detail and "USAGE" in it.detail for it in new_proc_drift.items)
    assert not any("Missing role" in it.detail for it in new_proc_drift.items)
    assert not any(dba_name in it.detail for it in new_proc_drift.items)

    # Plan/render M2: contains AddColumn, RevokeTable, RevokeSchema, UnmanageRole; no DROP ROLE.
    plan2 = await app_after.plan(pg_db, title="remove_rw_and_add_col")
    op_kinds2 = [op.op_kind for op in plan2.ops]
    assert "add_column" in op_kinds2
    assert "revoke_table" in op_kinds2
    assert "revoke_schema" in op_kinds2
    assert op_kinds2[-1] == "unmanage_role"
    assert all("DROP ROLE" not in (s.sql or "").upper() for s in plan2.steps)
    assert plan2.has_breaking

    (m1_dir / f"{plan2.slug}.py").write_text(pgdm.render_python_migration(plan2), encoding="utf-8")
    migs2 = pgdm.discover_migrations(m1_dir)
    pgdm.verify_migration_chain(migs2)

    # Default policy blocks revoking privileges as breaking.
    with pytest.raises(pgdm.UnsafeMigrationError):
        await app_after.upgrade(pg_db, migrations=migs2)

    applied2 = await app_after.upgrade(
        pg_db, migrations=migs2, policy=pgdm.MigrationPolicy(allow_breaking=True)
    )
    assert len(applied2) == 1
    assert applied2[0].managed_roles == [ro_name]

    # Drift in a fresh process is now 100% in sync; rw_name still exists with 0 grants;
    # unmanaged DBA role kept its manual grant untouched.
    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    assert (await app_after.check_drift(pg_db)).in_sync
    live_roles = await pgdm.introspect_schema(pg_db, schema, roles=(rw_name, ro_name, dba_name))
    assert {r.name for r in live_roles.roles} == {rw_name, ro_name, dba_name}
    assert all(g.role != rw_name for g in live_roles.grants)
    assert any(g.role == dba_name and g.table == "account" for g in live_roles.grants)

    # Follow-up unrelated migration (M3: add AuditLog) renders & upgrades cleanly.
    reg_v3 = pgd.Registry(V2.Account, AuditLog, roles=(_tbl_role(ro_name, V2.Account),))
    app_v3 = pgdm.MigrationApp(reg_v3, schema=schema, schemas=(schema,), migrations_dir=m1_dir)
    plan3 = await app_v3.plan(pg_db, title="add_audit_log")
    assert [op.op_kind for op in plan3.ops] == ["create_table"]
    (m1_dir / f"{plan3.slug}.py").write_text(pgdm.render_python_migration(plan3), encoding="utf-8")
    migs3 = pgdm.discover_migrations(m1_dir)
    pgdm.verify_migration_chain(migs3)
    applied3 = await app_v3.upgrade(pg_db, migrations=migs3)
    assert len(applied3) == 1
    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    assert (await app_v3.check_drift(pg_db)).in_sync

    # Re-adding the previously unmanaged role (M4) works cleanly (idempotent CreateRole).
    reg_v4 = pgd.Registry(
        V2.Account,
        AuditLog,
        roles=(_tbl_role(ro_name, V2.Account), _tbl_role(rw_name, V2.Account)),
    )
    app_v4 = pgdm.MigrationApp(reg_v4, schema=schema, schemas=(schema,), migrations_dir=m1_dir)
    plan4 = await app_v4.plan(pg_db, title="readd_rw_role")
    (m1_dir / f"{plan4.slug}.py").write_text(pgdm.render_python_migration(plan4), encoding="utf-8")
    migs4 = pgdm.discover_migrations(m1_dir)
    pgdm.verify_migration_chain(migs4)
    applied4 = await app_v4.upgrade(pg_db, migrations=migs4)
    assert len(applied4) == 1
    assert applied4[0].managed_roles == sorted([ro_name, rw_name])
    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    assert (await app_v4.check_drift(pg_db)).in_sync


async def test_removed_role_sync_schema_and_removing_last_role_live(pg_db: TestDB) -> None:
    """`sync_schema()` tracks managed roles in `_pgdm` and handles removing one or all roles."""
    assert pg_db.schema is not None
    schema = pg_db.schema
    suffix = uuid4().hex[:8]
    rw_name = f"sync_rw_{suffix}"
    ro_name = f"sync_ro_{suffix}"

    rw = pgd.Role(
        rw_name,
        grants=(
            pgd.Grant.schema(schema, include_sequences=False),
            pgd.Grant.table(Account, privileges=(Privilege.SELECT,)),
        ),
    )
    ro = pgd.Role(
        ro_name,
        grants=(
            pgd.Grant.schema(schema, include_sequences=False),
            pgd.Grant.table(Account, privileges=(Privilege.SELECT,)),
        ),
    )

    rec1 = await pgdm.sync_schema(
        pg_db, pgd.Registry(Account, roles=(rw, ro)), schema=schema, title="sync_both"
    )
    assert rec1 is not None
    assert rec1.managed_roles == sorted([rw_name, ro_name])

    # Remove rw_name AND add column via V2.Account: drift flags rw_name privileges (not missing).
    ro_v2 = pgd.Role(
        ro_name,
        grants=(
            pgd.Grant.schema(schema, include_sequences=False),
            pgd.Grant.table(V2.Account, privileges=(Privilege.SELECT,)),
        ),
    )
    reg_one = pgd.Registry(V2.Account, roles=(ro_v2,))
    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    drift_before = await pgdm.check_drift(pg_db, tables=reg_one, schema=schema)
    assert not drift_before.in_sync
    assert any(rw_name in it.detail and "SELECT" in it.detail for it in drift_before.items)
    assert not any("Missing role" in it.detail for it in drift_before.items)

    with pytest.raises(pgdm.UnsafeMigrationError):
        await pgdm.sync_schema(pg_db, reg_one, schema=schema, title="blocked_remove_rw")

    rec2 = await pgdm.sync_schema(
        pg_db,
        reg_one,
        schema=schema,
        title="remove_rw_sync",
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    assert rec2 is not None
    assert rec2.managed_roles == [ro_name]
    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    assert (await pgdm.check_drift(pg_db, tables=reg_one, schema=schema)).in_sync
    assert await pgdm.sync_schema(pg_db, reg_one, schema=schema, title="noop") is None

    # Remove the LAST role -> managed_roles becomes [] (empty non-NULL) and drift stays clean.
    reg_none = pgd.Registry(V2.Account)
    rec3 = await pgdm.sync_schema(
        pg_db,
        reg_none,
        schema=schema,
        title="remove_last_role",
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    assert rec3 is not None
    assert rec3.managed_roles == []
    importlib.import_module("pgdorm.migrate._exec._ledger_queries")._RECORDED_SNAPSHOTS.clear()
    assert (await pgdm.check_drift(pg_db, tables=reg_none, schema=schema)).in_sync
    assert (await pgdm.plan_migration(pg_db, reg_none, schema=schema)).is_empty
    live_after = await pgdm.introspect_schema(pg_db, schema, roles=(rw_name, ro_name))
    assert {r.name for r in live_after.roles} == {rw_name, ro_name}
    assert live_after.grants == ()
