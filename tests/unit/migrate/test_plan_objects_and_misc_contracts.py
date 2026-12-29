"""Table-driven mutation-hardening contracts for _ops_objects and _ops_misc."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate._catalog import PythonAction, QueryAction
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import CollationProvider, PolicyCmd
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
    dep,
    hz_tuples,
    step,
)

pytestmark = pytest.mark.unit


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
    expected_hz = ((DEST, "prune_type_table_rows", "status_type"),) if prune else ()
    assert hz_tuples(op) == expected_hz
    assert op.provides("public") == frozenset({dep("type_seeds", "core", "status_type")})
    assert op.requires("public", known_cols_by_table={}) == frozenset(
        {dep("table", "core", "status_type")}
    )

    plan = pgdm.compile_plan((op,), schema="public")
    assert len(plan.steps) == (2 if prune else 1)
    seed_step = plan.steps[0]
    assert isinstance(seed_step.action, QueryAction)
    assert (
        seed_step.op_kind,
        seed_step.target_table,
        seed_step.lock_mode,
        seed_step.hazard_level,
    ) == (
        "sync_type_table",
        "status_type",
        NONE,
        SAFE,
    )
    assert seed_step.sql is not None
    assert "INSERT INTO core.status_type" in seed_step.sql
    assert tuple(seed_step.action.query.param_types) == expected_seed_ptypes

    if prune:
        prune_step = plan.steps[1]
        assert isinstance(prune_step.action, QueryAction)
        assert (
            prune_step.op_kind,
            prune_step.target_table,
            prune_step.lock_mode,
            prune_step.hazard_level,
        ) == (
            "sync_type_table",
            "status_type",
            NONE,
            DEST,
        )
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
            tables={"status_type": base_tbl("status_type", schema="core", type_seeds=seeds)},
        )

    assert pgdm.diff_snapshots(_snap((("1", "a"),)), _snap(())) == ()
    assert pgdm.diff_snapshots(_snap((("1", "a"),)), _snap((("1", "a"),))) == ()
    assert pgdm.diff_snapshots(_snap((("1", "a"),)), _snap((("1", "a"), ("2", "b")))) == (
        pgdm.SyncTypeTable(
            table="status_type",
            pk_column="status_type_id",
            pk_pg_type="bigint",
            seeds=(("1", "a"), ("2", "b")),
            prune=False,
        ),
    )
    assert pgdm.diff_snapshots(_snap((("1", "a"), ("2", "b"))), _snap((("1", "a"),))) == (
        pgdm.SyncTypeTable(
            table="status_type",
            pk_column="status_type_id",
            pk_pg_type="bigint",
            seeds=(("1", "a"),),
            prune=True,
        ),
    )
    with pytest.raises(pgd.errors.SchemaLintError, match="immutable"):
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
    st = plan.steps[0]
    assert isinstance(st.action, PythonAction)
    assert (st.action.name, st.action.fn, st.action.atomic) == (
        "backfill_items",
        _noop_migration,
        atomic,
    )
    assert (st.op_kind, st.target_table, st.transactional, st.separate_tx) == (
        "run_python",
        target_table,
        atomic,
        atomic,
    )
    assert (st.lock_mode, st.hazard_level, st.retry_on_lock_timeout, st.sql) == (
        NONE,
        SAFE,
        False,
        None,
    )


@pytest.mark.parametrize(
    ("op", "expected_hazards", "expected_provides", "expected_requires", "expected_step"),
    [
        pytest.param(
            pgdm.AnalyzeTable(table="app.item"),
            (),
            frozenset(),
            frozenset(),
            step(SUE, SAFE, "ANALYZE app.item", retry=True),
            id="analyze-table",
        ),
        pytest.param(
            pgdm.SetComment(table="item", schema="app", comment="Items table"),
            (),
            frozenset(),
            frozenset({dep("table", "app", "item")}),
            step(SUE, SAFE, "COMMENT ON TABLE app.item IS 'Items table'", retry=True),
            id="set-table-comment",
        ),
        pytest.param(
            pgdm.SetComment(table="item", schema="app", column="code", comment=None),
            (),
            frozenset(),
            frozenset({dep("table", "app", "item"), dep("col", "app", "item", "code")}),
            step(SUE, SAFE, "COMMENT ON COLUMN app.item.code IS NULL", retry=True),
            id="clear-column-comment",
        ),
        pytest.param(
            pgdm.CreateExtension(name="pg_trgm"),
            (),
            frozenset({dep("extensions", "", "")}),
            frozenset(),
            step(NONE, SAFE, "CREATE EXTENSION IF NOT EXISTS"),
            id="create-extension-default-schema",
        ),
        pytest.param(
            pgdm.CreateExtension(name="btree_gist", schema="ext_sch"),
            (),
            frozenset({dep("extensions", "", "")}),
            frozenset({dep("schema", "ext_sch", "")}),
            step(NONE, SAFE, "SCHEMA ext_sch"),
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
            frozenset({dep("collation", "app", "", "ci_text")}),
            frozenset({dep("schema", "app", "")}),
            step(NONE, SAFE, "CREATE COLLATION app.ci_text"),
            id="create-collation-explicit-schema",
        ),
        pytest.param(
            pgdm.CreateCollation(name="c_plain", locale="C", provider=CollationProvider.LIBC),
            (),
            frozenset({dep("collation", "app", "", "c_plain")}),
            frozenset(),
            step(NONE, SAFE, "CREATE COLLATION IF NOT EXISTS app.c_plain"),
            id="create-collation-default-schema",
        ),
        pytest.param(
            pgdm.DropCollation(name="ci_text", schema="app", if_exists=False, cascade=True),
            ((DEST, "drop_collation", None),),
            frozenset(),
            frozenset(),
            step(AE, DEST, "DROP COLLATION app.ci_text CASCADE", retry=True),
            id="drop-collation-cascade",
        ),
    ],
)
def test_misc_object_ops_contracts(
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
    assert op.provides("app") == frozenset({dep("policy", "app", "item", "p_upd_rw")})
    expected_req = frozenset(
        {
            dep("table", "app", "item"),
            dep("all_tables", "", ""),
            dep("rls", "app", "item"),
            dep("rls_force", "app", "item"),
            dep("rbac_grants", "app", ""),
            dep("rbac_grants", "app", "item"),
            absent("policy", "app", "item", "p_upd_rw"),
            dep("role", "", "", "app_rw"),
            dep("col", "app", "item", "tenant_id"),
            dep("col_type", "app", "item", "tenant_id"),
            dep("col", "app", "item", "status"),
            dep("col_type", "app", "item", "status"),
        }
    )
    assert (
        op.requires("app", known_cols_by_table={"app.item": {"tenant_id", "status", "other"}})
        == expected_req
    )
    assert op.requires("app", known_cols_by_table={"item": {"tenant_id", "status"}}) == expected_req

    pub_op = pgdm.CreatePolicy(
        table="app.item",
        policy=pgdm.PolicySnapshot(
            name="p_pub", cmd=PolicyCmd.SELECT, roles=("PUBLIC",), using_sql="true"
        ),
    )
    assert all(d.kind != "role" for d in pub_op.requires("app", known_cols_by_table={}))

    long_op = pgdm.CreatePolicy(
        table="app.item",
        policy=pgdm.PolicySnapshot(name="p" * 64, cmd=PolicyCmd.SELECT, using_sql="true"),
    )
    assert hz_tuples(long_op) == ((BRK, "identifier_too_long", "app.item"),)

    steps = pgdm.compile_plan((op,), schema="app").steps
    assert_steps(steps, (step(AE, SENS, "AS RESTRICTIVE", retry=True),))
    sql = steps[0].sql or ""
    for frag in (
        "FOR UPDATE",
        "TO app_rw, PUBLIC",
        "USING (tenant_id > 0)",
        "WITH CHECK (status <> 'locked')",
    ):
        assert frag in sql
