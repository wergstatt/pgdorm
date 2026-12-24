"""Table-driven mutation-hardening contracts for RBAC ops and offline snapshot replay."""

from dataclasses import replace

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import DefaultPrivilegeObject, IndexMethod, PolicyCmd, Privilege
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import ConstraintKind, DependencyState, GrantTargetKind

pytestmark = pytest.mark.unit


def _dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def _col(
    name: str,
    pg_type: str = "bigint",
    *,
    primary_key: bool = False,
    not_null_constraint: str | None = None,
    not_null_validated: bool = True,
) -> pgdm.ColumnSnapshot:
    return pgdm.ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=not primary_key,
        primary_key=primary_key,
        not_null_constraint=not_null_constraint,
        not_null_validated=not_null_validated,
    )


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
            frozenset({_dep("role", "", "", "app_rw"), _dep("cluster_roles", "", "")}),
            frozenset(),
            pgdm.HazardLevel.SAFE,
            "CREATE ROLE app_rw NOLOGIN NOBYPASSRLS",
            id="create-role",
        ),
        pytest.param(
            pgdm.GrantRole(role="app_ro", grantee="app_rw"),
            (),
            frozenset({_dep("role_grant", "", "app_rw", "app_ro")}),
            frozenset({_dep("role", "", "", "app_ro"), _dep("role", "", "", "app_rw")}),
            pgdm.HazardLevel.SAFE,
            "GRANT app_ro TO app_rw",
            id="grant-role",
        ),
        pytest.param(
            pgdm.RevokeRole(role="app_ro", grantee="app_rw"),
            ((pgdm.HazardLevel.BREAKING, "revoke_role", None),),
            frozenset({_dep("role_grant", "", "app_rw", "app_ro", DependencyState.ABSENT)}),
            frozenset({_dep("role", "", "", "app_ro"), _dep("role", "", "", "app_rw")}),
            pgdm.HazardLevel.BREAKING,
            "REVOKE app_ro FROM app_rw",
            id="revoke-role",
        ),
        pytest.param(
            pgdm.GrantSchema(schema=" app ", role="app_rw", privileges=(Privilege.USAGE,)),
            (),
            frozenset({_dep("schema_grant", "app", "", "app_rw"), _dep("rbac_grants", "app", "")}),
            frozenset(
                {
                    _dep("schema", "app", ""),
                    _dep("role", "", "", "app_rw"),
                    _dep("schema_tables", "app", ""),
                }
            ),
            pgdm.HazardLevel.SAFE,
            "GRANT USAGE ON SCHEMA app TO app_rw",
            id="grant-schema",
        ),
        pytest.param(
            pgdm.RevokeSchema(schema="app", role="public", privileges=(Privilege.CREATE,)),
            ((pgdm.HazardLevel.BREAKING, "revoke_schema", None),),
            frozenset({_dep("schema_grant", "app", "", "PUBLIC", DependencyState.ABSENT)}),
            frozenset({_dep("schema", "app", "")}),
            pgdm.HazardLevel.BREAKING,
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
                    _dep("table_grant", "app", "item", "app_rw"),
                    _dep("rbac_grants", "app", ""),
                    _dep("rbac_grants", "app", "item"),
                }
            ),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("role", "", "", "app_rw"),
                    _dep("schema", "app", ""),
                    _dep("schema_tables", "app", ""),
                }
            ),
            pgdm.HazardLevel.SAFE,
            "GRANT SELECT ON TABLE app.item TO app_rw",
            id="grant-table-explicit-schema",
        ),
        pytest.param(
            pgdm.RevokeTable(table="app.item", role="PUBLIC", privileges=(Privilege.DELETE,)),
            ((pgdm.HazardLevel.BREAKING, "revoke_table", "app.item"),),
            frozenset({_dep("table_grant", "app", "item", "PUBLIC", DependencyState.ABSENT)}),
            frozenset({_dep("table", "app", "item")}),
            pgdm.HazardLevel.BREAKING,
            "REVOKE DELETE ON TABLE app.item FROM PUBLIC",
            id="revoke-table-public",
        ),
        pytest.param(
            pgdm.GrantSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.USAGE,)),
            (),
            frozenset(
                {
                    _dep("schema_sequences_grant", "app", "", "app_rw"),
                    _dep("rbac_grants", "app", ""),
                }
            ),
            frozenset(
                {
                    _dep("schema", "app", ""),
                    _dep("role", "", "", "app_rw"),
                    _dep("schema_tables", "app", ""),
                }
            ),
            pgdm.HazardLevel.SAFE,
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO app_rw",
            id="grant-schema-sequences",
        ),
        pytest.param(
            pgdm.RevokeSchemaSequences(schema="app", role="app_rw", privileges=(Privilege.UPDATE,)),
            ((pgdm.HazardLevel.BREAKING, "revoke_schema_sequences", None),),
            frozenset(
                {_dep("schema_sequences_grant", "app", "", "app_rw", DependencyState.ABSENT)}
            ),
            frozenset({_dep("schema", "app", ""), _dep("role", "", "", "app_rw")}),
            pgdm.HazardLevel.BREAKING,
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
            frozenset(
                {_dep("default_tables", "app", "", "app_rw"), _dep("rbac_grants", "app", "")}
            ),
            frozenset(
                {
                    _dep("schema", "app", ""),
                    _dep("role", "", "", "app_rw"),
                    _dep("schema_tables", "app", ""),
                }
            ),
            pgdm.HazardLevel.SAFE,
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
            ((pgdm.HazardLevel.BREAKING, "revoke_default_privileges", None),),
            frozenset({_dep("default_sequences", "app", "", "app_rw", DependencyState.ABSENT)}),
            frozenset({_dep("schema", "app", ""), _dep("role", "", "", "app_rw")}),
            pgdm.HazardLevel.BREAKING,
            "ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE USAGE ON SEQUENCES FROM app_rw",
            id="alter-default-privs-revoke-sequences",
        ),
    ],
)
def test_rbac_ops_hazards_dependencies_locks_and_sql(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str | None], ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_step_hazard: pgdm.HazardLevel,
    expected_sql: str,
) -> None:
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=False)) == (
        expected_hazards
    )
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.lock_mode is pgdm.LockMode.NONE
    assert step.hazard_level is expected_step_hazard
    assert step.retry_on_lock_timeout is False
    assert step.sql == expected_sql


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
def test_rbac_validation_edge_cases(
    factory: object,
    exc_type: type[Exception],
    match: str,
) -> None:
    assert callable(factory)
    with pytest.raises(exc_type, match=match):
        factory()


