"""Table-driven mutation-hardening contracts for column ops, snapshot diffing, and drift."""

from dataclasses import replace

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import DependencyState, GrantTargetKind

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
    pg_type: str = "text",
    *,
    nullable: bool = True,
    primary_key: bool = False,
    identity: bool = False,
    default_sql: str | None = None,
    generated_expr: str | None = None,
    generated_stored: bool = False,
) -> pgdm.ColumnSnapshot:
    return pgdm.ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=nullable,
        primary_key=primary_key,
        identity=identity,
        default_sql=default_sql,
        generated_expr=generated_expr,
        generated_stored=generated_stored,
    )


def _tbl(
    name: str,
    *cols: pgdm.ColumnSnapshot,
    schema: str = "public",
    type_seeds: tuple[tuple[str, str], ...] = (),
) -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name=name,
        schema=schema,
        columns=(_col(f"{name}_id", "bigint", nullable=False, primary_key=True), *cols),
        primary_key_columns=(f"{name}_id",),
        type_seeds=type_seeds,
    )


@pytest.mark.parametrize(
    (
        "column",
        "is_new_table",
        "expected_hazards",
        "expected_step_hazard",
        "expected_retry",
    ),
    [
        pytest.param(
            _col("req", "text", nullable=False),
            False,
            ((pgdm.HazardLevel.BREAKING, "add_not_null_without_default", "app.item"),),
            pgdm.HazardLevel.BREAKING,
            True,
            id="existing-not-null-no-default",
        ),
        pytest.param(
            _col("req", "text", nullable=False),
            True,
            (),
            pgdm.HazardLevel.SAFE,
            False,
            id="new-table-not-null-no-default",
        ),
        pytest.param(
            _col("req_def", "text", nullable=False, default_sql="'ok'"),
            False,
            (),
            pgdm.HazardLevel.SAFE,
            True,
            id="existing-not-null-immutable-default",
        ),
        pytest.param(
            _col("ts_vol", "timestamptz", nullable=False, default_sql="clock_timestamp()"),
            False,
            ((pgdm.HazardLevel.BREAKING, "volatile_column_default_rewrite", "app.item"),),
            pgdm.HazardLevel.BREAKING,
            True,
            id="existing-volatile-default",
        ),
        pytest.param(
            _col("seq_id", "bigint", nullable=False, identity=True),
            False,
            ((pgdm.HazardLevel.BREAKING, "add_identity_column_rewrite", "app.item"),),
            pgdm.HazardLevel.BREAKING,
            True,
            id="existing-identity-rewrite",
        ),
        pytest.param(
            _col(
                "total",
                "bigint",
                nullable=False,
                generated_expr="qty * price",
                generated_stored=True,
            ),
            False,
            ((pgdm.HazardLevel.BREAKING, "stored_generated_column_rewrite", "app.item"),),
            pgdm.HazardLevel.BREAKING,
            True,
            id="existing-stored-generated-rewrite",
        ),
        pytest.param(
            _col(
                "vtotal",
                "bigint",
                nullable=False,
                generated_expr="qty * price",
                generated_stored=False,
            ),
            False,
            (),
            pgdm.HazardLevel.SAFE,
            True,
            id="existing-virtual-generated-safe",
        ),
        pytest.param(
            _col("c" * 64, "text", nullable=True),
            False,
            ((pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item"),),
            pgdm.HazardLevel.SAFE,
            True,
            id="long-ident-excluded-from-step-hazard",
        ),
    ],
)
def test_add_column_hazard_severity_table_and_step_contracts(
    column: pgdm.ColumnSnapshot,
    is_new_table: bool,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str], ...],
    expected_step_hazard: pgdm.HazardLevel,
    expected_retry: bool,
) -> None:
    op = pgdm.AddColumn(table="app.item", column=column)
    hazards = op.hazards(is_new_table=is_new_table)
    assert tuple((h.level, h.code, h.table) for h in hazards) == expected_hazards

    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=_tbl("item", schema="app")), op) if is_new_table else (op,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=True)
    step = plan.steps[-1]
    assert step.lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE
    assert step.hazard_level is expected_step_hazard
    assert step.retry_on_lock_timeout is expected_retry
    assert step.target_table == "app.item"
    assert step.sql is not None
    assert f"ALTER TABLE app.item\n  ADD COLUMN {column.name}" in step.sql


