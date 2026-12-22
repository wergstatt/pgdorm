"""Table-driven mutation-hardening contracts for constraint migration ops."""

import pytest

import pgdorm.migrate as pgm
from pgdorm.enums import IndexMethod
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import ConstraintKind, DependencyState

pytestmark = pytest.mark.unit


def _dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def _col(name: str, pg_type: str = "bigint", *, primary_key: bool = False) -> pgm.ColumnSnapshot:
    return pgm.ColumnSnapshot(
        name=name, pg_type=pg_type, nullable=not primary_key, primary_key=primary_key
    )


def _base_tbl(name: str = "item", *, schema: str = "app") -> pgm.TableSnapshot:
    return pgm.TableSnapshot(
        name=name,
        schema=schema,
        columns=(_col(f"{name}_id", primary_key=True), _col("code", "text")),
        primary_key_columns=(f"{name}_id",),
    )


_SAMPLE_FK = pgm.FkSnapshot(
    name="fk_item_parent",
    columns=("parent_id",),
    ref_schema="core",
    ref_table="parent",
    ref_columns=("parent_id",),
)
_SAMPLE_CHK = pgm.CheckSnapshot(name="ck_item_qty", expr_sql="qty > 0")
_SAMPLE_UQ = pgm.UniqueSnapshot(name="uq_item_code", columns=("code",), nulls_not_distinct=True)
_SAMPLE_TEMP = pgm.TemporalSnapshot(
    name="tq_item_span", columns=("code",), range_column="span", is_primary_key=False
)
_SAMPLE_EX = pgm.ExcludeSnapshot(
    name="ex_item_span",
    using=IndexMethod.GIST,
    elements=(("code", "="), ("span", "&&")),
    where_sql="active",
)


