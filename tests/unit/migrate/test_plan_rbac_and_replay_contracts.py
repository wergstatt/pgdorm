"""Table-driven mutation-hardening contracts for RBAC ops and offline snapshot replay."""

import importlib
from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import DefaultPrivilegeObject, IndexMethod, PolicyCmd, Privilege
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import ConstraintKind, GrantTargetKind
from tests.test_support.plan_builders import (
    BRK,
    NONE,
    SAFE,
    HazardSpec,
    absent,
    col,
    dep,
    hz_tuples,
    replay_ops,
)
from tests.test_support.rbac_fixtures import Workspace

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    (
        "op",
        "expected_hazards",
        "expected_provides",
        "expected_requires",
        "expected_step_hazard",
        "expected_sql",
    ),
    [
        pytest.param(
            pgdm.CreateRole(name=" app_rw "),
            (),
            frozenset({dep("role", "", "", "app_rw"), dep("cluster_roles", "", "")}),
            frozenset(),
            SAFE,
            "CREATE ROLE app_rw NOLOGIN NOBYPASSRLS",
            id="create-role",
        ),
        pytest.param(
            pgdm.GrantRole(role="app_ro", grantee="app_rw"),
            (),
            frozenset({dep("role_grant", "", "app_rw", "app_ro")}),
            frozenset({dep("role", "", "", "app_ro"), dep("role", "", "", "app_rw")}),
            SAFE,
            "GRANT app_ro TO app_rw",
            id="grant-role",
        ),
        pytest.param(
            pgdm.RevokeRole(role="app_ro", grantee="app_rw"),
            ((BRK, "revoke_role", None),),
            frozenset({absent("role_grant", "", "app_rw", "app_ro")}),
            frozenset({dep("role", "", "", "app_ro"), dep("role", "", "", "app_rw")}),
            BRK,
            "REVOKE app_ro FROM app_rw",
            id="revoke-role",
        ),
        pytest.param(
            pgdm.GrantSchema(schema=" app ", role="app_rw", privileges=(Privilege.USAGE,)),
            (),
            frozenset({dep("schema_grant", "app", "", "app_rw"), dep("rbac_grants", "app", "")}),
            frozenset(
                {
                    dep("schema", "app", ""),
                    dep("role", "", "", "app_rw"),
                    dep("schema_tables", "app", ""),
                }
            ),
            SAFE,
            "GRANT USAGE ON SCHEMA app TO app_rw",
            id="grant-schema",
        ),
        pytest.param(
            pgdm.RevokeSchema(schema="app", role="public", privileges=(Privilege.CREATE,)),
            ((BRK, "revoke_schema", None),),
            frozenset({absent("schema_grant", "app", "", "PUBLIC")}),
            frozenset({dep("schema", "app", "")}),
            BRK,
            "REVOKE CREATE ON SCHEMA app FROM PUBLIC",
            id="revoke-schema-public",
        ),
        pytest.param(
            pgdm.GrantTable(
                table="item", schema="app", role="app_rw", privileges=(Privilege.SELECT,)
            ),
            (),
            frozenset(
                {
                    dep("table_grant", "app", "item", "app_rw"),
                    dep("rbac_grants", "app", ""),
                    dep("rbac_grants", "app", "item"),
                }
            ),
            frozenset(
                {
                    dep("table", "app", "item"),
                    dep("role", "", "", "app_rw"),
                    dep("schema", "app", ""),
                    dep("schema_tables", "app", ""),
                }
            ),
            SAFE,
            "GRANT SELECT ON TABLE app.item TO app_rw",
            id="grant-table-explicit-schema",
        ),
        pytest.param(
            pgdm.RevokeTable(table="app.item", role="PUBLIC", privileges=(Privilege.DELETE,)),
            ((BRK, "revoke_table", "app.item"),),
            frozenset({absent("table_grant", "app", "item", "PUBLIC")}),
            frozenset({dep("table", "app", "item")}),
            BRK,
            "REVOKE DELETE ON TABLE app.item FROM PUBLIC",
            id="revoke-table-public",
        ),
        pytest.param(
            pgdm.GrantSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.USAGE,)),
            (),
            frozenset(
                {dep("schema_sequences_grant", "app", "", "app_rw"), dep("rbac_grants", "app", "")}
            ),
            frozenset(
                {
                    dep("schema", "app", ""),
                    dep("role", "", "", "app_rw"),
                    dep("schema_tables", "app", ""),
                }
            ),
            SAFE,
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO app_rw",
            id="grant-schema-sequences",
        ),
        pytest.param(
            pgdm.RevokeSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.UPDATE,)),
            ((BRK, "revoke_schema_sequences", None),),
            frozenset({absent("schema_sequences_grant", "app", "", "app_rw")}),
            frozenset({dep("schema", "app", ""), dep("role", "", "", "app_rw")}),
            BRK,
            "REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA app FROM app_rw",
            id="revoke-schema-sequences",
        ),
        pytest.param(
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.SELECT,),
            ),
            (),
            frozenset({dep("default_tables", "app", "", "app_rw"), dep("rbac_grants", "app", "")}),
            frozenset(
                {
                    dep("schema", "app", ""),
                    dep("role", "", "", "app_rw"),
                    dep("schema_tables", "app", ""),
                }
            ),
            SAFE,
            "ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT ON TABLES TO app_rw",
            id="alter-default-privs-grant-tables",
        ),
        pytest.param(
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.SEQUENCES,
                privileges=(Privilege.USAGE,),
                revoke=True,
            ),
            ((BRK, "revoke_default_privileges", None),),
            frozenset({absent("default_sequences", "app", "", "app_rw")}),
            frozenset({dep("schema", "app", ""), dep("role", "", "", "app_rw")}),
            BRK,
            "ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE USAGE ON SEQUENCES FROM app_rw",
            id="alter-default-privs-revoke-sequences",
        ),
    ],
)
def test_rbac_ops_hazards_dependencies_locks_and_sql(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[HazardSpec, ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_step_hazard: pgdm.HazardLevel,
    expected_sql: str,
) -> None:
    assert hz_tuples(op) == expected_hazards
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 1
    st = plan.steps[0]
    assert (st.lock_mode, st.hazard_level, st.retry_on_lock_timeout, st.sql) == (
        NONE,
        expected_step_hazard,
        False,
        expected_sql,
    )


@pytest.mark.parametrize(
    ("factory", "exc_type", "match"),
    [
        pytest.param(
            lambda: pgdm.CreateRole(name="bad\x00role"),
            ValueError,
            "non-empty role name",
            id="role-nul-byte",
        ),
        pytest.param(
            lambda: pgdm.GrantRole(role="app_ro", grantee="PUBLIC"),
            ValueError,
            "grantee cannot be the pseudo-role PUBLIC",
            id="grantee-public-rejected",
        ),
        pytest.param(
            lambda: pgdm.GrantSchema(schema="bad\x00sch", role="app_rw", privileges=("USAGE",)),
            ValueError,
            "non-empty schema name",
            id="schema-nul-byte",
        ),
        pytest.param(
            lambda: pgdm.GrantSchema(
                schema="app",
                role="app_rw",
                privileges=b"USAGE",  # ty: ignore[invalid-argument-type]
            ),
            TypeError,
            "not str",
            id="privileges-bytes-rejected",
        ),
        pytest.param(
            lambda: pgdm.GrantSchemaSequences(schema="app", role="app_rw", privileges=("DELETE",)),
            ValueError,
            "Invalid sequences privilege",
            id="disallowed-sequence-priv",
        ),
        pytest.param(
            lambda: pgdm.GrantTable(table="app.item", role="app_rw", privileges=("BOGUS",)),
            ValueError,
            "Invalid table privilege",
            id="unknown-table-priv",
        ),
    ],
)
def test_rbac_validation_edge_cases(factory: object, exc_type: type[Exception], match: str) -> None:
    assert callable(factory)
    with pytest.raises(exc_type, match=match):
        factory()


def _rich_table() -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(
            col("item_id", primary_key=True),
            col("alt_id"),
            replace(col("code", "text"), not_null_constraint="nn_code", not_null_validated=False),
            replace(col("note", "text"), not_null_constraint="nn_note", not_null_validated=False),
        ),
        primary_key_columns=("item_id",),
        primary_key_name="pk_item",
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_keep",
                columns=("alt_id",),
                ref_schema="app",
                ref_table="item",
                ref_columns=("item_id",),
                validated=False,
                enforced=False,
            ),
            pgdm.FkSnapshot(
                name="fk_drop",
                columns=("alt_id",),
                ref_schema="app",
                ref_table="item",
                ref_columns=("item_id",),
                validated=False,
                enforced=True,
            ),
        ),
        unique_constraints=(
            pgdm.UniqueSnapshot(name="uq_keep", columns=("code",)),
            pgdm.UniqueSnapshot(name="uq_drop", columns=("alt_id",)),
        ),
        checks=(
            pgdm.CheckSnapshot(name="ck_keep", expr_sql="alt_id > 0", validated=False),
            pgdm.CheckSnapshot(name="ck_drop", expr_sql="item_id > 0", validated=False),
        ),
        temporal_constraints=(
            pgdm.TemporalSnapshot(
                name="tq_keep", columns=("code",), range_column="span", is_primary_key=False
            ),
            pgdm.TemporalSnapshot(
                name="tq_drop", columns=("alt_id",), range_column="span", is_primary_key=False
            ),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(name="ex_keep", using=IndexMethod.GIST, elements=(("code", "="),)),
            pgdm.ExcludeSnapshot(
                name="ex_drop", using=IndexMethod.GIST, elements=(("alt_id", "="),)
            ),
        ),
        type_seeds=(("1", "open"), ("2", "closed")),
        rls_enabled=True,
        rls_forced=True,
    )