@pytest.mark.parametrize(
    (
        "op",
        "online",
        "is_new_table",
        "expected_hazards",
        "expected_steps",
    ),
    [
        pytest.param(
            pgdm.DropColumn(table="app.item", column="legacy"),
            True,
            False,
            ((pgdm.HazardLevel.DESTRUCTIVE, "drop_column", "app.item"),),
            (
                (
                    "drop_column",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.DESTRUCTIVE,
                    True,
                    False,
                    "DROP COLUMN IF EXISTS legacy",
                ),
            ),
            id="drop-column",
        ),
        pytest.param(
            pgdm.AlterColumnType(
                table="app.item", column="code", old_type="varchar(16)", new_type="text"
            ),
            True,
            False,
            (),
            (
                (
                    "alter_column_type",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    "ALTER COLUMN code TYPE TEXT",
                ),
            ),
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
            ((pgdm.HazardLevel.DESTRUCTIVE, "alter_column_type_rewrite", "app.item"),),
            (
                (
                    "alter_column_type",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.DESTRUCTIVE,
                    True,
                    False,
                    "USING qty::integer",
                ),
            ),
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
                (
                    "alter_column_expression",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    True,
                    False,
                    "SET EXPRESSION AS (qty * 2)",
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
            ((pgdm.HazardLevel.BREAKING, "stored_generated_column_rewrite", "app.item"),),
            (
                (
                    "alter_column_expression",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    False,
                    "SET EXPRESSION AS (qty * 3)",
                ),
            ),
            id="alter-expr-stored",
        ),
        pytest.param(
            pgdm.SetColumnDefault(table="app.item", column="qty", default_sql="0"),
            True,
            False,
            (),
            (
                (
                    "set_column_default",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    True,
                    False,
                    "SET DEFAULT 0",
                ),
            ),
            id="set-default-existing",
        ),
        pytest.param(
            pgdm.SetColumnDefault(table="app.item", column="qty", default_sql="0"),
            True,
            True,
            (),
            (
                (
                    "set_column_default",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    False,
                    "SET DEFAULT 0",
                ),
            ),
            id="set-default-new-table",
        ),
        pytest.param(
            pgdm.DropColumnDefault(table="app.item", column="qty"),
            True,
            False,
            (),
            (
                (
                    "drop_column_default",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    True,
                    False,
                    "DROP DEFAULT",
                ),
            ),
            id="drop-default-existing",
        ),
        pytest.param(
            pgdm.SetNotNull(table="app.item", column="qty", constraint_name="nn_item_qty"),
            True,
            False,
            (),
            (
                (
                    "set_not_null",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    "ADD CONSTRAINT nn_item_qty NOT NULL qty NOT VALID",
                ),
                (
                    "validate_constraint",
                    pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    True,
                    "VALIDATE CONSTRAINT nn_item_qty",
                ),
            ),
            id="set-not-null-online-two-phase",
        ),
        pytest.param(
            pgdm.SetNotNull(table="app.item", column="qty", constraint_name="n" * 64),
            False,
            False,
            ((pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item"),),
            (
                (
                    "set_not_null",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    False,
                    "SET NOT NULL",
                ),
            ),
            id="set-not-null-offline-long-name",
        ),
        pytest.param(
            pgdm.DropNotNull(table="app.item", column="qty"),
            True,
            False,
            (),
            (
                (
                    "drop_not_null",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    "DROP NOT NULL",
                ),
            ),
            id="drop-not-null",
        ),
    ],
)
def test_column_ops_hazards_locks_and_steps(
    op: pgdm.MigrationOp,
    online: bool,
    is_new_table: bool,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str], ...],
    expected_steps: tuple[tuple[str, pgdm.LockMode, pgdm.HazardLevel, bool, bool, str], ...],
) -> None:
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=is_new_table)) == (
        expected_hazards
    )
    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=_tbl("item", schema="app")), op) if is_new_table else (op,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=online)
    emitted = plan.steps[1:] if is_new_table else plan.steps
    assert len(emitted) == len(expected_steps)
    for step, (kind, lock, h_lvl, retry, sep_tx, sql_frag) in zip(
        emitted, expected_steps, strict=True
    ):
        assert step.op_kind == kind
        assert step.lock_mode is lock
        assert step.hazard_level is h_lvl
        assert step.retry_on_lock_timeout is retry
        assert step.separate_tx is sep_tx
        assert step.sql is not None
        assert sql_frag in step.sql


