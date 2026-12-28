"""Table-driven mutation-hardening contracts for RLS and table migration ops."""

import pytest

import pgdorm.migrate as pgdm
from pgdorm.migrate._plan import OperationDependency
from tests.test_support.plan_builders import (
    AE,
    BRK,
    DEST,
    NONE,
    SAFE,
    SENS,
    SUE,
    HazardSpec,
    StepSpec,
    absent,
    assert_steps,
    base_tbl,
    col,
    dep,
    hz_tuples,
    step,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("op", "expected_hazards", "expected_provides", "expected_requires", "expected_steps"),
    [
        pytest.param(
            pgdm.EnableRls(table="app.item", force=False),
            (),
            frozenset({dep("rls", "app", "item")}),
            frozenset(
                {
                    dep("table", "app", "item"),
                    dep("rbac_grants", "app", ""),
                    dep("rbac_grants", "app", "item"),
                }
            ),
            (step(AE, SENS, "ENABLE ROW LEVEL SECURITY", retry=True),),
            id="enable-rls-unforced",
        ),
        pytest.param(
            pgdm.EnableRls(table="app.item", force=True),
            (),
            frozenset({dep("rls", "app", "item"), dep("rls_force", "app", "item")}),
            frozenset(
                {
                    dep("table", "app", "item"),
                    dep("rbac_grants", "app", ""),
                    dep("rbac_grants", "app", "item"),
                }
            ),
            (
                step(AE, SENS, "ENABLE ROW LEVEL SECURITY", retry=True),
                step(AE, SENS, "FORCE ROW LEVEL SECURITY", retry=True),
            ),
            id="enable-rls-forced",
        ),
        pytest.param(
            pgdm.ForceRls(table="app.item", force=True),
            (),
            frozenset({dep("rls_force", "app", "item")}),
            frozenset(
                {
                    dep("table", "app", "item"),
                    dep("rls", "app", "item"),
                    dep("rbac_grants", "app", ""),
                    dep("rbac_grants", "app", "item"),
                }
            ),
            (step(AE, SENS, "FORCE ROW LEVEL SECURITY", retry=True),),
            id="force-rls-true",
        ),
        pytest.param(
            pgdm.ForceRls(table="app.item", force=False),
            ((BRK, "no_force_rls", "app.item"),),
            frozenset({absent("rls_force", "app", "item")}),
            frozenset({dep("table", "app", "item")}),
            (step(AE, BRK, "NO FORCE ROW LEVEL SECURITY", retry=True),),
            id="force-rls-false",
        ),
        pytest.param(
            pgdm.DisableRls(table="app.item", no_force=True),
            ((BRK, "disable_rls", "app.item"),),
            frozenset({absent("rls", "app", "item"), absent("rls_force", "app", "item")}),
            frozenset({dep("table", "app", "item"), absent("policy", "app", "item")}),
            (
                step(AE, BRK, "NO FORCE ROW LEVEL SECURITY", retry=True),
                step(AE, BRK, "DISABLE ROW LEVEL SECURITY", retry=True),
            ),
            id="disable-rls-with-no-force",
        ),
        pytest.param(
            pgdm.DisableRls(table="app.item", no_force=False),
            ((BRK, "disable_rls", "app.item"),),
            frozenset({absent("rls", "app", "item")}),
            frozenset({dep("table", "app", "item"), absent("policy", "app", "item")}),
            (step(AE, BRK, "DISABLE ROW LEVEL SECURITY", retry=True),),
            id="disable-rls-keep-force",
        ),
        pytest.param(
            pgdm.DropPolicy(table="app.item", name="p_read", if_exists=True),
            ((BRK, "drop_policy", "app.item"),),
            frozenset({absent("policy", "app", "item", "p_read"), absent("policy", "app", "item")}),
            frozenset(
                {
                    dep("table", "app", "item"),
                    dep("rbac_grants", "app", ""),
                    dep("rbac_grants", "app", "item"),
                }
            ),
            (step(AE, BRK, "DROP POLICY IF EXISTS p_read ON app.item", retry=True),),
            id="drop-policy-if-exists",
        ),
        pytest.param(
            pgdm.DropPolicy(table="app.item", name="p_read", if_exists=False),
            ((BRK, "drop_policy", "app.item"),),
            frozenset({absent("policy", "app", "item", "p_read"), absent("policy", "app", "item")}),
            frozenset(
                {
                    dep("table", "app", "item"),
                    dep("rbac_grants", "app", ""),
                    dep("rbac_grants", "app", "item"),
                }
            ),
            (step(AE, BRK, "DROP POLICY p_read ON app.item", retry=True),),
            id="drop-policy-strict",
        ),
    ],
)
def test_rls_ops_hazards_dependencies_and_steps(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[HazardSpec, ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_steps: tuple[StepSpec, ...],
) -> None:
    assert hz_tuples(op) == expected_hazards
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    assert_steps(pgdm.compile_plan((op,), schema="app").steps, expected_steps)


@pytest.mark.parametrize(
    ("op", "expected_hazards", "expected_provides", "expected_requires", "expected_step"),
    [
        pytest.param(
            pgdm.CreateSchema(schema="billing", if_not_exists=False),
            (),
            frozenset({dep("schema", "billing", "")}),
            frozenset({dep("cluster_roles", "", "")}),
            step(NONE, SAFE, "CREATE SCHEMA billing", tx=True),
            id="create-schema-strict",
        ),
        pytest.param(
            pgdm.DropSchema(schema="billing", if_exists=False, cascade=True),
            ((DEST, "drop_schema", None),),
            frozenset(),
            frozenset(),
            step(AE, DEST, "DROP SCHEMA billing CASCADE", retry=True, tx=True),
            id="drop-schema-cascade",
        ),
        pytest.param(
            pgdm.DropTable(table="item", schema="app", cascade=True),
            ((DEST, "drop_table", "item"),),
            frozenset({absent("table", "app", "item")}),
            frozenset({absent("incoming_fk", "app", "item")}),
            step(AE, DEST, "DROP TABLE IF EXISTS app.item CASCADE", retry=True, tx=True),
            id="drop-table-cascade",
        ),
        pytest.param(
            pgdm.RenameTable(old_name="old_item", new_name="new_item", schema="app"),
            ((BRK, "rename_table", "old_item"),),
            frozenset({dep("table", "app", "new_item")}),
            frozenset({dep("schema", "app", ""), dep("table", "app", "old_item")}),
            step(AE, BRK, "ALTER TABLE app.old_item\n  RENAME TO new_item", retry=True, tx=True),
            id="rename-table",
        ),
        pytest.param(
            pgdm.RenameConstraint(table="app.item", old_name="ck_a", new_name="ck_b"),
            (),
            frozenset(
                {
                    absent("constraint", "app", "item", "ck_a"),
                    dep("constraint", "app", "item", "ck_b"),
                }
            ),
            frozenset({dep("table", "app", "item")}),
            step(
                AE,
                SENS,
                "ALTER TABLE app.item\n  RENAME CONSTRAINT ck_a TO ck_b",
                retry=True,
                tx=True,
            ),
            id="rename-constraint",
        ),
        pytest.param(
            pgdm.RenameIndex(table="app.item", old_name="ix_a", new_name="ix_b"),
            (),
            frozenset(
                {absent("index", "app", "item", "ix_a"), dep("index", "app", "item", "ix_b")}
            ),
            frozenset({dep("table", "app", "item")}),
            step(AE, SENS, "ALTER INDEX app.ix_a\n  RENAME TO ix_b", retry=True, tx=True),
            id="rename-index",
        ),
        pytest.param(
            pgdm.RenameColumn(table="item", schema="app", old_name="old_c", new_name="new_c"),
            ((BRK, "rename_column", "item"),),
            frozenset({dep("col", "app", "item", "new_c")}),
            frozenset({dep("table", "app", "item"), dep("col", "app", "item", "old_c")}),
            step(
                AE, BRK, "ALTER TABLE app.item\n  RENAME COLUMN old_c TO new_c", retry=True, tx=True
            ),
            id="rename-column",
        ),
        pytest.param(
            pgdm.RepackTable(table="app.item", concurrently=True, using_index="ix_a", analyze=True),
            (),
            frozenset(),
            frozenset(),
            step(SUE, SAFE, "REPACK (CONCURRENTLY, ANALYZE) app.item USING INDEX ix_a", tx=False),
            id="repack-concurrently",
        ),
        pytest.param(
            pgdm.RepackTable(table="app.item", concurrently=False),
            (),
            frozenset(),
            frozenset(),
            step(AE, SENS, "REPACK app.item", tx=False),
            id="repack-blocking",
        ),
    ],
)
def test_table_ops_hazards_dependencies_and_steps(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[HazardSpec, ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_step: StepSpec,
) -> None:
    assert hz_tuples(op) == expected_hazards
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    assert_steps(pgdm.compile_plan((op,), schema="app").steps, (expected_step,))


def test_create_table_target_provides_requires_and_long_ident_hazards() -> None:
    fk_parent = pgdm.FkSnapshot(
        name="fk_item_parent",
        columns=("parent_id",),
        ref_schema="core",
        ref_table="parent",
        ref_columns=("parent_id",),
    )
    tq = pgdm.TemporalSnapshot(
        name="tq_item_span", columns=("code",), range_column="span", is_primary_key=False
    )
    tbl = pgdm.TableSnapshot(
        name="child",
        schema="app",
        columns=(col("child_id", primary_key=True), col("parent_id"), col("code", "text")),
        primary_key_columns=("child_id",),
        unique_constraints=(pgdm.UniqueSnapshot(name="uq_child_code", columns=("code",)),),
        temporal_constraints=(tq,),
        foreign_keys=(
            fk_parent,
            pgdm.FkSnapshot(
                name="fk_deferred",
                columns=("parent_id",),
                ref_schema="core",
                ref_table="other",
                ref_columns=("other_id",),
            ),
            pgdm.FkSnapshot(
                name="fk_self",
                columns=("parent_id",),
                ref_schema="app",
                ref_table="child",
                ref_columns=("child_id",),
            ),
        ),
        indexes=(pgdm.IndexSnapshot(name="ix_child_code", columns=("code",)),),
    )
    op = pgdm.CreateTable(table=tbl, defer_fks=("fk_deferred",))
    assert op.target_table == "app.child"
    assert pgdm.CreateTable(table=base_tbl("bare", schema="")).target_table == "bare"
    assert op.provides("app") == frozenset(
        {
            dep("table", "app", "child"),
            dep("schema_tables", "app", ""),
            dep("all_tables", "", ""),
            dep("col", "app", "child", "child_id"),
            dep("col", "app", "child", "parent_id"),
            dep("col", "app", "child", "code"),
            dep("unique", "app", "child", "child_id"),
            dep("unique", "app", "child", "code"),
            dep("unique", "app", "child", "code,span"),
        }
    )
    assert op.requires("app", known_cols_by_table={}) == frozenset(
        {
            dep("extensions", "", ""),
            dep("schema", "app", ""),
            absent("table", "app", "child"),
            dep("table", "core", "parent"),
            dep("col", "core", "parent", "parent_id"),
            dep("unique", "core", "parent", "parent_id"),
        }
    )
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 2
    assert all(
        s.lock_mode is AE and s.hazard_level is SAFE and not s.retry_on_lock_timeout
        for s in plan.steps
    )
    assert plan.steps[0].sql is not None
    assert "fk_deferred" not in plan.steps[0].sql
    assert "fk_item_parent" in plan.steps[0].sql

    long_t = "t" * 64
    assert hz_tuples(pgdm.CreateTable(table=base_tbl(long_t, schema="app")), is_new_table=True) == (
        (BRK, "identifier_too_long", long_t),
    )
    assert hz_tuples(pgdm.RenameTable(old_name="a", new_name=long_t)) == (
        (BRK, "identifier_too_long", "a"),
        (BRK, "rename_table", "a"),
    )
    assert hz_tuples(pgdm.RenameColumn(table="app.a", old_name="x", new_name=long_t)) == (
        (BRK, "identifier_too_long", "app.a"),
        (BRK, "rename_column", "app.a"),
    )


@pytest.mark.parametrize(
    ("op", "expected_target"),
    [
        pytest.param(pgdm.DropTable(table="item", schema="desk"), "desk.item", id="drop-table"),
        pytest.param(pgdm.DropTable(table="item"), "item", id="drop-table-bare"),
        pytest.param(
            pgdm.RenameTable(old_name="item", new_name="item_v2", schema="desk"),
            "desk.item",
            id="rename-table-schema",
        ),
        pytest.param(
            pgdm.RenameTable(old_name="item", new_name="item_v2"), "item", id="rename-table-bare"
        ),
        pytest.param(
            pgdm.RenameColumn(table="item", schema="desk", old_name="a", new_name="b"),
            "desk.item",
            id="rename-column",
        ),
        pytest.param(
            pgdm.AddForeignKey(
                table="item",
                schema="desk",
                fk=pgdm.FkSnapshot(
                    name="fk_x", columns=("p_id",), ref_table="p", ref_columns=("p_id",)
                ),
            ),
            "desk.item",
            id="add-fk",
        ),
        pytest.param(
            pgdm.DropConstraint(table="item", schema="desk", name="ck_x"),
            "desk.item",
            id="drop-constraint",
        ),
        pytest.param(
            pgdm.GrantTable(table="item", schema="desk", role="app_rw", privileges=("SELECT",)),
            "desk.item",
            id="grant-table",
        ),
        pytest.param(
            pgdm.RevokeTable(table="item", schema="desk", role="app_rw", privileges=("SELECT",)),
            "desk.item",
            id="revoke-table",
        ),
    ],
)
def test_explicit_schema_qualifies_target_table(op: pgdm.MigrationOp, expected_target: str) -> None:
    assert hasattr(op, "target_table")
    assert op.target_table == expected_target


def test_multischema_drop_table_drift_preserves_schema_prefix() -> None:
    rec = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={
            "core.item": base_tbl("item", schema="core"),
            "desk.item": base_tbl("item", schema="desk"),
        },
    )
    live = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={"core.item": base_tbl("item", schema="core")},
    )
    assert [(it.kind, it.table) for it in pgdm.detect_drift(rec, live).items] == [
        ("drop_table", "desk.item")
    ]