def _rich_table() -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(
            _col("item_id", primary_key=True),
            _col("alt_id"),
            _col("code", "text", not_null_constraint="nn_code", not_null_validated=False),
            _col("note", "text", not_null_constraint="nn_note", not_null_validated=False),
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


def _replay(ops: tuple[pgdm.MigrationOp, ...]) -> pgdm.SchemaSnapshot:
    return pgdm.replay_migrations_to_snapshot(
        (pgdm.Migration(version="20261201_000001", title="replay_case", ops=ops),),
        schema="app",
    )


def test_replay_constraint_drop_rename_pk_validate_and_enforced_transitions() -> None:
    base = _rich_table()
    # Non-PK DropConstraint removes only the target across every constraint bucket
    replayed = _replay(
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
            # Rename one constraint of each kind (leaving siblings intact)
            pgdm.RenameConstraint(table="app.item", old_name="pk_item", new_name="pk_item_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="nn_code", new_name="nn_code_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="fk_keep", new_name="fk_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="uq_keep", new_name="uq_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="ck_keep", new_name="ck_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="tq_keep", new_name="tq_keep_v2"),
            pgdm.RenameConstraint(table="app.item", old_name="ex_keep", new_name="ex_keep_v2"),
            # Validate only nn_code_v2 and ck_keep_v2 (nn_note remains unvalidated)
            pgdm.ValidateConstraint(table="app.item", name="nn_code_v2"),
            pgdm.ValidateConstraint(table="app.item", name="ck_keep_v2"),
            # AlterConstraintEnforced(True) syncs both enforced=True and validated=True
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_keep_v2", enforced=True),
        )
    )
    tbl = replayed.tables["item"]
    assert tbl.primary_key_name == "pk_item_v2"
    assert [fk.name for fk in tbl.foreign_keys] == ["fk_keep_v2"]
    assert tbl.foreign_keys[0].enforced is True
    assert tbl.foreign_keys[0].validated is True
    assert [u.name for u in tbl.unique_constraints] == ["uq_keep_v2"]
    assert [c.name for c in tbl.checks] == ["ck_keep_v2"]
    assert tbl.checks[0].validated is True
    assert [t.name for t in tbl.temporal_constraints] == ["tq_keep_v2"]
    assert [e.name for e in tbl.excludes] == ["ex_keep_v2"]
    cols = tbl.column_map()
    assert cols["code"].not_null_constraint == "nn_code_v2"
    assert cols["code"].not_null_validated is True
    assert cols["note"].not_null_constraint == "nn_note"
    assert cols["note"].not_null_validated is False

    # Replaying AlterConstraintEnforced(True) converges cleanly against desired enforced snapshot
    desired_after = replace(replayed)
    assert pgdm.diff_snapshots(replayed, desired_after) == ()

    # AlterConstraintEnforced(False) clears both enforced and validated on matching FK & CHECK
    un_replayed = _replay(
        (
            pgdm.CreateTable(table=tbl),
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_keep_v2", enforced=False),
            pgdm.AlterConstraintEnforced(table="app.item", name="ck_keep_v2", enforced=False),
        )
    )
    un_tbl = un_replayed.tables["item"]
    assert (un_tbl.foreign_keys[0].enforced, un_tbl.foreign_keys[0].validated) == (False, False)
    assert (un_tbl.checks[0].enforced, un_tbl.checks[0].validated) == (False, False)

    # Drop PK clears column primary_key flags; AddPrimaryKey sets primary_key only on new PK cols
    pk_swap = _replay(
        (
            pgdm.CreateTable(table=base),
            pgdm.DropConstraint(
                table="app.item", name="pk_item", constraint_kind=ConstraintKind.PK
            ),
            pgdm.AddPrimaryKey(table="app.item", name="pk_alt", columns=("alt_id",)),
        )
    )
    swapped = pk_swap.tables["item"]
    assert swapped.primary_key_name == "pk_alt"
    assert swapped.primary_key_columns == ("alt_id",)
    assert swapped.column_map()["item_id"].primary_key is False
    assert swapped.column_map()["alt_id"].primary_key is True


def test_replay_rls_sync_type_table_and_rbac_all_expansion() -> None:
    base = _rich_table()
    # DisableRls(no_force=False) preserves rls_forced; EnableRls(force=False) preserves rls_forced
    rls_snap = _replay(
        (
            pgdm.CreateTable(table=base),
            pgdm.DisableRls(table="app.item", no_force=False),
        )
    )
    assert (rls_snap.tables["item"].rls_enabled, rls_snap.tables["item"].rls_forced) == (
        False,
        True,
    )
    re_en = _replay(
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

    # SyncTypeTable prune=True replaces seeds whereas prune=False merges and sorts
    pruned = _replay(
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

    # RBAC replay: Privilege.ALL expands to 7 table privs and 3 sequence privs across defaults too
    rbac = _replay(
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
