"""Table-driven mutation-hardening contracts for constraint migration ops."""

import pytest

import pgdorm.migrate as pgdm
from pgdorm.enums import IndexMethod
from pgdorm.migrate.enums import ConstraintKind
from tests.test_support.plan_builders import (
    AE,
    BRK,
    SAFE,
    SENS,
    SRE,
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

_SAMPLE_FK = pgdm.FkSnapshot(
    name="fk_item_parent",
    columns=("parent_id",),
    ref_schema="core",
    ref_table="parent",
    ref_columns=("parent_id",),
)
_SAMPLE_CHK = pgdm.CheckSnapshot(name="ck_item_qty", expr_sql="qty > 0")
_SAMPLE_UQ = pgdm.UniqueSnapshot(name="uq_item_code", columns=("code",), nulls_not_distinct=True)
_SAMPLE_TEMP = pgdm.TemporalSnapshot(
    name="tq_item_span", columns=("code",), range_column="span", is_primary_key=False
)
_SAMPLE_EX = pgdm.ExcludeSnapshot(
    name="ex_item_span",
    using=IndexMethod.GIST,
    elements=(("code", "="), ("span", "&&")),
    where_sql="active",
)


@pytest.mark.parametrize(
    ("op", "online", "is_new_table", "expected_hazards", "expected_steps"),
    [
        pytest.param(
            pgdm.AddForeignKey(table="app.item", fk=_SAMPLE_FK),
            True,
            False,
            (),
            (
                step(SRE, SENS, "NOT VALID", kind="add_foreign_key", retry=True, tx=True),
                step(
                    SUE,
                    SAFE,
                    "VALIDATE CONSTRAINT fk_item_parent",
                    kind="validate_constraint",
                    sep_tx=True,
                    tx=True,
                ),
            ),
            id="add-fk-online-two-phase",
        ),
        pytest.param(
            pgdm.AddForeignKey(table="app.item", fk=_SAMPLE_FK),
            False,
            False,
            (),
            (
                step(
                    SRE,
                    SAFE,
                    "REFERENCES core.parent (parent_id)",
                    kind="add_foreign_key",
                    tx=True,
                ),
            ),
            id="add-fk-offline",
        ),
        pytest.param(
            pgdm.AddCheck(table="app.item", check=_SAMPLE_CHK),
            True,
            False,
            (),
            (
                step(SRE, SENS, "CHECK (qty > 0) NOT VALID", kind="add_check", retry=True, tx=True),
                step(
                    SUE,
                    SAFE,
                    "VALIDATE CONSTRAINT ck_item_qty",
                    kind="validate_constraint",
                    sep_tx=True,
                    tx=True,
                ),
            ),
            id="add-check-online-two-phase",
        ),
        pytest.param(
            pgdm.AddCheck(table="app.item", check=_SAMPLE_CHK),
            False,
            False,
            (),
            (
                step(
                    SRE,
                    SAFE,
                    "ADD CONSTRAINT ck_item_qty CHECK (qty > 0)",
                    kind="add_check",
                    tx=True,
                ),
            ),
            id="add-check-offline",
        ),
        pytest.param(
            pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ),
            True,
            False,
            (),
            (
                step(
                    SUE,
                    SAFE,
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_item_code",
                    kind="create_index",
                    tx=False,
                ),
                step(
                    AE,
                    SENS,
                    "UNIQUE USING INDEX uq_item_code",
                    kind="add_unique",
                    retry=True,
                    sep_tx=True,
                    tx=True,
                ),
            ),
            id="add-unique-online-concurrent",
        ),
        pytest.param(
            pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ, using_index="ix_existing_uq"),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SENS,
                    "UNIQUE USING INDEX ix_existing_uq",
                    kind="add_unique",
                    retry=True,
                    sep_tx=True,
                    tx=True,
                ),
            ),
            id="add-unique-using-index",
        ),
        pytest.param(
            pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ, transactional_only=True),
            True,
            False,
            ((SENS, "partitioned_unique_lock", "app.item"),),
            (step(AE, SENS, "UNIQUE NULLS NOT DISTINCT (code)", kind="add_unique", tx=True),),
            id="add-unique-transactional-only",
        ),
        pytest.param(
            pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",)),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SENS,
                    "ADD CONSTRAINT pk_item PRIMARY KEY (item_id)",
                    kind="add_primary_key",
                    retry=True,
                    tx=True,
                ),
            ),
            id="add-pk-existing",
        ),
        pytest.param(
            pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",)),
            True,
            True,
            (),
            (
                step(
                    AE,
                    SENS,
                    "ADD CONSTRAINT pk_item PRIMARY KEY (item_id)",
                    kind="add_primary_key",
                    tx=True,
                ),
            ),
            id="add-pk-new-table",
        ),
        pytest.param(
            pgdm.AddTemporalConstraint(table="app.item", temporal=_SAMPLE_TEMP),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SAFE,
                    "ADD CONSTRAINT tq_item_span UNIQUE (code, span WITHOUT OVERLAPS)",
                    kind="add_temporal_constraint",
                    retry=True,
                    tx=True,
                ),
            ),
            id="add-temporal",
        ),
        pytest.param(
            pgdm.AddExclude(table="app.item", exclude=_SAMPLE_EX),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SAFE,
                    "EXCLUDE USING gist (code WITH =, span WITH &&) WHERE (active)",
                    kind="add_exclude",
                    retry=True,
                    tx=True,
                ),
            ),
            id="add-exclude",
        ),
        pytest.param(
            pgdm.ValidateConstraint(table="app.item", name="ck_item_qty"),
            True,
            False,
            (),
            (
                step(
                    SUE,
                    SAFE,
                    "VALIDATE CONSTRAINT ck_item_qty",
                    kind="validate_constraint",
                    sep_tx=True,
                    tx=True,
                ),
            ),
            id="validate-constraint",
        ),
        pytest.param(
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=True),
            True,
            False,
            (),
            (
                step(
                    AE,
                    SENS,
                    "ALTER CONSTRAINT fk_item_parent ENFORCED",
                    kind="alter_constraint_enforced",
                    retry=True,
                    tx=True,
                ),
            ),
            id="alter-enforced-true",
        ),
        pytest.param(
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=False),
            True,
            False,
            ((BRK, "disable_constraint_enforcement", "app.item"),),
            (
                step(
                    AE,
                    BRK,
                    "ALTER CONSTRAINT fk_item_parent NOT ENFORCED",
                    kind="alter_constraint_enforced",
                    retry=True,
                    tx=True,
                ),
            ),
            id="alter-enforced-false",
        ),
        pytest.param(
            pgdm.DropConstraint(
                table="item", schema="app", name="fk_item_parent", constraint_kind=ConstraintKind.FK
            ),
            True,
            False,
            ((BRK, "drop_constraint", "item"),),
            (
                step(
                    AE,
                    BRK,
                    "ALTER TABLE app.item\n  DROP CONSTRAINT IF EXISTS fk_item_parent",
                    kind="drop_constraint",
                    retry=True,
                    tx=True,
                ),
            ),
            id="drop-constraint-explicit-schema",
        ),
    ],
)
def test_constraint_ops_hazards_locks_and_steps(
    op: pgdm.MigrationOp,
    online: bool,
    is_new_table: bool,
    expected_hazards: tuple[HazardSpec, ...],
    expected_steps: tuple[StepSpec, ...],
) -> None:
    assert hz_tuples(op, is_new_table=is_new_table) == expected_hazards
    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=base_tbl("item", schema="app")), op) if is_new_table else (op,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=online)
    assert_steps(plan.steps[1:] if is_new_table else plan.steps, expected_steps)


