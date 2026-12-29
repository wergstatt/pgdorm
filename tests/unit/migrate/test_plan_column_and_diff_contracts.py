"""Table-driven mutation-hardening contracts for column ops, snapshot diffing, and drift."""

from dataclasses import replace

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate.enums import GrantTargetKind
from tests.test_support.plan_builders import (
    AE,
    BRK,
    DEST,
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
    ("column", "is_new_table", "expected_hazards", "expected_step_hazard", "expected_retry"),
    [
        pytest.param(
            col("req", "text", nullable=False),
            False,
            ((BRK, "add_not_null_without_default", "app.item"),),
            BRK,
            True,
            id="existing-not-null-no-default",
        ),
        pytest.param(
            col("req", "text", nullable=False),
            True,
            (),
            SAFE,
            False,
            id="new-table-not-null-no-default",
        ),
        pytest.param(
            col("req_def", "text", nullable=False, default_sql="'ok'"),
            False,
            (),
            SAFE,
            True,
            id="existing-not-null-immutable-default",
        ),
        pytest.param(
            col("ts_vol", "timestamptz", nullable=False, default_sql="clock_timestamp()"),
            False,
            ((BRK, "volatile_column_default_rewrite", "app.item"),),
            BRK,
            True,
            id="existing-volatile-default",
        ),
        pytest.param(
            col("seq_id", "bigint", nullable=False, identity=True),
            False,
            ((BRK, "add_identity_column_rewrite", "app.item"),),
            BRK,
            True,
            id="existing-identity-rewrite",
        ),
        pytest.param(
            col(
                "total",
                "bigint",
                nullable=False,
                generated_expr="qty * price",
                generated_stored=True,
            ),
            False,
            ((BRK, "stored_generated_column_rewrite", "app.item"),),
            BRK,
            True,
            id="existing-stored-generated-rewrite",
        ),
        pytest.param(
            col(
                "vtotal",
                "bigint",
                nullable=False,
                generated_expr="qty * price",
                generated_stored=False,
            ),
            False,
            (),
            SAFE,
            True,
            id="existing-virtual-generated-safe",
        ),
        pytest.param(
            col("c" * 64, "text", nullable=True),
            False,
            ((BRK, "identifier_too_long", "app.item"),),
            SAFE,
            True,
            id="long-ident-excluded-from-step-hazard",
        ),
    ],
)
def test_add_column_hazard_severity_table_and_step_contracts(
    column: pgdm.ColumnSnapshot,
    is_new_table: bool,
    expected_hazards: tuple[HazardSpec, ...],
    expected_step_hazard: pgdm.HazardLevel,
    expected_retry: bool,
) -> None:
    op = pgdm.AddColumn(table="app.item", column=column)
    assert hz_tuples(op, is_new_table=is_new_table) == expected_hazards
    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=base_tbl("item", schema="app", include_code=False)), op)
        if is_new_table
        else (op,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=True)
    st = plan.steps[-1]
    assert st.lock_mode is AE
    assert st.hazard_level is expected_step_hazard
    assert st.retry_on_lock_timeout is expected_retry
    assert st.target_table == "app.item"
    assert st.sql is not None
    assert f"ALTER TABLE app.item\n  ADD COLUMN {column.name}" in st.sql