def test_rename_table_and_column_dependency_ordering_and_chains() -> None:
    t_a = base_tbl("a", schema="app")
    ordered_tbls = pgdm.order_ops_by_dependencies(
        (
            pgdm.RenameTable(old_name="b", new_name="c", schema="app"),
            pgdm.RenameTable(old_name="a", new_name="b", schema="app"),
            pgdm.CreateTable(table=t_a),
            pgdm.CreateSchema(schema="app"),
        ),
        schema="app",
    )
    assert [op.op_kind for op in ordered_tbls] == [
        "create_schema",
        "create_table",
        "rename_table",
        "rename_table",
    ]
    assert isinstance(ordered_tbls[2], pgdm.RenameTable)
    assert ordered_tbls[2].old_name == "a"
    assert isinstance(ordered_tbls[3], pgdm.RenameTable)
    assert ordered_tbls[3].old_name == "b"

    ordered_cols = pgdm.order_ops_by_dependencies(
        (
            pgdm.RenameColumn(table="a", schema="app", old_name="y", new_name="z"),
            pgdm.RenameColumn(table="a", schema="app", old_name="x", new_name="y"),
            pgdm.AddColumn(table="app.a", column=col("x", "text")),
            pgdm.CreateTable(table=t_a),
        ),
        schema="app",
    )
    assert [op.op_kind for op in ordered_cols] == [
        "create_table",
        "add_column",
        "rename_column",
        "rename_column",
    ]
    assert isinstance(ordered_cols[2], pgdm.RenameColumn)
    assert ordered_cols[2].old_name == "x"
    assert isinstance(ordered_cols[3], pgdm.RenameColumn)
    assert ordered_cols[3].old_name == "y"

    ordered_combo = pgdm.order_ops_by_dependencies(
        (
            pgdm.RenameColumn(table="b", schema="app", old_name="code", new_name="slug"),
            pgdm.RenameTable(old_name="a", new_name="b", schema="app"),
            pgdm.CreateTable(table=t_a),
        ),
        schema="app",
    )
    assert [op.op_kind for op in ordered_combo] == ["create_table", "rename_table", "rename_column"]