def test_constraint_ops_dependencies_ident_hazards_and_validation() -> None:
    known = {"app.item": {"item_id", "parent_id", "code", "qty", "span", "active"}}
    assert pgdm.AddForeignKey(table="app.item", fk=_SAMPLE_FK).requires(
        "app", known_cols_by_table=known
    ) == frozenset(
        {
            dep("extensions", "", ""),
            dep("table", "app", "item"),
            dep("table", "core", "parent"),
            absent("constraint", "app", "item", "fk_item_parent"),
            dep("unique", "core", "parent", "parent_id"),
            absent("pk", "core", "parent"),
            dep("col", "app", "item", "parent_id"),
            dep("col_type", "app", "item", "parent_id"),
            dep("col", "core", "parent", "parent_id"),
            dep("col_type", "core", "parent", "parent_id"),
        }
    )
    assert pgdm.AddCheck(table="app.item", check=_SAMPLE_CHK).requires(
        "app", known_cols_by_table=known
    ) == frozenset(
        {
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "ck_item_qty"),
            dep("col", "app", "item", "qty"),
            dep("col_type", "app", "item", "qty"),
        }
    )
    add_uq = pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ)
    assert add_uq.provides("app") == frozenset({dep("unique", "app", "item", "code")})
    assert add_uq.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "uq_item_code"),
            dep("col", "app", "item", "code"),
            dep("col_type", "app", "item", "code"),
        }
    )
    add_pk = pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",))
    assert add_pk.provides("app") == frozenset(
        {dep("unique", "app", "item", "item_id"), dep("pk", "app", "item")}
    )
    assert add_pk.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            absent("pk", "app", "item"),
            absent("constraint", "app", "item", "pk_item"),
            dep("col", "app", "item", "item_id"),
            dep("col_type", "app", "item", "item_id"),
        }
    )
    add_temp = pgdm.AddTemporalConstraint(table="app.item", temporal=_SAMPLE_TEMP)
    assert add_temp.provides("app") == frozenset({dep("unique", "app", "item", "code,span")})
    assert add_temp.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("extensions", "", ""),
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "tq_item_span"),
            dep("col", "app", "item", "code"),
            dep("col_type", "app", "item", "code"),
            dep("col", "app", "item", "span"),
            dep("col_type", "app", "item", "span"),
        }
    )
    add_ex = pgdm.AddExclude(table="app.item", exclude=_SAMPLE_EX)
    assert add_ex.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("extensions", "", ""),
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "ex_item_span"),
            dep("col", "app", "item", "code"),
            dep("col_type", "app", "item", "code"),
            dep("col", "app", "item", "span"),
            dep("col_type", "app", "item", "span"),
            dep("col", "app", "item", "active"),
            dep("col_type", "app", "item", "active"),
        }
    )

    cur_tbl = pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(col("item_id", primary_key=True), col("parent_id"), col("code", "text")),
        primary_key_columns=("item_id",),
        primary_key_name="pk_item_custom",
        foreign_keys=(_SAMPLE_FK,),
        unique_constraints=(_SAMPLE_UQ,),
        excludes=(_SAMPLE_EX,),
    )
    cur_snap = pgdm.SchemaSnapshot(schema="app", tables={"item": cur_tbl})
    assert pgdm.DropConstraint(table="app.item", name="fk_item_parent").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            absent("constraint", "app", "item", "fk_item_parent"),
            absent("incoming_fk", "core", "parent"),
            absent("col_dep", "app", "item", "parent_id"),
        }
    )
    assert pgdm.DropConstraint(table="app.item", name="uq_item_code").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            absent("constraint", "app", "item", "uq_item_code"),
            absent("col_dep", "app", "item", "code"),
        }
    )
    assert pgdm.DropConstraint(table="app.item", name="ex_item_span").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            absent("constraint", "app", "item", "ex_item_span"),
            absent("col_dep", "app", "item", "code"),
            absent("col_dep", "app", "item", "span"),
        }
    )
    drop_pk = pgdm.DropConstraint(
        table="app.item", name="pk_item_custom", constraint_kind=ConstraintKind.PK
    )
    assert drop_pk.provides("app", current=cur_snap) == frozenset(
        {absent("constraint", "app", "item", "pk_item_custom"), absent("pk", "app", "item")}
    )
    assert drop_pk.requires("app", known_cols_by_table={}) == frozenset(
        {absent("incoming_fk", "app", "item")}
    )
    assert pgdm.DropConstraint(table="app.missing", name="fk_x").provides(
        "app", current=cur_snap
    ) == frozenset({absent("constraint", "app", "missing", "fk_x")})

    long_name = "c" * 64
    for long_op in (
        pgdm.AddForeignKey(
            table="app.item",
            fk=pgdm.FkSnapshot(
                name=long_name,
                columns=("parent_id",),
                ref_table="parent",
                ref_columns=("parent_id",),
            ),
        ),
        pgdm.AddCheck(
            table="app.item", check=pgdm.CheckSnapshot(name=long_name, expr_sql="qty > 0")
        ),
        pgdm.AddUnique(
            table="app.item", unique=pgdm.UniqueSnapshot(name=long_name, columns=("code",))
        ),
        pgdm.AddPrimaryKey(table="app.item", name=long_name, columns=("item_id",)),
        pgdm.AddTemporalConstraint(
            table="app.item",
            temporal=pgdm.TemporalSnapshot(
                name=long_name, columns=("code",), range_column="span", is_primary_key=False
            ),
        ),
        pgdm.AddExclude(
            table="app.item",
            exclude=pgdm.ExcludeSnapshot(name=long_name, elements=(("code", "="),)),
        ),
    ):
        assert hz_tuples(long_op) == ((BRK, "identifier_too_long", "app.item"),)

    with pytest.raises(ValueError, match="non-empty index name"):
        pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ, using_index="   ")
    with pytest.raises(TypeError, match="constraint_kind"):
        pgdm.DropConstraint(
            table="app.item",
            name="ck_x",
            constraint_kind="check",  # ty: ignore[invalid-argument-type]
        )