def test_replay_constraint_drop_rename_pk_validate_and_enforced_transitions() -> None:
    base = _rich_table()
    replayed = replay_ops(
        (
            pgdm.CreateTable(table=base),
            pgdm.DropConstraint(
                table="app.item", name="fk_drop", constraint_kind=ConstraintKind.FK
            ),
            pgdm.DropConstraint(
                table="app.item", name="uq_drop", constraint_kind=ConstraintKind.UNIQUE
            ),
            pgdm.DropConstraint(
                table="app.item", name="ck_drop", constraint_kind=ConstraintKind.CHECK
            ),
            pgdm.DropConstraint(
                table="app.item", name="tq_drop", constraint_kind=ConstraintKind.TEMPORAL
            ),
            pgdm.DropConstraint(
                table="app.item", name="ex_drop", constraint_kind=ConstraintKind.EXCLUDE
            ),
            pgdm.RenameConstraint(table="app.item", old_name="pk_item", new_name="pk_item_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="nn_code", new_name="nn_code_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="fk_keep", new_name="fk_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="uq_keep", new_name="uq_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="ck_keep", new_name="ck_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="tq_keep", new_name="tq_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="ex_keep", new_name="ex_keep_v2"),
            pgdm.ValidateConstraint(table="app.item", name="nn_code_v2"),
            pgdm.ValidateConstraint(table="app.item", name="ck_keep_v2"),
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_keep_v2", enforced=True),
        )
    )
    tbl = replayed.tables["item"]
    assert tbl.primary_key_name == "pk_item_v2"
    assert [fk.name for fk in tbl.foreign_keys] == ["fk_keep_v2"]
    assert (tbl.foreign_keys[0].enforced, tbl.foreign_keys[0].validated) == (True, True)
    assert [u.name for u in tbl.unique_constraints] == ["uq_keep_v2"]
    assert [c.name for c in tbl.checks] == ["ck_keep_v2"]
    assert tbl.checks[0].validated is True
    assert [t.name for t in tbl.temporal_constraints] == ["tq_keep_v2"]
    assert [e.name for e in tbl.excludes] == ["ex_keep_v2"]
    cols = tbl.column_map()
    assert (cols["code"].not_null_constraint, cols["code"].not_null_validated) == (
        "nn_code_v2",
        True,
    )
    assert (cols["note"].not_null_constraint, cols["note"].not_null_validated) == ("nn_note", False)
    assert pgdm.diff_snapshots(replayed, replace(replayed)) == ()

    un_tbl = replay_ops(
        (
            pgdm.CreateTable(table=tbl),
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_keep_v2", enforced=False),
            pgdm.AlterConstraintEnforced(table="app.item", name="ck_keep_v2", enforced=False),
        )
    ).tables["item"]
    assert (un_tbl.foreign_keys[0].enforced, un_tbl.foreign_keys[0].validated) == (False, False)
    assert (un_tbl.checks[0].enforced, un_tbl.checks[0].validated) == (False, False)

    swapped = replay_ops(
        (
            pgdm.CreateTable(table=base),
            pgdm.DropConstraint(
                table="app.item", name="pk_item", constraint_kind=ConstraintKind.PK
            ),
            pgdm.AddPrimaryKey(table="app.item", name="pk_alt", columns=("alt_id",)),
        )
    ).tables["item"]
    assert (swapped.primary_key_name, swapped.primary_key_columns) == ("pk_alt", ("alt_id",))
    assert swapped.column_map()["item_id"].primary_key is False
    assert swapped.column_map()["alt_id"].primary_key is True