@pytest.mark.parametrize(
    ("op", "online", "is_new_table", "expected_hazards", "expected_steps"),
    [
        pytest.param(
            pgdm.DropColumn(table="app.item", column="legacy"),
            True,
            False,
            ((DEST, "drop_column", "app.item"),),
            (step(AE, DEST, "DROP COLUMN IF EXISTS legacy", kind="drop_column", retry=True),),
            id="drop-column",
        ),
        pytest.param(
            pgdm.AlterColumnType(
                table="app.item", column="code", old_type="varchar(16)", new_type="text"
            ),
            True,
            False,
            (),
            (step(AE, SENS, "ALTER COLUMN code TYPE TEXT", kind="alter_column_type", retry=True),),
            id="alter-type-safe-widening",
        ),
        pytest.param(
            pgdm.AlterColumnType(
                table="app.item",
                column="qty",
                old_type="bigint",
                new_type="integer",
                using_sql="qty::integer",
            ),
            True,
            False,
            ((DEST, "alter_column_type_rewrite", "app.item"),),
            (step(AE, DEST, "USING qty::integer", kind="alter_column_type", retry=True),),
            id="alter-type-rewrite-using",
        ),
        pytest.param(
            pgdm.AlterColumnExpression(
                table="app.item", column="gross", new_expr="qty * 2", stored=False
            ),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SAFE,
                    "SET EXPRESSION AS (qty * 2)",
                    kind="alter_column_expression",
                    retry=True,
                ),
            ),
            id="alter-expr-virtual",
        ),
        pytest.param(
            pgdm.AlterColumnExpression(
                table="app.item", column="gross", new_expr="qty * 3", stored=True
            ),
            True,
            False,
            ((BRK, "stored_generated_column_rewrite", "app.item"),),
            (
                step(
                    AE,
                    BRK,
                    "SET EXPRESSION AS (qty * 3)",
                    kind="alter_column_expression",
                    retry=True,
                ),
            ),
            id="alter-expr-stored",
        ),
        pytest.param(
            pgdm.SetColumnDefault(table="app.item", column="qty", default_sql="0"),
            True,
            False,
            (),
            (step(AE, SAFE, "SET DEFAULT 0", kind="set_column_default", retry=True),),
            id="set-default-existing",
        ),
        pytest.param(
            pgdm.SetColumnDefault(table="app.item", column="qty", default_sql="0"),
            True,
            True,
            (),
            (step(AE, SAFE, "SET DEFAULT 0", kind="set_column_default"),),
            id="set-default-new-table",
        ),
        pytest.param(
            pgdm.DropColumnDefault(table="app.item", column="qty"),
            True,
            False,
            (),
            (step(AE, SAFE, "DROP DEFAULT", kind="drop_column_default", retry=True),),
            id="drop-default-existing",
        ),
        pytest.param(
            pgdm.SetNotNull(table="app.item", column="qty", constraint_name="nn_item_qty"),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SENS,
                    "ADD CONSTRAINT nn_item_qty NOT NULL qty NOT VALID",
                    kind="set_not_null",
                    retry=True,
                ),
                step(
                    SUE,
                    SAFE,
                    "VALIDATE CONSTRAINT nn_item_qty",
                    kind="validate_constraint",
                    sep_tx=True,
                ),
            ),
            id="set-not-null-online-two-phase",
        ),
        pytest.param(
            pgdm.SetNotNull(table="app.item", column="qty", constraint_name="n" * 64),
            False,
            False,
            ((BRK, "identifier_too_long", "app.item"),),
            (step(AE, SAFE, "SET NOT NULL", kind="set_not_null"),),
            id="set-not-null-offline-long-name",
        ),
        pytest.param(
            pgdm.DropNotNull(table="app.item", column="qty"),
            True,
            False,
            (),
            (step(AE, SENS, "DROP NOT NULL", kind="drop_not_null", retry=True),),
            id="drop-not-null",
        ),
    ],
)
def test_column_ops_hazards_locks_and_steps(
    op: pgdm.MigrationOp,
    online: bool,
    is_new_table: bool,
    expected_hazards: tuple[HazardSpec, ...],
    expected_steps: tuple[StepSpec, ...],
) -> None:
    assert hz_tuples(op, is_new_table=is_new_table) == expected_hazards
    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=base_tbl("item", schema="app", include_code=False)), op)
        if is_new_table
        else (op,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=online)
    assert_steps(plan.steps[1:] if is_new_table else plan.steps, expected_steps)