def test_diff_named_constraints_and_indexes_exact_order() -> None:
    """Pin exact op list & ordering across all 6 named diff kinds (FK/check/idx/uq/temp/excl)."""
    cols = (
        pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
        pgdm.ColumnSnapshot(name="a_id", pg_type="bigint"),
        pgdm.ColumnSnapshot(name="b_id", pg_type="bigint"),
        pgdm.ColumnSnapshot(name="c_id", pg_type="bigint"),
        pgdm.ColumnSnapshot(name="d_id", pg_type="bigint"),
        pgdm.ColumnSnapshot(name="e_id", pg_type="bigint"),
        pgdm.ColumnSnapshot(name="qty", pg_type="integer"),
        pgdm.ColumnSnapshot(name="span", pg_type="daterange"),
    )

    def _tbl(**kw: object) -> pgdm.TableSnapshot:
        return pgdm.TableSnapshot(
            name="item",
            schema="app",
            columns=cols,
            primary_key_columns=("item_id",),
            **kw,  # ty: ignore[invalid-argument-type]
        )

    def _diff(
        cur_t: pgdm.TableSnapshot,
        des_t: pgdm.TableSnapshot,
        canon_t: pgdm.TableSnapshot | None = None,
    ) -> list[object]:
        return list(
            pgdm.diff_snapshots(
                pgdm.SchemaSnapshot(schema="app", tables={"item": cur_t}),
                pgdm.SchemaSnapshot(schema="app", tables={"item": des_t}),
                canonical_desired=(
                    pgdm.SchemaSnapshot(schema="app", tables={"item": canon_t})
                    if canon_t is not None
                    else None
                ),
            )
        )

    # 1. Foreign keys: unchanged+validate, renamed+enforce, changed, dropped, preserved,
    #    two identical defs under different names, added.
    fk_same = pgdm.FkSnapshot(
        name="fk_same", columns=("a_id",), ref_table="p", ref_columns=("id",), validated=False
    )
    fk_same_des = pgdm.FkSnapshot(
        name="fk_same", columns=("a_id",), ref_table="p", ref_columns=("id",), validated=True
    )
    fk_ren_cur = pgdm.FkSnapshot(
        name="fk_old", columns=("b_id",), ref_table="p", ref_columns=("id",), enforced=False
    )
    fk_ren_des = pgdm.FkSnapshot(
        name="fk_new", columns=("b_id",), ref_table="p", ref_columns=("id",), enforced=True
    )
    fk_chg_cur = pgdm.FkSnapshot(
        name="fk_chg", columns=("c_id",), ref_table="p", ref_columns=("id",), on_delete="RESTRICT"
    )
    fk_chg_des = pgdm.FkSnapshot(
        name="fk_chg", columns=("c_id",), ref_table="p", ref_columns=("id",), on_delete="CASCADE"
    )
    fk_drop = pgdm.FkSnapshot(name="fk_drop", columns=("d_id",), ref_table="p", ref_columns=("id",))
    fk_keep = pgdm.FkSnapshot(name="fk_keep", columns=("e_id",), ref_table="p", ref_columns=("id",))
    fk_dup_cur1 = pgdm.FkSnapshot(
        name="fk_dup_a", columns=("a_id", "b_id"), ref_table="p", ref_columns=("id", "id")
    )
    fk_dup_cur2 = pgdm.FkSnapshot(
        name="fk_dup_b", columns=("a_id", "b_id"), ref_table="p", ref_columns=("id", "id")
    )
    fk_dup_des = pgdm.FkSnapshot(
        name="fk_dup_r", columns=("a_id", "b_id"), ref_table="p", ref_columns=("id", "id")
    )
    fk_add = pgdm.FkSnapshot(name="fk_add", columns=("qty",), ref_table="p", ref_columns=("id",))
    fk_ops = _diff(
        _tbl(
            foreign_keys=(
                fk_same,
                fk_ren_cur,
                fk_chg_cur,
                fk_drop,
                fk_keep,
                fk_dup_cur1,
                fk_dup_cur2,
            )
        ),
        _tbl(
            foreign_keys=(fk_same_des, fk_ren_des, fk_chg_des, fk_dup_des, fk_add),
            preserved_constraints=("fk_keep",),
        ),
    )
    assert fk_ops == [
        pgdm.ValidateConstraint(table="item", name="fk_same"),
        pgdm.RenameConstraint(table="item", old_name="fk_old", new_name="fk_new"),
        pgdm.AlterConstraintEnforced(table="item", name="fk_new", enforced=True),
        pgdm.RenameConstraint(table="item", old_name="fk_dup_a", new_name="fk_dup_r"),
        pgdm.DropConstraint(table="item", name="fk_chg", constraint_kind=ConstraintKind.FK),
        pgdm.DropConstraint(table="item", name="fk_drop", constraint_kind=ConstraintKind.FK),
        pgdm.DropConstraint(table="item", name="fk_dup_b", constraint_kind=ConstraintKind.FK),
        pgdm.AddForeignKey(table="item", fk=fk_chg_des),
        pgdm.AddForeignKey(table="item", fk=fk_add),
    ]

    # 2. Checks: canonical match+validate, renamed, enforced-change -> drop+add, dropped,
    #    preserved, duplicate defs, added.
    ck_same = pgdm.CheckSnapshot(name="ck_same", expr_sql="(qty > 0)", validated=False)
    ck_same_des = pgdm.CheckSnapshot(name="ck_same", expr_sql="qty > 0", validated=True)
    ck_same_can = pgdm.CheckSnapshot(name="ck_same", expr_sql="(qty > 0)", validated=True)
    ck_ren_cur = pgdm.CheckSnapshot(name="ck_old", expr_sql="a_id > 0", validated=False)
    ck_ren_des = pgdm.CheckSnapshot(name="ck_new", expr_sql="a_id > 0", validated=True)
    ck_enf_cur = pgdm.CheckSnapshot(name="ck_enf", expr_sql="b_id > 0", enforced=False)
    ck_enf_des = pgdm.CheckSnapshot(name="ck_enf", expr_sql="b_id > 0", enforced=True)
    ck_drop = pgdm.CheckSnapshot(name="ck_drop", expr_sql="c_id > 0")
    ck_keep = pgdm.CheckSnapshot(name="ck_keep", expr_sql="d_id > 0")
    ck_dup1 = pgdm.CheckSnapshot(name="ck_dup1", expr_sql="e_id > 0")
    ck_dup2 = pgdm.CheckSnapshot(name="ck_dup2", expr_sql="e_id > 0")
    ck_dup_des = pgdm.CheckSnapshot(name="ck_dup_r", expr_sql="e_id > 0")
    ck_add = pgdm.CheckSnapshot(name="ck_add", expr_sql="qty < 100")
    ck_ops = _diff(
        _tbl(checks=(ck_same, ck_ren_cur, ck_enf_cur, ck_drop, ck_keep, ck_dup1, ck_dup2)),
        _tbl(
            checks=(ck_same_des, ck_ren_des, ck_enf_des, ck_dup_des, ck_add),
            preserved_constraints=("ck_keep",),
        ),
        _tbl(checks=(ck_same_can, ck_ren_des, ck_enf_des, ck_dup_des, ck_add)),
    )
    assert ck_ops == [
        pgdm.ValidateConstraint(table="item", name="ck_same"),
        pgdm.RenameConstraint(table="item", old_name="ck_old", new_name="ck_new"),
        pgdm.ValidateConstraint(table="item", name="ck_new"),
        pgdm.RenameConstraint(table="item", old_name="ck_dup1", new_name="ck_dup_r"),
        pgdm.DropConstraint(table="item", name="ck_enf", constraint_kind=ConstraintKind.CHECK),
        pgdm.DropConstraint(table="item", name="ck_drop", constraint_kind=ConstraintKind.CHECK),
        pgdm.DropConstraint(table="item", name="ck_dup2", constraint_kind=ConstraintKind.CHECK),
        pgdm.AddCheck(table="item", check=ck_enf_des),
        pgdm.AddCheck(table="item", check=ck_add),
    ]

    # 3. Indexes: invalid dropped first & rebuilt, unchanged, renamed, changed, dropped, dup, added.
    ix_inv = pgdm.IndexSnapshot(name="ix_inv", columns=("a_id",), valid=False)
    ix_inv_des = pgdm.IndexSnapshot(name="ix_inv", columns=("a_id",), valid=True)
    ix_same = pgdm.IndexSnapshot(name="ix_same", columns=("b_id",))
    ix_ren_cur = pgdm.IndexSnapshot(name="ix_old", columns=("c_id",))
    ix_ren_des = pgdm.IndexSnapshot(name="ix_new", columns=("c_id",))
    ix_chg_cur = pgdm.IndexSnapshot(name="ix_chg", columns=("d_id",), unique=False)
    ix_chg_des = pgdm.IndexSnapshot(name="ix_chg", columns=("d_id",), unique=True)
    ix_drop = pgdm.IndexSnapshot(name="ix_drop", columns=("e_id",))
    ix_dup1 = pgdm.IndexSnapshot(name="ix_dup1", columns=("qty",))
    ix_dup2 = pgdm.IndexSnapshot(name="ix_dup2", columns=("qty",))
    ix_dup_des = pgdm.IndexSnapshot(name="ix_dup_r", columns=("qty",))
    ix_add = pgdm.IndexSnapshot(name="ix_add", columns=("a_id", "b_id"))
    ix_ops = _diff(
        _tbl(indexes=(ix_inv, ix_same, ix_ren_cur, ix_chg_cur, ix_drop, ix_dup1, ix_dup2)),
        _tbl(indexes=(ix_inv_des, ix_same, ix_ren_des, ix_chg_des, ix_dup_des, ix_add)),
    )
    assert ix_ops == [
        pgdm.DropIndex(table="item", name="ix_inv", partitioned=False),
        pgdm.RenameIndex(table="item", old_name="ix_old", new_name="ix_new"),
        pgdm.RenameIndex(table="item", old_name="ix_dup1", new_name="ix_dup_r"),
        pgdm.DropIndex(table="item", name="ix_chg", partitioned=False),
        pgdm.CreateIndex(table="item", index=ix_inv_des, partitioned=False),
        pgdm.CreateIndex(table="item", index=ix_chg_des, partitioned=False),
        pgdm.CreateIndex(table="item", index=ix_add, partitioned=False),
        pgdm.DropIndex(table="item", name="ix_drop", partitioned=False),
        pgdm.DropIndex(table="item", name="ix_dup2", partitioned=False),
    ]

    # 4. Uniques, temporals, excludes: unchanged, renamed, changed, dropped, preserved, dup, added.
    uq_same = pgdm.UniqueSnapshot(name="uq_same", columns=("a_id",))
    uq_ren_cur = pgdm.UniqueSnapshot(name="uq_old", columns=("b_id",))
    uq_ren_des = pgdm.UniqueSnapshot(name="uq_new", columns=("b_id",))
    uq_chg_cur = pgdm.UniqueSnapshot(name="uq_chg", columns=("c_id",), nulls_not_distinct=False)
    uq_chg_des = pgdm.UniqueSnapshot(name="uq_chg", columns=("c_id",), nulls_not_distinct=True)
    uq_drop = pgdm.UniqueSnapshot(name="uq_drop", columns=("d_id",))
    uq_keep = pgdm.UniqueSnapshot(name="uq_keep", columns=("e_id",))
    uq_dup1 = pgdm.UniqueSnapshot(name="uq_dup1", columns=("qty",))
    uq_dup2 = pgdm.UniqueSnapshot(name="uq_dup2", columns=("qty",))
    uq_dup_des = pgdm.UniqueSnapshot(name="uq_dup_r", columns=("qty",))
    uq_add = pgdm.UniqueSnapshot(name="uq_add", columns=("a_id", "b_id"))
    assert _diff(
        _tbl(
            unique_constraints=(uq_same, uq_ren_cur, uq_chg_cur, uq_drop, uq_keep, uq_dup1, uq_dup2)
        ),
        _tbl(
            unique_constraints=(uq_same, uq_ren_des, uq_chg_des, uq_dup_des, uq_add),
            preserved_constraints=("uq_keep",),
        ),
    ) == [
        pgdm.RenameConstraint(table="item", old_name="uq_old", new_name="uq_new"),
        pgdm.RenameConstraint(table="item", old_name="uq_dup1", new_name="uq_dup_r"),
        pgdm.DropConstraint(table="item", name="uq_chg", constraint_kind=ConstraintKind.UNIQUE),
        pgdm.AddUnique(table="item", unique=uq_chg_des, transactional_only=False),
        pgdm.AddUnique(table="item", unique=uq_add, transactional_only=False),
        pgdm.DropConstraint(table="item", name="uq_drop", constraint_kind=ConstraintKind.UNIQUE),
        pgdm.DropConstraint(table="item", name="uq_dup2", constraint_kind=ConstraintKind.UNIQUE),
    ]

    tq_same = pgdm.TemporalSnapshot(name="tq_same", columns=("a_id",), range_column="span")
    tq_ren_cur = pgdm.TemporalSnapshot(name="tq_old", columns=("b_id",), range_column="span")
    tq_ren_des = pgdm.TemporalSnapshot(name="tq_new", columns=("b_id",), range_column="span")
    tq_chg_cur = pgdm.TemporalSnapshot(name="tq_chg", columns=("c_id",), range_column="span")
    tq_chg_des = pgdm.TemporalSnapshot(name="tq_chg", columns=("c_id", "qty"), range_column="span")
    tq_drop = pgdm.TemporalSnapshot(name="tq_drop", columns=("d_id",), range_column="span")
    tq_keep = pgdm.TemporalSnapshot(name="tq_keep", columns=("e_id",), range_column="span")
    tq_dup1 = pgdm.TemporalSnapshot(name="tq_dup1", columns=("qty",), range_column="span")
    tq_dup2 = pgdm.TemporalSnapshot(name="tq_dup2", columns=("qty",), range_column="span")
    tq_dup_des = pgdm.TemporalSnapshot(name="tq_dup_r", columns=("qty",), range_column="span")
    tq_add = pgdm.TemporalSnapshot(name="tq_add", columns=("a_id", "b_id"), range_column="span")
    assert _diff(
        _tbl(
            temporal_constraints=(
                tq_same,
                tq_ren_cur,
                tq_chg_cur,
                tq_drop,
                tq_keep,
                tq_dup1,
                tq_dup2,
            )
        ),
        _tbl(
            temporal_constraints=(tq_same, tq_ren_des, tq_chg_des, tq_dup_des, tq_add),
            preserved_constraints=("tq_keep",),
        ),
    ) == [
        pgdm.RenameConstraint(table="item", old_name="tq_old", new_name="tq_new"),
        pgdm.RenameConstraint(table="item", old_name="tq_dup1", new_name="tq_dup_r"),
        pgdm.DropConstraint(table="item", name="tq_chg", constraint_kind=ConstraintKind.TEMPORAL),
        pgdm.DropConstraint(table="item", name="tq_drop", constraint_kind=ConstraintKind.TEMPORAL),
        pgdm.DropConstraint(table="item", name="tq_dup2", constraint_kind=ConstraintKind.TEMPORAL),
        pgdm.AddTemporalConstraint(table="item", temporal=tq_chg_des),
        pgdm.AddTemporalConstraint(table="item", temporal=tq_add),
    ]

    ex_same = pgdm.ExcludeSnapshot(name="ex_same", elements=(("a_id", "="), ("span", "&&")))
    ex_ren_cur = pgdm.ExcludeSnapshot(name="ex_old", elements=(("b_id", "="), ("span", "&&")))
    ex_ren_des = pgdm.ExcludeSnapshot(name="ex_new", elements=(("b_id", "="), ("span", "&&")))
    ex_chg_cur = pgdm.ExcludeSnapshot(
        name="ex_chg", elements=(("c_id", "="), ("span", "&&")), where_sql="qty > 0"
    )
    ex_chg_des = pgdm.ExcludeSnapshot(
        name="ex_chg", elements=(("c_id", "="), ("span", "&&")), where_sql="qty > 1"
    )
    ex_drop = pgdm.ExcludeSnapshot(name="ex_drop", elements=(("d_id", "="), ("span", "&&")))
    ex_keep = pgdm.ExcludeSnapshot(name="ex_keep", elements=(("e_id", "="), ("span", "&&")))
    ex_dup1 = pgdm.ExcludeSnapshot(name="ex_dup1", elements=(("qty", "="), ("span", "&&")))
    ex_dup2 = pgdm.ExcludeSnapshot(name="ex_dup2", elements=(("qty", "="), ("span", "&&")))
    ex_dup_des = pgdm.ExcludeSnapshot(name="ex_dup_r", elements=(("qty", "="), ("span", "&&")))
    ex_add = pgdm.ExcludeSnapshot(
        name="ex_add", elements=(("a_id", "="), ("b_id", "="), ("span", "&&"))
    )
    assert _diff(
        _tbl(excludes=(ex_same, ex_ren_cur, ex_chg_cur, ex_drop, ex_keep, ex_dup1, ex_dup2)),
        _tbl(
            excludes=(ex_same, ex_ren_des, ex_chg_des, ex_dup_des, ex_add),
            preserved_constraints=("ex_keep",),
        ),
    ) == [
        pgdm.RenameConstraint(table="item", old_name="ex_old", new_name="ex_new"),
        pgdm.RenameConstraint(table="item", old_name="ex_dup1", new_name="ex_dup_r"),
        pgdm.DropConstraint(table="item", name="ex_chg", constraint_kind=ConstraintKind.EXCLUDE),
        pgdm.DropConstraint(table="item", name="ex_drop", constraint_kind=ConstraintKind.EXCLUDE),
        pgdm.DropConstraint(table="item", name="ex_dup2", constraint_kind=ConstraintKind.EXCLUDE),
        pgdm.AddExclude(table="item", exclude=ex_chg_des),
        pgdm.AddExclude(table="item", exclude=ex_add),
    ]