def test_replay_rls_sync_type_table_and_rbac_all_expansion() -> None:
    base = _rich_table()
    rls_snap = replay_ops(
        (pgdm.CreateTable(table=base), pgdm.DisableRls(table="app.item", no_force=False))
    )
    assert (rls_snap.tables["item"].rls_enabled, rls_snap.tables["item"].rls_forced) == (
        False,
        True,
    )
    re_en = replay_ops(
        (
            pgdm.CreateTable(table=rls_snap.tables["item"]),
            pgdm.EnableRls(table="app.item", force=False),
            pgdm.CreatePolicy(
                table="app.item",
                policy=pgdm.PolicySnapshot(name="p_one", cmd=PolicyCmd.SELECT, using_sql="true"),
            ),
            pgdm.CreatePolicy(
                table="app.item",
                policy=pgdm.PolicySnapshot(name="p_two", cmd=PolicyCmd.SELECT, using_sql="true"),
            ),
            pgdm.DropPolicy(table="app.item", name="p_one"),
        )
    )
    assert (re_en.tables["item"].rls_enabled, re_en.tables["item"].rls_forced) == (True, True)
    assert [p.name for p in re_en.tables["item"].policies] == ["p_two"]

    pruned = replay_ops(
        (
            pgdm.CreateTable(table=base),
            pgdm.SyncTypeTable(
                table="app.item",
                pk_column="item_id",
                pk_pg_type="bigint",
                seeds=(("3", "archived"),),
                prune=True,
            ),
        )
    )
    assert pruned.tables["item"].type_seeds == (("3", "archived"),)

    rbac = replay_ops(
        (
            pgdm.CreateTable(table=base),
            pgdm.CreateRole(name="app_rw"),
            pgdm.GrantTable(table="item", schema="app", role="app_rw", privileges=(Privilege.ALL,)),
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.TABLES,
                privileges=(Privilege.ALL,),
            ),
            pgdm.AlterDefaultPrivileges(
                schema="app",
                role="app_rw",
                object_kind=DefaultPrivilegeObject.SEQUENCES,
                privileges=(Privilege.ALL,),
            ),
            pgdm.RevokeTable(
                table="item", schema="app", role="app_rw", privileges=(Privilege.DELETE,)
            ),
        )
    )
    grants = {(g.role, g.target_kind, g.schema, g.table): g.privileges for g in rbac.grants}
    assert len(grants[("app_rw", GrantTargetKind.TABLE, "app", "item")]) == 6
    assert Privilege.DELETE not in grants[("app_rw", GrantTargetKind.TABLE, "app", "item")]
    assert len(grants[("app_rw", GrantTargetKind.DEFAULT_TABLES, "app", None)]) == 7
    assert grants[("app_rw", GrantTargetKind.DEFAULT_SEQUENCES, "app", None)] == (
        Privilege.SELECT,
        Privilege.UPDATE,
        Privilege.USAGE,
    )