@pytest.mark.parametrize(
    ("op", "online", "is_new_table", "expected_hazards", "expected_steps"),
    [
        pytest.param(
            pgm.AddForeignKey(table="app.item", fk=_SAMPLE_FK),
            True,
            False,
            (),
            (
                (
                    "add_foreign_key",
                    pgm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "NOT VALID",
                ),
                (
                    "validate_constraint",
                    pgm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    False,
                    True,
                    True,
                    "VALIDATE CONSTRAINT fk_item_parent",
                ),
            ),
            id="add-fk-online-two-phase",
        ),
        pytest.param(
            pgm.AddForeignKey(table="app.item", fk=_SAMPLE_FK),
            False,
            False,
            (),
            (
                (
                    "add_foreign_key",
                    pgm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    False,
                    False,
                    True,
                    "REFERENCES core.parent (parent_id)",
                ),
            ),
            id="add-fk-offline",
        ),
        pytest.param(
            pgm.AddCheck(table="app.item", check=_SAMPLE_CHK),
            True,
            False,
            (),
            (
                (
                    "add_check",
                    pgm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "CHECK (qty > 0) NOT VALID",
                ),
                (
                    "validate_constraint",
                    pgm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    False,
                    True,
                    True,
                    "VALIDATE CONSTRAINT ck_item_qty",
                ),
            ),
            id="add-check-online-two-phase",
        ),
        pytest.param(
            pgm.AddCheck(table="app.item", check=_SAMPLE_CHK),
            False,
            False,
            (),
            (
                (
                    "add_check",
                    pgm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    False,
                    False,
                    True,
                    "ADD CONSTRAINT ck_item_qty CHECK (qty > 0)",
                ),
            ),
            id="add-check-offline",
        ),
        pytest.param(
            pgm.AddUnique(table="app.item", unique=_SAMPLE_UQ),
            True,
            False,
            (),
            (
                (
                    "create_index",
                    pgm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    False,
                    False,
                    False,
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_item_code",
                ),
                (
                    "add_unique",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    True,
                    True,
                    "UNIQUE USING INDEX uq_item_code",
                ),
            ),
            id="add-unique-online-concurrent",
        ),
        pytest.param(
            pgm.AddUnique(table="app.item", unique=_SAMPLE_UQ, using_index="ix_existing_uq"),
            True,
            False,
            (),
            (
                (
                    "add_unique",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    True,
                    True,
                    "UNIQUE USING INDEX ix_existing_uq",
                ),
            ),
            id="add-unique-using-index",
        ),
        pytest.param(
            pgm.AddUnique(table="app.item", unique=_SAMPLE_UQ, transactional_only=True),
            True,
            False,
            ((pgm.HazardLevel.LOCK_SENSITIVE, "partitioned_unique_lock", "app.item"),),
            (
                (
                    "add_unique",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    False,
                    False,
                    True,
                    "UNIQUE NULLS NOT DISTINCT (code)",
                ),
            ),
            id="add-unique-transactional-only",
        ),
        pytest.param(
            pgm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",)),
            True,
            False,
            (),
            (
                (
                    "add_primary_key",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "ADD CONSTRAINT pk_item PRIMARY KEY (item_id)",
                ),
            ),
            id="add-pk-existing",
        ),
        pytest.param(
            pgm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",)),
            True,
            True,
            (),
            (
                (
                    "add_primary_key",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    False,
                    False,
                    True,
                    "ADD CONSTRAINT pk_item PRIMARY KEY (item_id)",
                ),
            ),
            id="add-pk-new-table",
        ),
        pytest.param(
            pgm.AddTemporalConstraint(table="app.item", temporal=_SAMPLE_TEMP),
            True,
            False,
            (),
            (
                (
                    "add_temporal_constraint",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    True,
                    False,
                    True,
                    "ADD CONSTRAINT tq_item_span UNIQUE (code, span WITHOUT OVERLAPS)",
                ),
            ),
            id="add-temporal",
        ),
        pytest.param(
            pgm.AddExclude(table="app.item", exclude=_SAMPLE_EX),
            True,
            False,
            (),
            (
                (
                    "add_exclude",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    True,
                    False,
                    True,
                    "EXCLUDE USING gist (code WITH =, span WITH &&) WHERE (active)",
                ),
            ),
            id="add-exclude",
        ),
        pytest.param(
            pgm.ValidateConstraint(table="app.item", name="ck_item_qty"),
            True,
            False,
            (),
            (
                (
                    "validate_constraint",
                    pgm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgm.HazardLevel.SAFE,
                    False,
                    True,
                    True,
                    "VALIDATE CONSTRAINT ck_item_qty",
                ),
            ),
            id="validate-constraint",
        ),
        pytest.param(
            pgm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=True),
            True,
            False,
            (),
            (
                (
                    "alter_constraint_enforced",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "ALTER CONSTRAINT fk_item_parent ENFORCED",
                ),
            ),
            id="alter-enforced-true",
        ),
        pytest.param(
            pgm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=False),
            True,
            False,
            ((pgm.HazardLevel.BREAKING, "disable_constraint_enforcement", "app.item"),),
            (
                (
                    "alter_constraint_enforced",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.BREAKING,
                    True,
                    False,
                    True,
                    "ALTER CONSTRAINT fk_item_parent NOT ENFORCED",
                ),
            ),
            id="alter-enforced-false",
        ),
        pytest.param(
            pgm.DropConstraint(
                table="item", schema="app", name="fk_item_parent", constraint_kind=ConstraintKind.FK
            ),
            True,
            False,
            ((pgm.HazardLevel.BREAKING, "drop_constraint", "item"),),
            (
                (
                    "drop_constraint",
                    pgm.LockMode.ACCESS_EXCLUSIVE,
                    pgm.HazardLevel.BREAKING,
                    True,
                    False,
                    True,
                    "ALTER TABLE app.item\n  DROP CONSTRAINT IF EXISTS fk_item_parent",
                ),
            ),
            id="drop-constraint-explicit-schema",
        ),
    ],
)
def test_constraint_ops_hazards_locks_and_steps(
    op: pgm.MigrationOp,
    online: bool,
    is_new_table: bool,
    expected_hazards: tuple[tuple[pgm.HazardLevel, str, str], ...],
    expected_steps: tuple[tuple[str, pgm.LockMode, pgm.HazardLevel, bool, bool, bool, str], ...],
) -> None:
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=is_new_table)) == (
        expected_hazards
    )
    ops: tuple[pgm.MigrationOp, ...] = (
        (pgm.CreateTable(table=_base_tbl("item", schema="app")), op) if is_new_table else (op,)
    )
    plan = pgm.compile_plan(ops, schema="app", online=online)
    emitted = plan.steps[1:] if is_new_table else plan.steps
    assert len(emitted) == len(expected_steps)
    for step, (kind, lock, h_lvl, retry, sep_tx, transactional, sql_frag) in zip(
        emitted, expected_steps, strict=True
    ):
        assert step.op_kind == kind
        assert step.lock_mode is lock
        assert step.hazard_level is h_lvl
        assert step.retry_on_lock_timeout is retry
        assert step.separate_tx is sep_tx
        assert step.transactional is transactional
        assert step.sql is not None
        assert sql_frag in step.sql


