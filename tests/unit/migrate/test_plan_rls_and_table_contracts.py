"""Table-driven mutation-hardening contracts for RLS and table migration ops."""

import pytest

import pgdorm.migrate as pgdm
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import DependencyState

pytestmark = pytest.mark.unit


def _dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def _col(name: str, pg_type: str = "bigint", *, primary_key: bool = False) -> pgdm.ColumnSnapshot:
    return pgdm.ColumnSnapshot(
        name=name, pg_type=pg_type, nullable=not primary_key, primary_key=primary_key
    )


def _base_tbl(name: str = "item", *, schema: str = "app") -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name=name,
        schema=schema,
        columns=(_col(f"{name}_id", primary_key=True), _col("code", "text")),
        primary_key_columns=(f"{name}_id",),
    )


@pytest.mark.parametrize(
    ("op", "expected_hazards", "expected_provides", "expected_requires", "expected_steps"),
    [
        pytest.param(
            pgdm.EnableRls(table="app.item", force=False),
            (),
            frozenset({_dep("rls", "app", "item")}),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("rbac_grants", "app", ""),
                    _dep("rbac_grants", "app", "item"),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    "ENABLE ROW LEVEL SECURITY",
                ),
            ),
            id="enable-rls-unforced",
        ),
        pytest.param(
            pgdm.EnableRls(table="app.item", force=True),
            (),
            frozenset({_dep("rls", "app", "item"), _dep("rls_force", "app", "item")}),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("rbac_grants", "app", ""),
                    _dep("rbac_grants", "app", "item"),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    "ENABLE ROW LEVEL SECURITY",
                ),
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    "FORCE ROW LEVEL SECURITY",
                ),
            ),
            id="enable-rls-forced",
        ),
        pytest.param(
            pgdm.ForceRls(table="app.item", force=True),
            (),
            frozenset({_dep("rls_force", "app", "item")}),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("rls", "app", "item"),
                    _dep("rbac_grants", "app", ""),
                    _dep("rbac_grants", "app", "item"),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    "FORCE ROW LEVEL SECURITY",
                ),
            ),
            id="force-rls-true",
        ),
        pytest.param(
            pgdm.ForceRls(table="app.item", force=False),
            ((pgdm.HazardLevel.BREAKING, "no_force_rls", "app.item"),),
            frozenset({_dep("rls_force", "app", "item", state=DependencyState.ABSENT)}),
            frozenset({_dep("table", "app", "item")}),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    "NO FORCE ROW LEVEL SECURITY",
                ),
            ),
            id="force-rls-false",
        ),
        pytest.param(
            pgdm.DisableRls(table="app.item", no_force=True),
            ((pgdm.HazardLevel.BREAKING, "disable_rls", "app.item"),),
            frozenset(
                {
                    _dep("rls", "app", "item", state=DependencyState.ABSENT),
                    _dep("rls_force", "app", "item", state=DependencyState.ABSENT),
                }
            ),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("policy", "app", "item", state=DependencyState.ABSENT),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    "NO FORCE ROW LEVEL SECURITY",
                ),
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    "DISABLE ROW LEVEL SECURITY",
                ),
            ),
            id="disable-rls-with-no-force",
        ),
        pytest.param(
            pgdm.DisableRls(table="app.item", no_force=False),
            ((pgdm.HazardLevel.BREAKING, "disable_rls", "app.item"),),
            frozenset({_dep("rls", "app", "item", state=DependencyState.ABSENT)}),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("policy", "app", "item", state=DependencyState.ABSENT),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    "DISABLE ROW LEVEL SECURITY",
                ),
            ),
            id="disable-rls-keep-force",
        ),
        pytest.param(
            pgdm.DropPolicy(table="app.item", name="p_read", if_exists=True),
            ((pgdm.HazardLevel.BREAKING, "drop_policy", "app.item"),),
            frozenset(
                {
                    _dep("policy", "app", "item", "p_read", DependencyState.ABSENT),
                    _dep("policy", "app", "item", state=DependencyState.ABSENT),
                }
            ),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("rbac_grants", "app", ""),
                    _dep("rbac_grants", "app", "item"),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    "DROP POLICY IF EXISTS p_read ON app.item",
                ),
            ),
            id="drop-policy-if-exists",
        ),
        pytest.param(
            pgdm.DropPolicy(table="app.item", name="p_read", if_exists=False),
            ((pgdm.HazardLevel.BREAKING, "drop_policy", "app.item"),),
            frozenset(
                {
                    _dep("policy", "app", "item", "p_read", DependencyState.ABSENT),
                    _dep("policy", "app", "item", state=DependencyState.ABSENT),
                }
            ),
            frozenset(
                {
                    _dep("table", "app", "item"),
                    _dep("rbac_grants", "app", ""),
                    _dep("rbac_grants", "app", "item"),
                }
            ),
            (
                (
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    "DROP POLICY p_read ON app.item",
                ),
            ),
            id="drop-policy-strict",
        ),
    ],
)
def test_rls_ops_hazards_dependencies_and_steps(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str], ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_steps: tuple[tuple[pgdm.LockMode, pgdm.HazardLevel, bool, str], ...],
) -> None:
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=False)) == (
        expected_hazards
    )
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == len(expected_steps)
    for step, (lock, h_lvl, retry, sql_frag) in zip(plan.steps, expected_steps, strict=True):
        assert step.lock_mode is lock
        assert step.hazard_level is h_lvl
        assert step.retry_on_lock_timeout is retry
        assert step.sql is not None
        assert sql_frag in step.sql