def test_removed_role_drift_formatting_format_plan_and_chain_helpers(tmp_path: Path) -> None:
    fmt_mod = importlib.import_module("pgdorm.migrate._cli._format")
    pol_mod = importlib.import_module("pgdorm.migrate._exec._policy")
    ver_mod = importlib.import_module("pgdorm.migrate._exec._verify")

    # 1. format_plan displays metadata-only UnmanageRole plans cleanly
    meta_plan = pgdm.compile_plan(
        (pgdm.UnmanageRole(name="old_role"),), schema="workspace", title="drop_tracking"
    )
    rendered_text = fmt_mod.format_plan(meta_plan)
    assert "(metadata)" in rendered_text
    assert "UnmanageRole" in rendered_text

    # 2. detect_drift formats leftover role membership, sequence grants, and default privileges
    recorded = pgdm.SchemaSnapshot(
        schema="workspace",
        roles=(pgdm.RoleSnapshot(name="kept_role"),),
    )
    live_extra = pgdm.SchemaSnapshot(
        schema="workspace",
        roles=(
            pgdm.RoleSnapshot(name="kept_role", members=("old_role",)),
            pgdm.RoleSnapshot(name="old_role"),
        ),
        grants=(
            pgdm.GrantSnapshot(
                role="old_role",
                target_kind=GrantTargetKind.SEQUENCES,
                schema="workspace",
                privileges=(Privilege.USAGE,),
            ),
            pgdm.GrantSnapshot(
                role="old_role",
                target_kind=GrantTargetKind.DEFAULT_TABLES,
                schema="workspace",
                privileges=(Privilege.SELECT,),
            ),
        ),
    )
    drift = pgdm.detect_drift(recorded, live_extra)
    details = [it.detail for it in drift.items]
    assert any("old_role" in d and "membership" in d for d in details)
    assert any("old_role" in d and "sequences" in d for d in details)
    assert any("old_role" in d and "default SELECT" in d for d in details)
    # Kept role membership change (both roles still recorded) uses repr(op)
    live_kept_mem = pgdm.SchemaSnapshot(
        schema="workspace",
        roles=(
            pgdm.RoleSnapshot(name="kept_role", members=("kept_b",)),
            pgdm.RoleSnapshot(name="kept_b"),
        ),
    )
    rec_both = pgdm.SchemaSnapshot(
        schema="workspace",
        roles=(pgdm.RoleSnapshot(name="kept_role"), pgdm.RoleSnapshot(name="kept_b")),
    )
    kept_drift = pgdm.detect_drift(rec_both, live_kept_mem)
    assert any("GrantRole(" in it.detail for it in kept_drift.items)

    # 3. active_roles_from_migrations, _resolve_applied_prev_roles, _plan_tracked_roles,
    #    _has_role_privileges_or_members, _strip_removed_roles, and _resolve_plan_migrations
    m1 = pgdm.Migration(
        version="20260701_aaaaaa",
        title="m1",
        ops=(pgdm.CreateRole(name="r1"), pgdm.CreateRole(name="r2")),
    )
    m2 = pgdm.Migration(
        version="20260702_bbbbbb",
        title="m2",
        ops=(pgdm.UnmanageRole(name="r2"),),
    )
    assert pol_mod.active_roles_from_migrations((m1, m2)) == frozenset({"r1"})
    assert pol_mod.active_roles_from_migrations((m1, m2), through_version=m1.version) == frozenset(
        {"r1", "r2"}
    )

    legacy_rec = pgdm.MigrationRecord(
        migration_record_id=1,
        target_schema="workspace",
        version=m1.version,
        title="m1",
        migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
        migration_status_type_id=pgdm.MigrationStatus.APPLIED,
        checksum=m1.checksum,
        managed_roles=None,
    )
    assert ver_mod._resolve_applied_prev_roles(legacy_rec, (m1, m2)) == frozenset({"r1", "r2"})
    assert ver_mod._plan_tracked_roles(legacy_rec, frozenset({"r1"}), (m1, m2)) == frozenset(
        {"r1", "r2"}
    )
    assert ver_mod._plan_tracked_roles(legacy_rec, frozenset({"r1"}), ()) == frozenset({"r1"})

    mem_only_live = pgdm.SchemaSnapshot(
        schema="workspace",
        roles=(pgdm.RoleSnapshot(name="kept_role", members=("old_role",)),),
    )
    assert ver_mod._has_role_privileges_or_members(mem_only_live, frozenset({"old_role"}))
    assert not ver_mod._has_role_privileges_or_members(mem_only_live, frozenset({"other"}))
    assert ver_mod._strip_removed_roles(mem_only_live, frozenset()) is mem_only_live
    stripped = ver_mod._strip_removed_roles(live_extra, frozenset({"old_role"}))
    assert [r.name for r in stripped.roles] == ["kept_role"]
    assert stripped.roles[0].members == ()
    assert stripped.grants == ()

    m_dir = tmp_path / "migs"
    m_dir.mkdir()
    app = pgdm.MigrationApp(tables=(Workspace,), schema="workspace")
    assert app._resolve_plan_migrations(m_dir) == ()
    assert app._resolve_plan_migrations(None) == ()


