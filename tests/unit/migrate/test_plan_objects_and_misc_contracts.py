"""Table-driven mutation-hardening contracts for _ops_objects and _ops_misc."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate._catalog import PythonAction, QueryAction
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import CollationProvider, DependencyState, PolicyCmd

pytestmark = pytest.mark.unit


def _dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


async def _noop_migration(tx: pgd.Transaction) -> None:
    del tx


@pytest.mark.parametrize(
    ("pk_pg_type", "seeds", "prune", "expected_seed_ptypes", "expected_prune_ptypes"),
    [
        pytest.param("smallint", (("1", "a"),), False, ("SMALLINT", "TEXT"), None, id="smallint"),
        pytest.param(
            "integer", (("2", "b"),), True, ("INTEGER", "TEXT"), ("INTEGER[]",), id="integer-prune"
        ),
        pytest.param("bigint", (("3", "c"),), False, ("BIGINT", "TEXT"), None, id="bigint"),
        pytest.param(
            "uuid",
            (("11111111-1111-1111-1111-111111111111", "u"),),
            True,
            ("UUID", "TEXT"),
            ("UUID[]",),
            id="uuid-prune",
        ),
        pytest.param("text", (("k", "v"),), False, ("TEXT", "TEXT"), None, id="text"),
        pytest.param(
            "citext", (("k", "v"),), False, ("citext", "TEXT"), None, id="custom-fallback"
        ),
    ],
)
def test_sync_type_table_hazards_deps_wire_types_and_steps(
    pk_pg_type: str,
    seeds: tuple[tuple[str, str], ...],
    prune: bool,
    expected_seed_ptypes: tuple[str, str],
    expected_prune_ptypes: tuple[str, ...] | None,
) -> None:
    op = pgdm.SyncTypeTable(
        table="status_type",
        schema="core",
        pk_column="status_type_id",
        pk_pg_type=pk_pg_type,
        seeds=seeds,
        prune=prune,
    )
    expected_hz = (
        ((pgdm.HazardLevel.DESTRUCTIVE, "prune_type_table_rows", "status_type"),) if prune else ()
    )
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=False)) == expected_hz
    assert op.provides("public") == frozenset({_dep("type_seeds", "core", "status_type")})
    assert op.requires("public", known_cols_by_table={}) == frozenset(
        {_dep("table", "core", "status_type")}
    )

    plan = pgdm.compile_plan((op,), schema="public")
    assert len(plan.steps) == (2 if prune else 1)

    seed_step = plan.steps[0]
    assert isinstance(seed_step.action, QueryAction)
    assert seed_step.op_kind == "sync_type_table"
    assert seed_step.target_table == "status_type"
    assert seed_step.lock_mode is pgdm.LockMode.NONE
    assert seed_step.hazard_level is pgdm.HazardLevel.SAFE
    assert seed_step.sql is not None
    assert "INSERT INTO core.status_type" in seed_step.sql
    assert tuple(seed_step.action.query.param_types) == expected_seed_ptypes

    if prune:
        prune_step = plan.steps[1]
        assert isinstance(prune_step.action, QueryAction)
        assert prune_step.op_kind == "sync_type_table"
        assert prune_step.target_table == "status_type"
        assert prune_step.lock_mode is pgdm.LockMode.NONE
        assert prune_step.hazard_level is pgdm.HazardLevel.DESTRUCTIVE
        assert prune_step.sql is not None
        assert "DELETE FROM core.status_type" in prune_step.sql
        assert tuple(prune_step.action.query.param_types) == expected_prune_ptypes


def test_sync_type_table_empty_seeds_and_diff_immutability() -> None:
    empty_op = pgdm.SyncTypeTable(
        table="core.status_type", pk_column="status_type_id", pk_pg_type="integer", seeds=()
    )
    assert pgdm.compile_plan((empty_op,), schema="core").steps == ()

    def _snap(seeds: tuple[tuple[str, str], ...]) -> pgdm.SchemaSnapshot:
        return pgdm.SchemaSnapshot(
            schema="core",
            tables={
                "status_type": pgdm.TableSnapshot(
                    name="status_type",
                    schema="core",
                    columns=(
                        pgdm.ColumnSnapshot(
                            name="status_type_id", pg_type="integer", primary_key=True
                        ),
                        pgdm.ColumnSnapshot(name="code", pg_type="text"),
                    ),
                    primary_key_columns=("status_type_id",),
                    type_seeds=seeds,
                )
            },
        )

    assert pgdm.diff_snapshots(_snap((("1", "a"),)), _snap(())) == ()
    assert pgdm.diff_snapshots(_snap((("1", "a"),)), _snap((("1", "a"),))) == ()
    add_ops = pgdm.diff_snapshots(_snap((("1", "a"),)), _snap((("1", "a"), ("2", "b"))))
    assert add_ops == (
        pgdm.SyncTypeTable(
            table="status_type",
            pk_column="status_type_id",
            pk_pg_type="integer",
            seeds=(("1", "a"), ("2", "b")),
            prune=False,
        ),
    )
    prune_ops = pgdm.diff_snapshots(_snap((("1", "a"), ("2", "b"))), _snap((("1", "a"),)))
    assert prune_ops == (
        pgdm.SyncTypeTable(
            table="status_type",
            pk_column="status_type_id",
            pk_pg_type="integer",
            seeds=(("1", "a"),),
            prune=True,
        ),
    )
    with pytest.raises(pgd.SchemaLintError, match="immutable"):
        pgdm.diff_snapshots(_snap((("1", "a"),)), _snap((("1", "renamed"),)))


@pytest.mark.parametrize(
    ("atomic", "target_table"),
    [
        pytest.param(True, "app.item", id="atomic-with-target"),
        pytest.param(False, None, id="non-atomic-no-target"),
    ],
)
def test_run_python_compile_step_contracts(atomic: bool, target_table: str | None) -> None:
    op = pgdm.RunPython(
        name="backfill_items", fn=_noop_migration, target_table=target_table, atomic=atomic
    )
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert isinstance(step.action, PythonAction)
    assert step.action.name == "backfill_items"
    assert step.action.fn is _noop_migration
    assert step.action.atomic is atomic
    assert step.op_kind == "run_python"
    assert step.target_table == target_table
    assert step.transactional is atomic
    assert step.separate_tx is atomic
    assert step.lock_mode is pgdm.LockMode.NONE
    assert step.hazard_level is pgdm.HazardLevel.SAFE
    assert step.retry_on_lock_timeout is False
    assert step.sql is None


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
            pgdm.AnalyzeTable(table="app.item"),
            (),
            frozenset(),
            frozenset(),
            (pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE, pgdm.HazardLevel.SAFE, True, "ANALYZE app.item"),
            id="analyze-table",
        ),
        pytest.param(
            pgdm.SetComment(table="item", schema="app", comment="Items table"),
            (),
            frozenset(),
            frozenset({_dep("table", "app", "item")}),
            (
                pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                pgdm.HazardLevel.SAFE,
                True,
                "COMMENT ON TABLE app.item IS 'Items table'",
            ),
            id="set-table-comment",
        ),
        pytest.param(
            pgdm.SetComment(table="item", schema="app", column="code", comment=None),
            (),
            frozenset(),
            frozenset({_dep("table", "app", "item"), _dep("col", "app", "item", "code")}),
            (
                pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                pgdm.HazardLevel.SAFE,
                True,
                "COMMENT ON COLUMN app.item.code IS NULL",
            ),
            id="clear-column-comment",
        ),
        pytest.param(
            pgdm.CreateExtension(name="pg_trgm"),
            (),
            frozenset({_dep("extensions", "", "")}),
            frozenset(),
            (pgdm.LockMode.NONE, pgdm.HazardLevel.SAFE, False, "CREATE EXTENSION IF NOT EXISTS"),
            id="create-extension-default-schema",
        ),
        pytest.param(
            pgdm.CreateExtension(name="btree_gist", schema="ext_sch"),
            (),
            frozenset({_dep("extensions", "", "")}),
            frozenset({_dep("schema", "ext_sch", "")}),
            (pgdm.LockMode.NONE, pgdm.HazardLevel.SAFE, False, "SCHEMA ext_sch"),
            id="create-extension-custom-schema",
        ),
        pytest.param(
            pgdm.CreateCollation(
                name="ci_text",
                locale="und-u-ks-level2",
                provider=CollationProvider.ICU,
                deterministic=False,
                schema="app",
                if_not_exists=False,
            ),
            (),
            frozenset({_dep("collation", "app", "", "ci_text")}),
            frozenset({_dep("schema", "app", "")}),
            (pgdm.LockMode.NONE, pgdm.HazardLevel.SAFE, False, "CREATE COLLATION app.ci_text"),
            id="create-collation-explicit-schema",
        ),
        pytest.param(
            pgdm.CreateCollation(name="c_plain", locale="C", provider=CollationProvider.LIBC),
            (),
            frozenset({_dep("collation", "app", "", "c_plain")}),
            frozenset(),
            (
                pgdm.LockMode.NONE,
                pgdm.HazardLevel.SAFE,
                False,
                "CREATE COLLATION IF NOT EXISTS app.c_plain",
            ),
            id="create-collation-default-schema",
        ),
        pytest.param(
            pgdm.DropCollation(name="ci_text", schema="app", if_exists=False, cascade=True),
            ((pgdm.HazardLevel.DESTRUCTIVE, "drop_collation", None),),
            frozenset(),
            frozenset(),
            (
                pgdm.LockMode.ACCESS_EXCLUSIVE,
                pgdm.HazardLevel.DESTRUCTIVE,
                True,
                "DROP COLLATION app.ci_text CASCADE",
            ),
            id="drop-collation-cascade",
        ),
    ],
)
def test_misc_object_ops_contracts(
    op: pgdm.MigrationOp,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str | None], ...],
    expected_provides: frozenset[OperationDependency],
    expected_requires: frozenset[OperationDependency],
    expected_step: tuple[pgdm.LockMode, pgdm.HazardLevel, bool, str],
) -> None:
    lock, h_lvl, retry, sql_frag = expected_step
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=False)) == (
        expected_hazards
    )
    assert op.provides("app") == expected_provides
    assert op.requires("app", known_cols_by_table={}) == expected_requires
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.lock_mode is lock
    assert step.hazard_level is h_lvl
    assert step.retry_on_lock_timeout is retry
    assert step.sql is not None
    assert sql_frag in step.sql


def test_create_policy_provides_requires_hazards_and_compile_steps() -> None:
    pol_snap = pgdm.PolicySnapshot(
        name="p_upd_rw",
        permissive=False,
        cmd=PolicyCmd.UPDATE,
        roles=("app_rw", "PUBLIC"),
        using_sql="tenant_id > 0",
        with_check_sql="status <> 'locked'",
    )
    op = pgdm.CreatePolicy(table="app.item", policy=pol_snap)
    assert op.provides("app") == frozenset({_dep("policy", "app", "item", "p_upd_rw")})
    expected_req = frozenset(
        {
            _dep("table", "app", "item"),
            _dep("all_tables", "", ""),
            _dep("rls", "app", "item"),
            _dep("rls_force", "app", "item"),
            _dep("rbac_grants", "app", ""),
            _dep("rbac_grants", "app", "item"),
            _dep("policy", "app", "item", "p_upd_rw", DependencyState.ABSENT),
            _dep("role", "", "", "app_rw"),
            _dep("col", "app", "item", "tenant_id"),
            _dep("col", "app", "item", "status"),
        }
    )
    # Lookup works via both qualified key and bare fallback key in known_cols_by_table
    assert (
        op.requires("app", known_cols_by_table={"app.item": {"tenant_id", "status", "other"}})
        == expected_req
    )
    assert op.requires("app", known_cols_by_table={"item": {"tenant_id", "status"}}) == expected_req

    # PUBLIC-only policy emits zero role dependencies
    pub_op = pgdm.CreatePolicy(
        table="app.item",
        policy=pgdm.PolicySnapshot(
            name="p_pub", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"
        ),
    )
    assert all(d.kind != "role" for d in pub_op.requires("app", known_cols_by_table={}))

    # Long policy name emits identifier_too_long BREAKING hazard
    long_name = "p" * 64
    long_op = pgdm.CreatePolicy(
        table="app.item",
        policy=pgdm.PolicySnapshot(name=long_name, cmd=PolicyCmd.SELECT, using_sql="true"),
    )
    assert [(h.level, h.code, h.table) for h in long_op.hazards(is_new_table=False)] == [
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item")
    ]

    # Step locks, hazard, retry, and RESTRICTIVE/UPDATE/USING/WITH CHECK SQL
    plan = pgdm.compile_plan((op,), schema="app")
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE
    assert step.hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE
    assert step.retry_on_lock_timeout is True
    assert step.sql is not None
    assert "AS RESTRICTIVE" in step.sql
    assert "FOR UPDATE" in step.sql
    assert "TO app_rw, PUBLIC" in step.sql
    assert "USING (tenant_id > 0)" in step.sql
    assert "WITH CHECK (status <> 'locked')" in step.sql
