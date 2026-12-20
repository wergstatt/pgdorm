"""Unit tests for declarative RBAC migration ops, snapshots, diffing, ordering, and MigrationApp."""

from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate.enums import GrantTargetKind, PolicyCmd
from tests.test_support.dorm import DoorEvent, Dormitory, Guest, Region
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    AUDITOR_ROLE,
    Document,
    ItemKindType,
    Member,
    Workspace,
    WorkspaceUnforced,
)

pytestmark = pytest.mark.unit


def test_rbac_ops_typed_parity_sql_hazards_and_rendering() -> None:
    pairs: tuple[tuple[pgm.MigrationOp, pgm.MigrationOp, str, bool], ...] = (
        (
            pgm.CreateRole(name=APP_ROLE),
            pgm.CreateRole(name="app_user"),
            "CREATE ROLE app_user NOLOGIN NOBYPASSRLS",
            False,
        ),
        (
            pgm.GrantRole(role=APP_ROLE, grantee=AUDITOR_ROLE),
            pgm.GrantRole(role="app_user", grantee="app_auditor"),
            "GRANT app_user TO app_auditor",
            False,
        ),
        (
            pgm.RevokeRole(role=APP_ROLE, grantee=AUDITOR_ROLE),
            pgm.RevokeRole(role="app_user", grantee="app_auditor"),
            "REVOKE app_user FROM app_auditor",
            True,
        ),
        (
            pgm.GrantSchema(
                schema="workspace",
                role=APP_ROLE,
                privileges=(Privilege.USAGE, Privilege.CREATE, Privilege.USAGE),
            ),
            pgm.GrantSchema(schema="workspace", role="app_user", privileges=("usage", "CREATE")),
            "GRANT USAGE, CREATE ON SCHEMA workspace TO app_user",
            False,
        ),
        (
            pgm.RevokeSchema(schema="workspace", role="public", privileges=(Privilege.CREATE,)),
            pgm.RevokeSchema(schema="workspace", role="PUBLIC", privileges=("CREATE",)),
            "REVOKE CREATE ON SCHEMA workspace FROM PUBLIC",
            True,
        ),
        (
            pgm.GrantTable(
                table=Document,
                role=APP_ROLE,
                privileges=(Privilege.SELECT, Privilege.INSERT),
            ),
            pgm.GrantTable(
                table="workspace.document",
                role="app_user",
                privileges=("SELECT", "INSERT"),
            ),
            "GRANT SELECT, INSERT ON TABLE workspace.document TO app_user",
            False,
        ),
        (
            pgm.RevokeTable(
                table=Document,
                role=APP_ROLE,
                privileges=(Privilege.DELETE,),
            ),
            pgm.RevokeTable(
                table="workspace.document",
                role="app_user",
                privileges=("delete",),
            ),
            "REVOKE DELETE ON TABLE workspace.document FROM app_user",
            True,
        ),
        (
            pgm.GrantSchemaSequences(
                schema="workspace",
                role=APP_ROLE,
                privileges=(Privilege.USAGE, Privilege.SELECT),
            ),
            pgm.GrantSchemaSequences(
                schema="workspace",
                role="app_user",
                privileges=("USAGE", "SELECT"),
            ),
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA workspace TO app_user",
            False,
        ),
        (
            pgm.RevokeSchemaSequences(
                schema="workspace",
                role=APP_ROLE,
                privileges=(Privilege.UPDATE,),
            ),
            pgm.RevokeSchemaSequences(
                schema="workspace",
                role="app_user",
                privileges=("UPDATE",),
            ),
            "REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA workspace FROM app_user",
            True,
        ),
        (
            pgm.AlterDefaultPrivileges(
                schema="workspace",
                role=APP_ROLE,
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.SELECT,),
            ),
            pgm.AlterDefaultPrivileges(
                schema="workspace",
                role="app_user",
                object_kind="tables",
                privileges=("SELECT",),
            ),
            "ALTER DEFAULT PRIVILEGES IN SCHEMA workspace GRANT SELECT ON TABLES TO app_user",
            False,
        ),
        (
            pgm.AlterDefaultPrivileges(
                schema="workspace",
                role=APP_ROLE,
                object_kind=DefaultPrivilegeObject.SEQUENCES,
                privileges=(Privilege.USAGE, Privilege.SELECT),
                revoke=True,
            ),
            pgm.AlterDefaultPrivileges(
                schema="workspace",
                role="app_user",
                object_kind="SEQUENCES",
                privileges=("USAGE", "SELECT"),
                revoke=True,
            ),
            "ALTER DEFAULT PRIVILEGES IN SCHEMA workspace "
            "REVOKE USAGE, SELECT ON SEQUENCES FROM app_user",
            True,
        ),
    )

    for typed_op, str_op, expected_sql, is_breaking in pairs:
        assert typed_op == str_op
        assert hash(typed_op) == hash(str_op)
        plan = pgm.compile_plan((typed_op,), schema="workspace", version="20260701_aaaaaa")
        assert plan.steps[0].sql == expected_sql
        assert plan.has_breaking is is_breaking
        rendered = pgm.render_python_migration(plan)
        assert type(typed_op).__name__ in rendered

    # Explicit schema= override on GrantTable / RevokeTable works
    gt_explicit = pgm.GrantTable(
        table="document", schema="workspace", role="PUBLIC", privileges=("SELECT",)
    )
    rt_explicit = pgm.RevokeTable(
        table="document", schema="workspace", role="PUBLIC", privileges=("SELECT",)
    )
    explicit_plan = pgm.compile_plan((gt_explicit, rt_explicit), schema="public")
    assert explicit_plan.steps[0].sql == "GRANT SELECT ON TABLE workspace.document TO PUBLIC"
    assert explicit_plan.steps[1].sql == "REVOKE SELECT ON TABLE workspace.document FROM PUBLIC"