def test_type_table_seed_sorting_diff_and_replay_across_digit_boundaries() -> None:
    import pgdorm.migrate._catalog as pgm_catalog
    import pgdorm.migrate._plan as pgm_plan

    mixed = (
        ("10", "ten"),
        ("2", "two"),
        ("9", "nine"),
        ("1", "one"),
        ("beta", "b"),
        ("alpha", "a"),
    )
    assert pgm_catalog.sort_type_seeds(mixed) == (
        ("1", "one"),
        ("2", "two"),
        ("9", "nine"),
        ("10", "ten"),
        ("alpha", "a"),
        ("beta", "b"),
    )

    cols = (
        pgdm.ColumnSnapshot(name="task_state_type_id", pg_type="integer", primary_key=True),
        pgdm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
    )
    cur_tbl = pgdm.TableSnapshot(
        name="task_state_type",
        schema="public",
        columns=cols,
        primary_key_columns=("task_state_type_id",),
        type_seeds=(("10", "ten"), ("9", "nine")),
    )
    des_tbl = pgdm.TableSnapshot(
        name="task_state_type",
        schema="public",
        columns=cols,
        primary_key_columns=("task_state_type_id",),
        type_seeds=(("9", "nine"), ("10", "ten")),
    )
    assert (
        pgdm.diff_snapshots(
            pgdm.SchemaSnapshot(schema="public", tables={"task_state_type": cur_tbl}),
            pgdm.SchemaSnapshot(schema="public", tables={"task_state_type": des_tbl}),
        )
        == ()
    )

    twelve_seeds = tuple((str(i), f"state_{i}") for i in range(1, 13))
    replayed = pgm_plan.replay_migrations_to_snapshot(
        (
            pgdm.Migration(
                version="20260101_aaaaaa",
                title="init",
                ops=(
                    pgdm.CreateTable(
                        table=pgdm.TableSnapshot(name="task_state_type", columns=cols)
                    ),
                    pgdm.SyncTypeTable(
                        table="task_state_type",
                        pk_column="task_state_type_id",
                        pk_pg_type="integer",
                        seeds=twelve_seeds,
                    ),
                ),
            ),
        ),
        schema="public",
    )
    assert replayed.tables["task_state_type"].type_seeds == twelve_seeds