def test_column_ops_dependency_provides_and_requires() -> None:
    known = {"app.item": {"qty", "price", "gross"}}
    gen_col = _col("gross", "bigint", generated_expr="qty * price + gross")
    add_gen = pgdm.AddColumn(table="app.item", column=gen_col)
    assert add_gen.provides("app") == frozenset({_dep("col", "app", "item", "gross")})
    assert add_gen.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("col", "app", "item", "gross", DependencyState.ABSENT),
            _dep("col", "app", "item", "qty"),
            _dep("col_type", "app", "item", "qty"),
            _dep("col", "app", "item", "price"),
            _dep("col_type", "app", "item", "price"),
        }
    )

    cur_snap = pgdm.SchemaSnapshot(
        schema="app",
        tables={"item": _tbl("item", _col("qty", "bigint"), gen_col, schema="app")},
    )
    drop_gen = pgdm.DropColumn(table="app.item", column="gross")
    assert drop_gen.provides("app", current=cur_snap) == frozenset(
        {
            _dep("col", "app", "item", "gross", DependencyState.ABSENT),
            _dep("gen_dep", "app", "item", "qty", DependencyState.ABSENT),
        }
    )
    assert drop_gen.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("col_dep", "app", "item", "gross", DependencyState.ABSENT),
            _dep("gen_dep", "app", "item", "gross", DependencyState.ABSENT),
        }
    )

    alter_ty = pgdm.AlterColumnType(table="app.item", column="qty", new_type="bigint")
    assert alter_ty.provides("app") == frozenset({_dep("col_type", "app", "item", "qty")})
    assert alter_ty.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("gen_dep", "app", "item", "qty", DependencyState.ABSENT),
        }
    )

    alter_expr = pgdm.AlterColumnExpression(table="app.item", column="gross", new_expr="qty * 4")
    assert alter_expr.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("col", "app", "item", "qty"),
            _dep("col_type", "app", "item", "qty"),
        }
    )

    drop_def = pgdm.DropColumnDefault(table="app.item", column="qty")
    assert drop_def.provides("app") == frozenset(
        {_dep("default", "app", "item", "qty", DependencyState.ABSENT)}
    )
    set_nn = pgdm.SetNotNull(table="app.item", column="qty")
    assert set_nn.requires("app", known_cols_by_table=known) == frozenset(
        {_dep("table", "app", "item"), _dep("col", "app", "item", "qty")}
    )