@pytest.mark.parametrize(
    (
        "op",
        "expected_hazards",
        "expected_provides",
        "expected_requires",
        "expected_step",
    ),
    [
        pytest.param(
            pgdm.CreateSchema(schema="billing", if_not_exists=False),
            (),
            frozenset({_dep("schema", "billing", "")}),
            frozenset({_dep("cluster_roles", "", "")}),
            (pgdm.LockMode.NONE, pgdm.HazardLevel.SAFE, True, False, "CREATE SCHEMA billing"),
            id="create-schema-strict",
        ),
        pytest.param(
            pgdm.DropSchema(schema="billing", if_exists=False, cascade=True),
            ((pgdm.HazardLevel.DESTRUCTIVE, "drop_schema", None),),
            frozenset(),
            frozenset(),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.DESTRUCTIVE,
                True,
                True,
                "DROP SCHEMA billing CASCADE",
            ),
            id="drop-schema-cascade",
        ),
        pytest.param(
            pgdm.DropTable(table="item", schema="app", cascade=True),
            ((pgdm.HazardLevel.DESTRUCTIVE, "drop_table", "item"),),
            frozenset({_dep("table", "app", "item", state=DependencyState.ABSENT)}),
            frozenset({_dep("incoming_fk", "app", "item", state=DependencyState.ABSENT)}),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.DESTRUCTIVE,
                True,
                True,
                "DROP TABLE IF EXISTS app.item CASCADE",
            ),
            id="drop-table-cascade",
        ),
        pytest.param(
            pgdm.RenameTable(old_name="old_item", new_name="new_item", schema="app"),
            ((pgdm.HazardLevel.BREAKING, "rename_table", "old_item"),),
            frozenset({_dep("table", "app", "new_item")}),
            frozenset({_dep("schema", "app", ""), _dep("table", "app", "old_item")}),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.BREAKING,
                True,
                True,
                "ALTER TABLE app.old_item\n  RENAME TO new_item",
            ),
            id="rename-table",
        ),
        pytest.param(
            pgdm.RenameConstraint(table="app.item", old_name="ck_a", new_name="ck_b"),
            (),
            frozenset(
                {
                    _dep("constraint", "app", "item", "ck_a", DependencyState.ABSENT),
                    _dep("constraint", "app", "item", "ck_b"),
                }
            ),
            frozenset({_dep("table", "app", "item")}),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.LOCK_SENSITIVE,
                True,
                True,
                "ALTER TABLE app.item\n  RENAME CONSTRAINT ck_a TO ck_b",
            ),
            id="rename-constraint",
        ),
        pytest.param(
            pgdm.RenameIndex(table="app.item", old_name="ix_a", new_name="ix_b"),
            (),
            frozenset(
                {
                    _dep("index", "app", "item", "ix_a", DependencyState.ABSENT),
                    _dep("index", "app", "item", "ix_b"),
                }
            ),
            frozenset({_dep("table", "app", "item")}),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.LOCK_SENSITIVE,
                True,
                True,
                "ALTER INDEX app.ix_a\n  RENAME TO ix_b",
            ),
            id="rename-index",
        ),
        pytest.param(
            pgdm.RenameColumn(table="item", schema="app", old_name="old_c", new_name="new_c"),
            ((pgdm.HazardLevel.BREAKING, "rename_column", "item"),),
            frozenset({_dep("col", "app", "item", "new_c")}),
            frozenset({_dep("table", "app", "item"), _dep("col", "app", "item", "old_c")}),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.BREAKING,
                True,
                True,
                "ALTER TABLE app.item\n  RENAME COLUMN old_c TO new_c",
            ),
            id="rename-column",
        ),
        pytest.param(
            pgdm.RepackTable(table="app.item", concurrently=True, using_index="ix_a", analyze=True),
            (),
            frozenset(),
            frozenset(),
            (
                pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                pgdm.HazardLevel.SAFE,
                False,
                False,
                "REPACK (CONCURRENTLY, ANALYZE) app.item USING INDEX ix_a",
            ),
            id="repack-concurrently",
        ),
        pytest.param(
            pgdm.RepackTable(table="app.item", concurrently=False),
            (),
            frozenset(),
            frozenset(),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.LOCK_SENSITIVE,
                False,
                False,
                "REPACK app.item",
            ),
            id="repack-blocking",
        ),
    ],
)
def test_table_ops_hazards_dependencies_and_steps(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str | None], ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_step: tuple[pgdm.LockMode, pgdm.HazardLevel, bool, bool, str],
) -> None:
    expected_lock, expected_step_hazard, expected_transactional, expected_retry, sql_frag = (
        expected_step
    )
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=False)) == (
        expected_hazards
    )
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.lock_mode is expected_lock
    assert step.hazard_level is expected_step_hazard
    assert step.transactional is expected_transactional
    assert step.retry_on_lock_timeout is expected_retry
    assert step.sql is not None
    assert sql_frag in step.sql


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
        columns=(_col("child_id", primary_key=True), _col("parent_id"), _col("code", "text")),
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
    assert pgdm.CreateTable(table=_base_tbl("bare", schema="")).target_table == "bare"
    assert op.provides("app") == frozenset(
        {
            _dep("table", "app", "child"),
            _dep("schema_tables", "app", ""),
            _dep("all_tables", "", ""),
            _dep("col", "app", "child", "child_id"),
            _dep("col", "app", "child", "parent_id"),
            _dep("col", "app", "child", "code"),
            _dep("unique", "app", "child", "child_id"),
            _dep("unique", "app", "child", "code"),
            _dep("unique", "app", "child", "code,span"),
        }
    )
    assert op.requires("app", known_cols_by_table={}) == frozenset(
        {
            _dep("extensions", "", ""),
            _dep("schema", "app", ""),
            _dep("table", "app", "child", state=DependencyState.ABSENT),
            _dep("table", "core", "parent"),
            _dep("col", "core", "parent", "parent_id"),
            _dep("unique", "core", "parent", "parent_id"),
        }
    )
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 2
    assert all(
        s.lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE
        and s.hazard_level is pgdm.HazardLevel.SAFE
        and s.retry_on_lock_timeout is False
        for s in plan.steps
    )
    assert plan.steps[0].sql is not None
    assert "fk_deferred" not in plan.steps[0].sql
    assert "fk_item_parent" in plan.steps[0].sql

    long_t = "t" * 64
    assert [
        (h.level, h.code, h.table)
        for h in pgdm.CreateTable(table=_base_tbl(long_t, schema="app")).hazards(is_new_table=True)
    ] == [(pgdm.HazardLevel.BREAKING, "identifier_too_long", long_t)]
    assert [
        (h.level, h.code, h.table)
        for h in pgdm.RenameTable(old_name="a", new_name=long_t).hazards(is_new_table=False)
    ] == [
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "a"),
        (pgdm.HazardLevel.BREAKING, "rename_table", "a"),
    ]
    assert [
        (h.level, h.code, h.table)
        for h in pgdm.RenameColumn(table="app.a", old_name="x", new_name=long_t).hazards(
            is_new_table=False
        )
    ] == [
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.a"),
        (pgdm.HazardLevel.BREAKING, "rename_column", "app.a"),
    ]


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
            pgdm.RenameTable(old_name="item", new_name="item_v2"),
            "item",
            id="rename-table-bare",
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
                    name="fk_x",
                    columns=("p_id",),
                    ref_table="p",
                    ref_columns=("p_id",),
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
def test_explicit_schema_qualifies_target_table(
    op: pgdm.MigrationOp,
    expected_target: str,
) -> None:
    assert hasattr(op, "target_table")
    assert op.target_table == expected_target