def test_column_ops_dependency_provides_and_requires() -> None:
    known = {"app.item": {"qty", "price", "gross"}}
    gen_col = col("gross", "bigint", nullable=True, generated_expr="qty * price + gross")
    add_gen = pgdm.AddColumn(table="app.item", column=gen_col)
    assert add_gen.provides("app") == frozenset({dep("col", "app", "item", "gross")})
    assert add_gen.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            absent("col", "app", "item", "gross"),
            dep("col", "app", "item", "qty"),
            dep("col_type", "app", "item", "qty"),
            dep("col", "app", "item", "price"),
            dep("col_type", "app", "item", "price"),
        }
    )

    cur_snap = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "item": base_tbl(
                "item", col("qty", "bigint", nullable=True), gen_col, include_code=False
            )
        },
    )
    drop_gen = pgdm.DropColumn(table="app.item", column="gross")
    assert drop_gen.provides("app", current=cur_snap) == frozenset(
        {absent("col", "app", "item", "gross"), absent("gen_dep", "app", "item", "qty")}
    )
    assert drop_gen.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            absent("col_dep", "app", "item", "gross"),
            absent("gen_dep", "app", "item", "gross"),
        }
    )

    alter_ty = pgdm.AlterColumnType(table="app.item", column="qty", new_type="bigint")
    assert alter_ty.provides("app") == frozenset({dep("col_type", "app", "item", "qty")})
    assert alter_ty.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            absent("col_dep", "app", "item", "qty"),
            absent("default", "app", "item", "qty"),
            absent("gen_dep", "app", "item", "qty"),
        }
    )

    alter_expr = pgdm.AlterColumnExpression(table="app.item", column="gross", new_expr="qty * 4")
    assert alter_expr.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            dep("col", "app", "item", "qty"),
            dep("col_type", "app", "item", "qty"),
        }
    )

    assert pgdm.DropColumnDefault(table="app.item", column="qty").provides("app") == frozenset(
        {absent("default", "app", "item", "qty")}
    )
    assert pgdm.SetNotNull(table="app.item", column="qty").requires(
        "app", known_cols_by_table=known
    ) == frozenset({dep("table", "app", "item"), dep("col", "app", "item", "qty")})


@pytest.mark.parametrize(
    ("dropped", "added", "expected"),
    [
        pytest.param(
            (col("old_title", "text", nullable=False),),
            (col("new_title", "text", nullable=False),),
            (("item", "old_title", "new_title"),),
            id="exact-type-and-nullability-match",
        ),
        pytest.param(
            (col("old_title", "text", nullable=False),),
            (col("new_title", "text", nullable=True),),
            (),
            id="same-type-different-nullable-no-match",
        ),
        pytest.param(
            (col("old_cnt", "integer", nullable=False),),
            (col("new_cnt", "bigint", nullable=False),),
            (),
            id="different-type-same-nullable-no-match",
        ),
        pytest.param(
            (col("a_old", "text", nullable=False), col("b_old", "text", nullable=False)),
            (col("target", "text", nullable=False),),
            (("item", "a_old", "target"),),
            id="two-dropped-one-added-dedups-used-added",
        ),
        pytest.param(
            (col("old_col", "text", nullable=False),),
            (col("cand_1", "text", nullable=False), col("cand_2", "text", nullable=False)),
            (),
            id="one-dropped-two-added-ambiguous",
        ),
    ],
)
def test_detect_potential_renames_strict_matching_and_dedup(
    dropped: tuple[pgdm.ColumnSnapshot, ...],
    added: tuple[pgdm.ColumnSnapshot, ...],
    expected: tuple[tuple[str, str, str], ...],
) -> None:
    cur = pgdm.SchemaSnapshot(
        schema="public",
        tables={"item": base_tbl("item", *dropped, schema="public", include_code=False)},
    )
    des = pgdm.SchemaSnapshot(
        schema="public",
        tables={"item": base_tbl("item", *added, schema="public", include_code=False)},
    )
    assert pgdm.detect_potential_renames(cur, des) == expected


@pytest.mark.parametrize(
    ("default_schema", "grant_schema", "table_name", "expected_table", "expected_sql"),
    [
        pytest.param(
            "public",
            "public",
            "guest",
            "guest",
            "GRANT SELECT ON TABLE public.guest TO app_user",
            id="single-public-bare-table",
        ),
        pytest.param(
            "public",
            "core",
            "region",
            "core.region",
            "GRANT SELECT ON TABLE core.region TO app_user",
            id="non-public-qualified-table",
        ),
        pytest.param(
            "core",
            "public",
            "audit",
            "public.audit",
            "GRANT SELECT ON TABLE public.audit TO app_user",
            id="public-table-under-non-public-default-schema",
        ),
    ],
)
def test_diff_grants_table_schema_qualification_for_grant_and_revoke(
    default_schema: str,
    grant_schema: str,
    table_name: str,
    expected_table: str,
    expected_sql: str,
) -> None:
    grant = pgdm.GrantSnapshot(
        role="app_user",
        target_kind=GrantTargetKind.TABLE,
        schema=grant_schema,
        table=table_name,
        privileges=(Privilege.SELECT,),
    )
    tbl_key = f"{grant_schema}.{table_name}" if grant_schema != default_schema else table_name
    cur = pgdm.SchemaSnapshot(
        schema=default_schema,
        schemas=(default_schema,),
        tables={tbl_key: base_tbl(table_name, schema=grant_schema, include_code=False)},
    )
    des = replace(cur, grants=(grant,))

    grant_ops = pgdm.diff_snapshots(cur, des)
    assert grant_ops == (
        pgdm.GrantTable(table=expected_table, role="app_user", privileges=(Privilege.SELECT,)),
    )
    assert pgdm.compile_plan(grant_ops, schema=default_schema).steps[0].sql == expected_sql

    revoke_ops = pgdm.diff_snapshots(des, cur)
    assert revoke_ops == (
        pgdm.RevokeTable(table=expected_table, role="app_user", privileges=(Privilege.SELECT,)),
    )
    assert pgdm.compile_plan(revoke_ops, schema=default_schema).steps[0].sql == (
        expected_sql.replace("GRANT", "REVOKE").replace(" TO ", " FROM ")
    )