def test_constraint_ops_dependencies_ident_hazards_and_validation() -> None:
    known = {"app.item": {"item_id", "parent_id", "code", "qty", "span", "active"}}
    assert pgm.AddForeignKey(table="app.item", fk=_SAMPLE_FK).requires(
        "app", known_cols_by_table=known
    ) == frozenset(
        {
            _dep("extensions", "", ""),
            _dep("table", "app", "item"),
            _dep("table", "core", "parent"),
            _dep("constraint", "app", "item", "fk_item_parent", DependencyState.ABSENT),
            _dep("unique", "core", "parent", "parent_id"),
            _dep("pk", "core", "parent", state=DependencyState.ABSENT),
            _dep("col", "app", "item", "parent_id"),
            _dep("col", "core", "parent", "parent_id"),
        }
    )
    assert pgm.AddCheck(table="app.item", check=_SAMPLE_CHK).requires(
        "app", known_cols_by_table=known
    ) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("constraint", "app", "item", "ck_item_qty", DependencyState.ABSENT),
            _dep("col", "app", "item", "qty"),
        }
    )
    add_uq = pgm.AddUnique(table="app.item", unique=_SAMPLE_UQ)
    assert add_uq.provides("app") == frozenset({_dep("unique", "app", "item", "code")})
    assert add_uq.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("constraint", "app", "item", "uq_item_code", DependencyState.ABSENT),
            _dep("col", "app", "item", "code"),
        }
    )
    add_pk = pgm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",))
    assert add_pk.provides("app") == frozenset(
        {_dep("unique", "app", "item", "item_id"), _dep("pk", "app", "item")}
    )
    assert add_pk.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("pk", "app", "item", state=DependencyState.ABSENT),
            _dep("constraint", "app", "item", "pk_item", DependencyState.ABSENT),
            _dep("col", "app", "item", "item_id"),
        }
    )
    add_temp = pgm.AddTemporalConstraint(table="app.item", temporal=_SAMPLE_TEMP)
    assert add_temp.provides("app") == frozenset({_dep("unique", "app", "item", "code,span")})
    assert add_temp.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("extensions", "", ""),
            _dep("table", "app", "item"),
            _dep("constraint", "app", "item", "tq_item_span", DependencyState.ABSENT),
            _dep("col", "app", "item", "code"),
            _dep("col", "app", "item", "span"),
        }
    )
    add_ex = pgm.AddExclude(table="app.item", exclude=_SAMPLE_EX)
    assert add_ex.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("extensions", "", ""),
            _dep("table", "app", "item"),
            _dep("constraint", "app", "item", "ex_item_span", DependencyState.ABSENT),
            _dep("col", "app", "item", "code"),
            _dep("col", "app", "item", "span"),
            _dep("col", "app", "item", "active"),
        }
    )

    cur_tbl = pgm.TableSnapshot(
        name="item",
        schema="app",
        columns=(_col("item_id", primary_key=True), _col("parent_id"), _col("code", "text")),
        primary_key_columns=("item_id",),
        primary_key_name="pk_item_custom",
        foreign_keys=(_SAMPLE_FK,),
        unique_constraints=(_SAMPLE_UQ,),
        excludes=(_SAMPLE_EX,),
    )
    cur_snap = pgm.SchemaSnapshot(schema="app", tables={"item": cur_tbl})
    assert pgm.DropConstraint(table="app.item", name="fk_item_parent").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            _dep("constraint", "app", "item", "fk_item_parent", DependencyState.ABSENT),
            _dep("incoming_fk", "core", "parent", state=DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "parent_id", DependencyState.ABSENT),
        }
    )
    assert pgm.DropConstraint(table="app.item", name="uq_item_code").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            _dep("constraint", "app", "item", "uq_item_code", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "code", DependencyState.ABSENT),
        }
    )
    assert pgm.DropConstraint(table="app.item", name="ex_item_span").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            _dep("constraint", "app", "item", "ex_item_span", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "code", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "span", DependencyState.ABSENT),
        }
    )
    drop_pk = pgm.DropConstraint(
        table="app.item", name="pk_item_custom", constraint_kind=ConstraintKind.PK
    )
    assert drop_pk.provides("app", current=cur_snap) == frozenset(
        {
            _dep("constraint", "app", "item", "pk_item_custom", DependencyState.ABSENT),
            _dep("pk", "app", "item", state=DependencyState.ABSENT),
        }
    )
    assert drop_pk.requires("app", known_cols_by_table={}) == frozenset(
        {_dep("incoming_fk", "app", "item", state=DependencyState.ABSENT)}
    )
    assert pgm.DropConstraint(table="app.missing", name="fk_x").provides(
        "app", current=cur_snap
    ) == frozenset({_dep("constraint", "app", "missing", "fk_x", DependencyState.ABSENT)})

    long_name = "c" * 64
    for long_op in (
        pgm.AddForeignKey(
            table="app.item",
            fk=pgm.FkSnapshot(
                name=long_name,
                columns=("parent_id",),
                ref_table="parent",
                ref_columns=("parent_id",),
            ),
        ),
        pgm.AddCheck(table="app.item", check=pgm.CheckSnapshot(name=long_name, expr_sql="qty > 0")),
        pgm.AddUnique(
            table="app.item", unique=pgm.UniqueSnapshot(name=long_name, columns=("code",))
        ),
        pgm.AddPrimaryKey(table="app.item", name=long_name, columns=("item_id",)),
        pgm.AddTemporalConstraint(
            table="app.item",
            temporal=pgm.TemporalSnapshot(
                name=long_name, columns=("code",), range_column="span", is_primary_key=False
            ),
        ),
        pgm.AddExclude(
            table="app.item",
            exclude=pgm.ExcludeSnapshot(name=long_name, elements=(("code", "="),)),
        ),
    ):
        hz = long_op.hazards(is_new_table=False)
        assert [(h.level, h.code, h.table) for h in hz] == [
            (pgm.HazardLevel.BREAKING, "identifier_too_long", "app.item")
        ]

    with pytest.raises(ValueError, match="non-empty index name"):
        pgm.AddUnique(table="app.item", unique=_SAMPLE_UQ, using_index="   ")
    with pytest.raises(TypeError, match="constraint_kind"):
        pgm.DropConstraint(
            table="app.item",
            name="ck_x",
            constraint_kind="check",  # ty: ignore[invalid-argument-type]
        )