def test_multischema_drop_table_drift_preserves_schema_prefix() -> None:
    rec = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={
            "core.item": _base_tbl("item", schema="core"),
            "desk.item": _base_tbl("item", schema="desk"),
        },
    )
    live = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={"core.item": _base_tbl("item", schema="core")},
    )
    drift = pgdm.detect_drift(rec, live)
    assert [(it.kind, it.table) for it in drift.items] == [("drop_table", "desk.item")]


def test_rename_table_and_column_dependency_ordering_and_chains() -> None:
    t_a = _base_tbl("a", schema="app")
    # CreateSchema -> CreateTable -> RenameTable -> chained RenameTable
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

    # CreateTable -> AddColumn -> RenameColumn -> chained RenameColumn
    ordered_cols = pgdm.order_ops_by_dependencies(
        (
            pgdm.RenameColumn(table="a", schema="app", old_name="y", new_name="z"),
            pgdm.RenameColumn(table="a", schema="app", old_name="x", new_name="y"),
            pgdm.AddColumn(table="app.a", column=_col("x", "text")),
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

    # RenameTable -> RenameColumn on the renamed table
    ordered_combo = pgdm.order_ops_by_dependencies(
        (
            pgdm.RenameColumn(table="b", schema="app", old_name="code", new_name="slug"),
            pgdm.RenameTable(old_name="a", new_name="b", schema="app"),
            pgdm.CreateTable(table=t_a),
        ),
        schema="app",
    )
    assert [op.op_kind for op in ordered_combo] == [
        "create_table",
        "rename_table",
        "rename_column",
    ]