def test_diff_grants_emits_all_target_kinds_and_detect_drift_disambiguates_schemas() -> None:
    rec = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={
            "core.item": base_tbl("item", schema="core"),
            "desk.item": base_tbl("item", schema="desk"),
            "core.solo": base_tbl(
                "solo", col("note", "text", nullable=True), schema="core", include_code=False
            ),
            "core.kind_type": base_tbl("kind_type", schema="core", type_seeds=(("1", "a"),)),
            "desk.kind_type": base_tbl("kind_type", schema="desk", type_seeds=(("1", "b"),)),
            "core.solo_type": base_tbl("solo_type", schema="core", type_seeds=(("1", "s"),)),
        },
        roles=(pgdm.RoleSnapshot(name="app_user"),),
        extensions=("pg_trgm",),
    )
    live = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={
            "core.item": base_tbl("item", col("extra", "text", nullable=True), schema="core"),
            "desk.item": base_tbl("item", schema="desk"),
            "core.solo": base_tbl(
                "solo",
                col("note", "text", nullable=True),
                col("extra_solo", "text", nullable=True),
                schema="core",
                include_code=False,
            ),
            "core.kind_type": base_tbl("kind_type", schema="core", type_seeds=()),
            "desk.kind_type": base_tbl("kind_type", schema="desk", type_seeds=(("1", "b"),)),
            "core.solo_type": base_tbl("solo_type", schema="core", type_seeds=()),
        },
        roles=(),
        extensions=(),
    )
    by_pair = {(it.kind, it.table): it.detail for it in pgdm.detect_drift(rec, live).items}
    assert ("add_column", "core.item") in by_pair
    assert ("add_column", "solo") in by_pair
    assert ("add_column", "core.solo") not in by_pair
    assert ("sync_type_table", "core.kind_type") in by_pair
    assert "all rows missing" in by_pair[("sync_type_table", "core.kind_type")]
    assert ("sync_type_table", "solo_type") in by_pair
    assert ("sync_type_table", "core.solo_type") not in by_pair
    assert ("create_extension", "") in by_pair
    assert ("create_role", "") in by_pair

    all_kinds_des = replace(
        rec,
        grants=(
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.SCHEMA,
                schema="core",
                privileges=(Privilege.USAGE,),
            ),
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.SEQUENCES,
                schema="core",
                privileges=(Privilege.USAGE,),
            ),
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.DEFAULT_TABLES,
                schema="core",
                privileges=(Privilege.SELECT,),
            ),
            pgdm.GrantSnapshot(
                role="app_user",
                target_kind=GrantTargetKind.DEFAULT_SEQUENCES,
                schema="core",
                privileges=(Privilege.SELECT,),
            ),
        ),
    )
    assert set(pgdm.diff_snapshots(rec, all_kinds_des)) == {
        pgdm.GrantSchema(schema="core", role="app_user", privileges=(Privilege.USAGE,)),
        pgdm.GrantSchemaSequences(schema="core", role="app_user", privileges=(Privilege.USAGE,)),
        pgdm.AlterDefaultPrivileges(
            schema="core",
            role="app_user",
            object_kind=DefaultPrivilegeObject.TABLES,
            privileges=(Privilege.SELECT,),
            revoke=False,
        ),
        pgdm.AlterDefaultPrivileges(
            schema="core",
            role="app_user",
            object_kind=DefaultPrivilegeObject.SEQUENCES,
            privileges=(Privilege.SELECT,),
            revoke=False,
        ),
    }