@pytest.mark.parametrize(
    ("dropped", "added", "expected"),
    [
        pytest.param(
            (_col("old_title", "text", nullable=False),),
            (_col("new_title", "text", nullable=False),),
            (("item", "old_title", "new_title"),),
            id="exact-type-and-nullability-match",
        ),
        pytest.param(
            (_col("old_title", "text", nullable=False),),
            (_col("new_title", "text", nullable=True),),
            (),
            id="same-type-different-nullable-no-match",
        ),
        pytest.param(
            (_col("old_cnt", "integer", nullable=False),),
            (_col("new_cnt", "bigint", nullable=False),),
            (),
            id="different-type-same-nullable-no-match",
        ),
        pytest.param(
            (_col("a_old", "text", nullable=False), _col("b_old", "text", nullable=False)),
            (_col("target", "text", nullable=False),),
            (("item", "a_old", "target"),),
            id="two-dropped-one-added-dedups-used-added",
        ),
        pytest.param(
            (_col("old_col", "text", nullable=False),),
            (_col("cand_1", "text", nullable=False), _col("cand_2", "text", nullable=False)),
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
    cur = pgdm.SchemaSnapshot(schema="public", tables={"item": _tbl("item", *dropped)})
    des = pgdm.SchemaSnapshot(schema="public", tables={"item": _tbl("item", *added)})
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
    base_tables = {tbl_key: _tbl(table_name, schema=grant_schema)}
    cur = pgdm.SchemaSnapshot(schema=default_schema, schemas=(default_schema,), tables=base_tables)
    des = replace(cur, grants=(grant,))

    grant_ops = pgdm.diff_snapshots(cur, des)
    assert grant_ops == (
        pgdm.GrantTable(table=expected_table, role="app_user", privileges=(Privilege.SELECT,)),
    )
    plan = pgdm.compile_plan(grant_ops, schema=default_schema)
    assert plan.steps[0].sql == expected_sql

    revoke_ops = pgdm.diff_snapshots(des, cur)
    assert revoke_ops == (
        pgdm.RevokeTable(table=expected_table, role="app_user", privileges=(Privilege.SELECT,)),
    )
    revoke_plan = pgdm.compile_plan(revoke_ops, schema=default_schema)
    assert revoke_plan.steps[0].sql == expected_sql.replace("GRANT", "REVOKE").replace(
        " TO ", " FROM "
    )


def test_diff_grants_emits_all_target_kinds_and_detect_drift_disambiguates_schemas() -> None:
    rec = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={
            "core.item": _tbl("item", _col("code"), schema="core"),
            "desk.item": _tbl("item", _col("code"), schema="desk"),
            "core.solo": _tbl("solo", _col("note"), schema="core"),
            "core.kind_type": _tbl(
                "kind_type", _col("code"), schema="core", type_seeds=(("1", "a"),)
            ),
            "desk.kind_type": _tbl(
                "kind_type", _col("code"), schema="desk", type_seeds=(("1", "b"),)
            ),
            "core.solo_type": _tbl(
                "solo_type", _col("code"), schema="core", type_seeds=(("1", "s"),)
            ),
        },
        roles=(pgdm.RoleSnapshot(name="app_user"),),
        extensions=("pg_trgm",),
    )
    live = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "desk"),
        tables={
            "core.item": _tbl("item", _col("code"), _col("extra"), schema="core"),
            "desk.item": _tbl("item", _col("code"), schema="desk"),
            "core.solo": _tbl("solo", _col("note"), _col("extra_solo"), schema="core"),
            "core.kind_type": _tbl("kind_type", _col("code"), schema="core", type_seeds=()),
            "desk.kind_type": _tbl(
                "kind_type", _col("code"), schema="desk", type_seeds=(("1", "b"),)
            ),
            "core.solo_type": _tbl("solo_type", _col("code"), schema="core", type_seeds=()),
        },
        roles=(),
        extensions=(),
    )
    report = pgdm.detect_drift(rec, live)
    by_pair = {(it.kind, it.table): it.detail for it in report.items}
    assert ("add_column", "core.item") in by_pair
    assert ("add_column", "solo") in by_pair
    assert ("add_column", "core.solo") not in by_pair
    assert ("sync_type_table", "core.kind_type") in by_pair
    assert "all rows missing" in by_pair[("sync_type_table", "core.kind_type")]
    assert ("sync_type_table", "solo_type") in by_pair
    assert ("sync_type_table", "core.solo_type") not in by_pair
    assert ("create_extension", "") in by_pair
    assert ("create_role", "") in by_pair

    # Exercise all non-table grant kinds in _grant_op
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
    ops = pgdm.diff_snapshots(rec, all_kinds_des)
    assert set(ops) == {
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
