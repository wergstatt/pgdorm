"""Live PG tests for newly declared role privilege reconciliation and login memberships."""

from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import Privilege
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def _has_table_priv(db: TestDB, role: str, rel: str, priv: str) -> bool:
    return bool(
        await db.scalar(
            pgd.select_expr(pgd.func("has_table_privilege", role, rel, priv, returns=bool))
        )
    )


async def _has_schema_priv(db: TestDB, role: str, schema: str, priv: str) -> bool:
    return bool(
        await db.scalar(
            pgd.select_expr(pgd.func("has_schema_privilege", role, schema, priv, returns=bool))
        )
    )


async def _has_seq_priv(db: TestDB, role: str, seq: str, priv: str) -> bool:
    return bool(
        await db.scalar(
            pgd.select_expr(pgd.func("has_sequence_privilege", role, seq, priv, returns=bool))
        )
    )


async def test_newly_declared_role_revokes_preexisting_extra_privileges_and_keeps_empty_plan(
    pg_db: TestDB,
) -> None:
    """Declaring a pre-existing role revokes extra table/schema/sequence grants on first sync."""
    await pg_db.drop_schema("core", cascade=True)
    role_name = f"reporting_{uuid4().hex[:8]}"

    # Step 0: verify plan on a completely empty database (no tables or ledger yet).
    declared_role = pgd.Role(role_name)
    declared_grants = (
        pgd.Grant.schema("core", privileges=(Privilege.USAGE,)),
        pgd.Grant.table(Region, privileges=(Privilege.SELECT,)),
        pgd.Grant.sequences("core", privileges=(Privilege.SELECT,)),
    )
    reg_with_role = pgd.Registry(Region, roles={declared_role: declared_grants})
    empty_plan = await pgdm.plan_migration(pg_db, reg_with_role, schema="core")
    assert [op.op_kind for op in empty_plan.ops] == [
        "create_role",
        "create_schema",
        "create_table",
        "grant_schema",
        "grant_schema_sequences",
        "grant_table",
    ]

    # Step 1: initial migration without the role (records managed_roles = []).
    base_reg = pgd.Registry(Region)
    rec0 = await pgdm.sync_schema(pg_db, base_reg, schema="core", title="init_base")
    assert rec0 is not None
    assert rec0.managed_roles == []

    # Step 2: verify plan on a clean state (role does not exist yet) stays unchanged.
    clean_plan = await pgdm.plan_migration(pg_db, reg_with_role, schema="core")
    assert [op.op_kind for op in clean_plan.ops] == [
        "create_role",
        "grant_schema",
        "grant_schema_sequences",
        "grant_table",
    ]
    assert clean_plan.before_snapshot_hash == rec0.after_snapshot_hash

    # Step 3: create the role out-of-band with extra privileges on schema, table, and sequences.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateRole(name=role_name),
        pgdm.GrantSchema(
            schema="core",
            role=role_name,
            privileges=(Privilege.USAGE, Privilege.CREATE),
        ),
        pgdm.GrantTable(
            table="core.region",
            role=role_name,
            privileges=(Privilege.SELECT, Privilege.DELETE),
        ),
        pgdm.GrantSchemaSequences(
            schema="core",
            role=role_name,
            privileges=(Privilege.SELECT, Privilege.UPDATE),
        ),
        schema="core",
    )

    # Step 4: plan includes CreateRole + declared grants AND revokes for all three extras.
    plan = await pgdm.plan_migration(pg_db, reg_with_role, schema="core")
    assert plan.before_snapshot_hash == rec0.after_snapshot_hash
    op_kinds = [op.op_kind for op in plan.ops]
    assert "create_role" in op_kinds
    assert "grant_schema" in op_kinds
    assert "grant_table" in op_kinds
    assert "grant_schema_sequences" in op_kinds
    assert "revoke_schema" in op_kinds
    assert "revoke_table" in op_kinds
    assert "revoke_schema_sequences" in op_kinds

    # Default policy rejects the breaking revokes immediately instead of silently succeeding.
    with pytest.raises(pgdm.UnsafeMigrationError, match=r"breaking:revoke_"):
        await pgdm.sync_schema(pg_db, reg_with_role, schema="core", title="adopt_role")

    # Drift is NOT clean while extra privileges exist.
    drift_before = await pgdm.check_drift(pg_db, tables=reg_with_role, schema="core")
    assert not drift_before.in_sync

    # With allow_breaking=True, first sync revokes all extra privileges and leaves 0 drift.
    rec1 = await pgdm.sync_schema(
        pg_db,
        reg_with_role,
        schema="core",
        title="adopt_role",
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    assert rec1 is not None
    assert await _has_schema_priv(pg_db, role_name, "core", "USAGE")
    assert not await _has_schema_priv(pg_db, role_name, "core", "CREATE")
    assert await _has_table_priv(pg_db, role_name, "core.region", "SELECT")
    assert not await _has_table_priv(pg_db, role_name, "core.region", "DELETE")
    seq_name = await pg_db.scalar(
        pgd.select_expr(pgd.func("pg_get_serial_sequence", "core.region", "region_id", returns=str))
    )
    assert seq_name is not None
    assert await _has_seq_priv(pg_db, role_name, seq_name, "SELECT")
    assert not await _has_seq_priv(pg_db, role_name, seq_name, "UPDATE")

    # Drift is clean and a second sync (with default policy) is a no-op.
    assert (await pgdm.check_drift(pg_db, tables=reg_with_role, schema="core")).in_sync
    assert await pgdm.sync_schema(pg_db, reg_with_role, schema="core") is None

    # Adding a second pre-existing role that already has ONLY its declared privileges emits no
    # extra revokes while preserving CreateRole + declared Grant ops.
    exact_role_name = f"reporting_exact_{uuid4().hex[:8]}"
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateRole(name=exact_role_name),
        pgdm.GrantSchema(schema="core", role=exact_role_name, privileges=(Privilege.USAGE,)),
        schema="core",
    )
    exact_role = pgd.Role(exact_role_name)
    exact_grants = (
        pgd.Grant.schema("core", privileges=(Privilege.USAGE,), include_sequences=False),
    )
    reg_two_roles = pgd.Registry(
        Region, roles={declared_role: declared_grants, exact_role: exact_grants}
    )
    exact_plan = await pgdm.plan_migration(pg_db, reg_two_roles, schema="core")
    assert [op.op_kind for op in exact_plan.ops] == ["create_role", "grant_schema"]


