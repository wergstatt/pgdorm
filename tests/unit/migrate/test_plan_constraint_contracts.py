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
            dep("col", "core", "parent", "parent_id"),
        }
    )
    assert pgdm.AddCheck(table="app.item", check=_SAMPLE_CHK).requires(
        "app", known_cols_by_table=known
    ) == frozenset(
        {
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "ck_item_qty"),
            dep("col", "app", "item", "qty"),
        }
    )
    add_uq = pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ)
    assert add_uq.provides("app") == frozenset({dep("unique", "app", "item", "code")})
    assert add_uq.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "uq_item_code"),
            dep("col", "app", "item", "code"),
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
            dep("col", "app", "item", "span"),
        }
    )
    add_ex = pgdm.AddExclude(table="app.item", exclude=_SAMPLE_EX)
    assert add_ex.requires("app", known_cols_by_table=known) == frozenset(
        {
            dep("extensions", "", ""),
            dep("table", "app", "item"),
            absent("constraint", "app", "item", "ex_item_span"),
            dep("col", "app", "item", "code"),
            dep("col", "app", "item", "span"),
            dep("col", "app", "item", "active"),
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