def test_rbac_ops_and_create_policy_validation_errors() -> None:
    with pytest.raises(TypeError, match=r"Expected a pg\.Role or str"):
        pgm.CreateRole(name=123)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="non-empty role name"):
        pgm.CreateRole(name="   ")
    with pytest.raises(ValueError, match="pseudo-role PUBLIC"):
        pgm.CreateRole(name="PUBLIC")
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgm.GrantSchema(schema="", role=APP_ROLE, privileges=("USAGE",))
    with pytest.raises(TypeError, match="not str"):
        pgm.GrantSchema(
            schema="workspace",
            role=APP_ROLE,
            privileges="USAGE",  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(TypeError, match="entries must be Privilege or str"):
        pgm.GrantSchema(
            schema="workspace",
            role=APP_ROLE,
            privileges=(123,),  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(ValueError, match="Invalid schema privilege"):
        pgm.GrantSchema(schema="workspace", role=APP_ROLE, privileges=("SELECT",))
    with pytest.raises(ValueError, match="must not be empty"):
        pgm.GrantSchema(schema="workspace", role=APP_ROLE, privileges=())
    with pytest.raises(ValueError, match="object_kind"):
        pgm.AlterDefaultPrivileges(
            schema="workspace", role=APP_ROLE, object_kind="FUNCTIONS", privileges=("SELECT",)
        )
    with pytest.raises(ValueError, match="object_kind"):
        pgm.AlterDefaultPrivileges(
            schema="workspace",
            role=APP_ROLE,
            object_kind=123,  # ty: ignore[invalid-argument-type]
            privileges=("SELECT",),
        )

    # CreatePolicy accepts Role | str, deduplicates, and rejects invalid role entries
    pol = pgm.CreatePolicy(
        table=Document,
        name="p_roles",
        using=Document.document_id > 0,
        cmd=PolicyCmd.SELECT,
        roles=(APP_ROLE, "app_user", "public"),
    )
    assert pol.roles == ("app_user", "PUBLIC")
    pol_plan = pgm.compile_plan((pol,), schema="workspace")
    assert "TO app_user, PUBLIC" in (pol_plan.steps[0].sql or "")

    with pytest.raises(TypeError, match="expects a sequence of Role or str"):
        pgm.CreatePolicy(
            table=Document,
            name="p_bad_roles",
            using=Document.document_id > 0,
            roles=APP_ROLE,  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(ValueError, match="must be non-empty"):
        pgm.CreatePolicy(
            table=Document, name="p_blank", using=Document.document_id > 0, roles=("  ",)
        )
    with pytest.raises(TypeError, match="entries must be Role or str"):
        pgm.CreatePolicy(
            table=Document,
            name="p_bad_entry",
            using=Document.document_id > 0,
            roles=(42,),  # ty: ignore[invalid-argument-type]
        )

    # CreatePolicy.from_snapshot validates name and clauses cleanly
    snap_pol = pgm.PolicySnapshot(
        name="p_snap",
        cmd=PolicyCmd.SELECT,
        permissive=True,
        roles=("app_user",),
        using_sql="is_public",
    )
    from_snap = pgm.CreatePolicy.from_snapshot(Document, snap_pol)
    assert from_snap.name == "p_snap"
    assert from_snap.roles == ("app_user",)
    assert from_snap.using_sql == "is_public"
    with pytest.raises(ValueError, match="non-empty policy `name`"):
        pgm.CreatePolicy.from_snapshot(Document, replace(snap_pol, name="  "))


def test_rbac_topological_ordering() -> None:
    snap = pgm.snapshot_from_tables(
        Workspace, Member, Document, schema="workspace", roles=(APP_ROLE,)
    )
    raw_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.CreatePolicy(
            table=Document,
            name="doc_sel",
            using=Document.document_id > 0,
            cmd=PolicyCmd.SELECT,
            roles=(APP_ROLE,),
        ),
        pgm.ForceRls(table=Document, force=True),
        pgm.EnableRls(table=Document, force=False),
        pgm.AlterDefaultPrivileges(
            schema="workspace",
            role=APP_ROLE,
            object_kind=DefaultPrivilegeObject.TABLES,
            privileges=(Privilege.SELECT,),
        ),
        pgm.GrantSchemaSequences(
            schema="workspace",
            role=APP_ROLE,
            privileges=(Privilege.USAGE, Privilege.SELECT),
        ),
        pgm.GrantTable(table=Document, role=APP_ROLE, privileges=(Privilege.SELECT,)),
        pgm.GrantSchema(schema="workspace", role=APP_ROLE, privileges=(Privilege.USAGE,)),
        pgm.CreateTable(table=snap.tables["document"]),
        pgm.CreateTable(table=snap.tables["member"]),
        pgm.CreateTable(table=snap.tables["workspace"]),
        pgm.CreateSchema(schema="workspace", if_not_exists=True),
        pgm.CreateRole(name=APP_ROLE),
    )
    ordered = pgm.order_ops_by_dependencies(raw_ops, schema="workspace")
    kinds = [op.op_kind for op in ordered]
    assert kinds[0] == "create_role"
    assert kinds[1] == "create_schema"
    assert kinds[2:5] == ["create_table", "create_table", "create_table"]
    assert set(kinds[5:9]) == {
        "grant_schema",
        "grant_table",
        "grant_schema_sequences",
        "alter_default_privileges",
    }
    assert kinds[9:] == ["enable_rls", "force_rls", "create_policy"]

    # GrantRole / RevokeRole, PUBLIC grants, and revoke ops order cleanly after CreateRole
    role_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.RevokeSchema(schema="workspace", role=AUDITOR_ROLE, privileges=(Privilege.USAGE,)),
        pgm.GrantSchema(schema="workspace", role="PUBLIC", privileges=(Privilege.USAGE,)),
        pgm.RevokeTable(table=Document, role=APP_ROLE, privileges=(Privilege.DELETE,)),
        pgm.RevokeSchemaSequences(
            schema="workspace", role=APP_ROLE, privileges=(Privilege.UPDATE,)
        ),
        pgm.AlterDefaultPrivileges(
            schema="workspace",
            role=APP_ROLE,
            object_kind=DefaultPrivilegeObject.TABLES,
            privileges=(Privilege.DELETE,),
            revoke=True,
        ),
        pgm.RevokeRole(role=APP_ROLE, grantee=AUDITOR_ROLE),
        pgm.GrantRole(role=APP_ROLE, grantee=AUDITOR_ROLE),
        pgm.CreateRole(name=AUDITOR_ROLE),
        pgm.CreateRole(name=APP_ROLE),
    )
    ordered_roles = pgm.order_ops_by_dependencies(role_ops, schema="workspace")
    idx_auditor = ordered_roles.index(pgm.CreateRole(name=AUDITOR_ROLE))
    idx_app = ordered_roles.index(pgm.CreateRole(name=APP_ROLE))
    assert (
        ordered_roles.index(
            pgm.RevokeSchema(schema="workspace", role=AUDITOR_ROLE, privileges=(Privilege.USAGE,))
        )
        > idx_auditor
    )
    assert (
        ordered_roles.index(
            pgm.RevokeTable(table=Document, role=APP_ROLE, privileges=(Privilege.DELETE,))
        )
        > idx_app
    )
    assert ordered_roles.index(pgm.GrantRole(role=APP_ROLE, grantee=AUDITOR_ROLE)) > max(
        idx_auditor, idx_app
    )
    assert ordered_roles.index(pgm.RevokeRole(role=APP_ROLE, grantee=AUDITOR_ROLE)) > max(
        idx_auditor, idx_app
    )


def test_snapshot_from_tables_roles_grants_rls_and_serde() -> None:
    all_role = pg.Role(
        "app_all",
        grants=(
            pg.Grant.schema("workspace", privileges=(Privilege.USAGE, Privilege.CREATE)),
            pg.Grant.table(Workspace, privileges=(Privilege.ALL,)),
            pg.Grant.sequences("workspace", privileges=(Privilege.ALL,)),
        ),
    )
    reg = pg.Registry(Workspace, Member, Document, roles=(APP_ROLE, AUDITOR_ROLE))
    snap = pgm.snapshot_from_tables(reg, schema="workspace", roles=(all_role, APP_ROLE))
    assert [r.name for r in snap.roles] == ["app_all", "app_auditor", "app_user"]
    assert snap.tables["workspace"].rls_enabled is True
    assert snap.tables["workspace"].rls_forced is True
    assert snap.tables["document"].rls_enabled is True
    assert snap.tables["document"].rls_forced is True
    assert [p.name for p in snap.tables["document"].policies] == [
        "workspace_delete",
        "workspace_insert",
        "workspace_restrictive",
        "workspace_select",
    ]
    assert snap.tables["member"].rls_enabled is False
    assert snap.tables["member"].policies == ()

    # Grant.tables expands across all tables in workspace, schema, sequences, and defaults
    grant_keys = {(g.role, g.target_kind, g.schema, g.table): g.privileges for g in snap.grants}
    assert grant_keys[("app_user", GrantTargetKind.SCHEMA, "workspace", None)] == (Privilege.USAGE,)
    assert grant_keys[("app_user", GrantTargetKind.TABLE, "workspace", "document")] == (
        Privilege.DELETE,
        Privilege.INSERT,
        Privilege.SELECT,
        Privilege.UPDATE,
    )
    assert grant_keys[("app_user", GrantTargetKind.SEQUENCES, "workspace", None)] == (
        Privilege.SELECT,
        Privilege.USAGE,
    )
    assert grant_keys[("app_user", GrantTargetKind.DEFAULT_TABLES, "workspace", None)] == (
        Privilege.DELETE,
        Privilege.INSERT,
        Privilege.SELECT,
        Privilege.UPDATE,
    )
    assert grant_keys[("app_user", GrantTargetKind.DEFAULT_SEQUENCES, "workspace", None)] == (
        Privilege.SELECT,
        Privilege.USAGE,
    )
    # Privilege.ALL expands into concrete PG privilege tuples
    assert len(grant_keys[("app_all", GrantTargetKind.TABLE, "workspace", "workspace")]) == 7
    assert grant_keys[("app_all", GrantTargetKind.SEQUENCES, "workspace", None)] == (
        Privilege.SELECT,
        Privilege.UPDATE,
        Privilege.USAGE,
    )

    # Backwards-compatible JSON round-trip and canonical hash sensitivity
    as_dict = snap.to_dict()
    assert "roles" in as_dict
    assert "grants" in as_dict
    assert pgm.SchemaSnapshot.from_dict(as_dict) == snap
    legacy_dict = {k: v for k, v in as_dict.items() if k not in ("roles", "grants")}
    legacy_snap = pgm.SchemaSnapshot.from_dict(legacy_dict)
    assert legacy_snap.roles == ()
    assert legacy_snap.grants == ()
    assert legacy_snap.canonical_hash() != snap.canonical_hash()

    # Non-identity schema skips auto include_sequences on Grant.tables and Grant.schema
    no_seq_role = pg.Role(
        "type_reader",
        grants=(
            pg.Grant.schema("workspace", include_sequences=True),
            pg.Grant.tables(
                "workspace",
                privileges=(Privilege.SELECT,),
                include_schema=False,
                include_sequences=False,
                default_privileges=False,
            ),
        ),
    )
    tt_snap = pgm.snapshot_from_tables(ItemKindType, schema="workspace", roles=(no_seq_role,))
    assert not any(g.target_kind == "sequences" for g in tt_snap.grants)

    # Grant.tables with default_privileges=True and include_sequences=False skips default_sequences
    def_only_role = pg.Role(
        "def_only",
        grants=(
            pg.Grant.tables(
                "workspace",
                privileges=(Privilege.SELECT,),
                include_schema=True,
                include_sequences=False,
                default_privileges=True,
            ),
        ),
    )
    def_snap = pgm.snapshot_from_tables(Workspace, schema="workspace", roles=(def_only_role,))
    kinds = {g.target_kind for g in def_snap.grants}
    assert "default_tables" in kinds
    assert "default_sequences" not in kinds
    assert "sequences" not in kinds

    # Conflicting role definitions raise SchemaLintError
    conflicting = pg.Role("app_user", grants=(pg.Grant.schema("workspace"),))
    with pytest.raises(pg.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        pgm.snapshot_from_tables(reg, schema="workspace", roles=(conflicting,))


def test_diff_snapshots_rbac_rls_and_drift() -> None:
    empty = pgm.SchemaSnapshot(schema="workspace", schemas=(), tables={})
    reg = pg.Registry(Workspace, Member, Document, roles=(APP_ROLE, AUDITOR_ROLE))
    desired = pgm.snapshot_from_tables(reg, schema="workspace")

    # Initial diff creates roles, schema, tables, grants, RLS, and policies in order
    ops = pgm.diff_snapshots(empty, desired)
    op_kinds = [op.op_kind for op in ops]
    assert op_kinds[:2] == ["create_role", "create_role"]
    assert "enable_rls" in op_kinds
    assert "create_policy" in op_kinds
    assert "grant_schema" in op_kinds
    assert "grant_table" in op_kinds
    assert "grant_schema_sequences" in op_kinds
    assert "alter_default_privileges" in op_kinds

    # Identical diff is empty
    assert pgm.diff_snapshots(desired, desired) == ()

    # Removing a role never emits DropRole, only revokes its grants
    without_auditor = replace(
        desired,
        roles=(pgm.RoleSnapshot(name="app_user"),),
        grants=tuple(g for g in desired.grants if g.role != "app_auditor"),
    )
    drop_role_ops = pgm.diff_snapshots(desired, without_auditor)
    assert all(op.op_kind != "drop_role" for op in drop_role_ops)
    assert [op.op_kind for op in drop_role_ops] == ["revoke_schema"]

    # Revoking table, sequence, and default privileges emits BREAKING ops (and skips dropped tables)
    narrowed_grants = tuple(
        g
        for g in desired.grants
        if g.target_kind not in ("sequences", "default_tables", "default_sequences")
        and not (g.target_kind == "table" and g.table == "workspace")
    )
    revoke_ops = pgm.diff_snapshots(desired, replace(desired, grants=narrowed_grants))
    revoke_kinds = {op.op_kind for op in revoke_ops}
    assert revoke_kinds == {"revoke_table", "revoke_schema_sequences", "alter_default_privileges"}

    # Dropping a table skips redundant RevokeTable on that table
    drop_doc_snap = replace(
        desired,
        tables={k: v for k, v in desired.tables.items() if k != "document"},
        grants=tuple(g for g in desired.grants if g.table != "document"),
    )
    drop_doc_ops = pgm.diff_snapshots(desired, drop_doc_snap)
    assert any(isinstance(op, pgm.DropTable) and op.table == "document" for op in drop_doc_ops)
    assert not any(
        isinstance(op, pgm.RevokeTable) and "document" in op._table_str() for op in drop_doc_ops
    )

    # GrantSnapshot with ALL expands cleanly in diff
    all_cur = pgm.SchemaSnapshot(
        schema="public",
        tables={},
        roles=(pgm.RoleSnapshot(name="app_user"),),
        grants=(
            pgm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.TABLE,
                schema="public",
                table="guest",
                privileges=(Privilege.ALL,),
            ),
            pgm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.SEQUENCES,
                schema="public",
                privileges=(Privilege.ALL,),
            ),
        ),
    )
    all_des = replace(
        all_cur,
        grants=(
            pgm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.TABLE,
                schema="public",
                table="guest",
                privileges=(
                    Privilege.DELETE,
                    Privilege.INSERT,
                    Privilege.REFERENCES,
                    Privilege.SELECT,
                    Privilege.TRIGGER,
                    Privilege.TRUNCATE,
                    Privilege.UPDATE,
                ),
            ),
            pgm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.SEQUENCES,
                schema="public",
                privileges=(Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE),
            ),
        ),
    )
    assert pgm.diff_snapshots(all_cur, all_des) == ()

    # Table RLS state transitions: enable, force/unforce, disable, and policy add/drop/modify
    ws_unforced = pgm.snapshot_from_tables(WorkspaceUnforced, schema="workspace")
    ws_base = ws_unforced.tables["workspace_unforced"]
    s_none = pgm.SchemaSnapshot(
        schema="workspace",
        tables={"workspace_unforced": replace(ws_base, rls_enabled=False, rls_forced=False)},
    )
    s_en_unforced = ws_unforced
    s_en_forced = pgm.SchemaSnapshot(
        schema="workspace",
        tables={"workspace_unforced": replace(ws_base, rls_enabled=True, rls_forced=True)},
    )
    assert [op.op_kind for op in pgm.diff_snapshots(s_none, s_en_unforced)] == ["enable_rls"]
    assert [op.op_kind for op in pgm.diff_snapshots(s_en_unforced, s_en_forced)] == ["force_rls"]
    assert [op.op_kind for op in pgm.diff_snapshots(s_en_forced, s_en_unforced)] == ["force_rls"]
    assert [op.op_kind for op in pgm.diff_snapshots(s_en_forced, s_none)] == ["disable_rls"]

    # Policy change matched by canonical_desired yields 0 ops; genuine change emits Drop + Create
    doc_tbl = desired.tables["document"]
    canon_pols = tuple(
        replace(p, using_sql="(is_public)") if p.name == "workspace_restrictive" else p
        for p in doc_tbl.policies
    )
    live_rewritten = replace(
        desired, tables={**desired.tables, "document": replace(doc_tbl, policies=canon_pols)}
    )
    canon_des = replace(
        desired, tables={**desired.tables, "document": replace(doc_tbl, policies=canon_pols)}
    )
    assert pgm.diff_snapshots(live_rewritten, desired, canonical_desired=canon_des) == ()

    edited_pols = tuple(
        replace(p, using_sql="NOT is_public") if p.name == "workspace_restrictive" else p
        for p in doc_tbl.policies
    )
    edited_des = replace(
        desired, tables={**desired.tables, "document": replace(doc_tbl, policies=edited_pols)}
    )
    edit_ops = pgm.diff_snapshots(desired, edited_des)
    assert [op.op_kind for op in edit_ops] == ["drop_policy", "create_policy"]

    # Adding a brand-new policy on an existing table emits CreatePolicy
    extra_pol = pgm.PolicySnapshot(
        name="extra_read", cmd=PolicyCmd.SELECT, roles=("app_user",), using_sql="is_public"
    )
    added_pol_des = replace(
        desired,
        tables={
            **desired.tables,
            "document": replace(doc_tbl, policies=(*doc_tbl.policies, extra_pol)),
        },
    )
    assert [op.op_kind for op in pgm.diff_snapshots(desired, added_pol_des)] == ["create_policy"]

    # Repartitioning a table with RLS preserves RLS ops on recreate
    part_snap = pgm.snapshot_from_tables(DoorEvent, schema="ops")
    de_tbl = part_snap.tables["door_event"]
    part_cur = pgm.SchemaSnapshot(
        schema="ops",
        tables={"door_event": replace(de_tbl, partition_by=None)},
    )
    part_des = pgm.SchemaSnapshot(
        schema="ops",
        tables={
            "door_event": replace(
                de_tbl,
                rls_enabled=True,
                rls_forced=True,
                policies=(pgm.PolicySnapshot(name="de_p", using_sql="true"),),
            )
        },
    )
    repart_kinds = [op.op_kind for op in pgm.diff_snapshots(part_cur, part_des)]
    assert repart_kinds == ["drop_table", "create_table", "enable_rls", "create_policy"]

    # detect_drift catches missing recorded role
    missing_role_live = replace(desired, roles=(pgm.RoleSnapshot(name="app_user"),))
    drift = pgm.detect_drift(desired, missing_role_live)
    assert any(it.kind == "create_role" for it in drift.items)


def test_migration_app_preserves_registry_roles() -> None:
    reg = pg.Registry(Workspace, Member, Document, roles=(APP_ROLE,))
    app = pgm.MigrationApp(reg)
    assert app.roles == (APP_ROLE,)
    assert app.schemas == ("workspace",)
    source = app._schema_source()
    assert isinstance(source, pg.Registry)
    assert source.roles == (APP_ROLE,)

    plain_app = pgm.MigrationApp(tables=(Region, Dormitory, Guest), schemas=("core", "desk"))
    assert plain_app.roles == ()
    assert plain_app._schema_source() == (Region, Dormitory, Guest)