async def test_login_role_membership_granted_in_migration_survives_next_plan_and_drift(
    pg_db: TestDB,
) -> None:
    """Granting a declared role to an unmanaged login keeps membership across plan and drift."""
    await pg_db.drop_schema("core", cascade=True)
    suffix = uuid4().hex[:8]
    app_ro = f"app_ro_{suffix}"
    login_name = f"alice_{suffix}"

    # Pre-existing login managed outside pgdorm models.
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=login_name))

    role_decl = pgd.Role(app_ro)
    reg = pgd.Registry(
        Region,
        roles={
            role_decl: (
                pgd.Grant.schema("core", privileges=(Privilege.USAGE,)),
                pgd.Grant.table(Region, privileges=(Privilege.SELECT,)),
            ),
        },
    )
    init_plan = await pgdm.plan_migration(pg_db, reg, schema="core")

    mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="grant_app_ro_to_login",
        ops=(*init_plan.ops, pgdm.GrantRole(role=app_ro, grantee=login_name)),
    )
    applied = await pgdm.upgrade_schema(pg_db, (mig,), schema="core", tables=reg)
    assert len(applied) == 1
    assert applied[0].managed_roles == [app_ro]

    is_member = await pg_db.scalar(
        pgd.select_expr(pgd.func("pg_has_role", login_name, app_ro, "MEMBER", returns=bool))
    )
    assert is_member is True

    # Neither plan nor drift tries to revoke the login's membership or unmanage the login.
    next_plan = await pgdm.plan_migration(pg_db, reg, schema="core")
    assert next_plan.is_empty, f"Unexpected plan ops: {next_plan.ops}"
    drift = await pgdm.check_drift(pg_db, tables=reg, schema="core")
    assert drift.in_sync, f"Unexpected drift: {drift.items}"

    app = pgdm.MigrationApp(reg, schema="core", migrations=(mig,))
    assert (await app.plan(pg_db)).is_empty
    assert (await app.check_drift(pg_db)).in_sync
