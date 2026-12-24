"""Table-driven mutation-hardening contracts for constraint migration ops."""

import pytest

import pgdorm.migrate as pgdm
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
                (
                    "add_foreign_key",
                    pgdm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "NOT VALID",
                ),
                (
                    "validate_constraint",
                    pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    True,
                    True,
                    "VALIDATE CONSTRAINT fk_item_parent",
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
                (
                    "add_foreign_key",
                    pgdm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    False,
                    True,
                    "REFERENCES core.parent (parent_id)",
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
                (
                    "add_check",
                    pgdm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "CHECK (qty > 0) NOT VALID",
                ),
                (
                    "validate_constraint",
                    pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    True,
                    True,
                    "VALIDATE CONSTRAINT ck_item_qty",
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
                (
                    "add_check",
                    pgdm.LockMode.SHARE_ROW_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    False,
                    True,
                    "ADD CONSTRAINT ck_item_qty CHECK (qty > 0)",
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
                (
                    "create_index",
                    pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    False,
                    False,
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_item_code",
                ),
                (
                    "add_unique",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    True,
                    True,
                    "UNIQUE USING INDEX uq_item_code",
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
                (
                    "add_unique",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    True,
                    True,
                    "UNIQUE USING INDEX ix_existing_uq",
                ),
            ),
            id="add-unique-using-index",
        ),
        pytest.param(
            pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ, transactional_only=True),
            True,
            False,
            ((pgdm.HazardLevel.LOCK_SENSITIVE, "partitioned_unique_lock", "app.item"),),
            (
                (
                    "add_unique",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    False,
                    False,
                    True,
                    "UNIQUE NULLS NOT DISTINCT (code)",
                ),
            ),
            id="add-unique-transactional-only",
        ),
        pytest.param(
            pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",)),
            True,
            False,
            (),
            (
                (
                    "add_primary_key",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "ADD CONSTRAINT pk_item PRIMARY KEY (item_id)",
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
                (
                    "add_primary_key",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    False,
                    False,
                    True,
                    "ADD CONSTRAINT pk_item PRIMARY KEY (item_id)",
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
                (
                    "add_temporal_constraint",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    True,
                    False,
                    True,
                    "ADD CONSTRAINT tq_item_span UNIQUE (code, span WITHOUT OVERLAPS)",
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
                (
                    "add_exclude",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    True,
                    False,
                    True,
                    "EXCLUDE USING gist (code WITH =, span WITH &&) WHERE (active)",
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
                (
                    "validate_constraint",
                    pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE,
                    pgdm.HazardLevel.SAFE,
                    False,
                    True,
                    True,
                    "VALIDATE CONSTRAINT ck_item_qty",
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
                (
                    "alter_constraint_enforced",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.LOCK_SENSITIVE,
                    True,
                    False,
                    True,
                    "ALTER CONSTRAINT fk_item_parent ENFORCED",
                ),
            ),
            id="alter-enforced-true",
        ),
        pytest.param(
            pgdm.AlterConstraintEnforced(table="app.item", name="fk_item_parent", enforced=False),
            True,
            False,
            ((pgdm.HazardLevel.BREAKING, "disable_constraint_enforcement", "app.item"),),
            (
                (
                    "alter_constraint_enforced",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
                    True,
                    False,
                    True,
                    "ALTER CONSTRAINT fk_item_parent NOT ENFORCED",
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
            ((pgdm.HazardLevel.BREAKING, "drop_constraint", "item"),),
            (
                (
                    "drop_constraint",
                    pgdm.LockMode.ACCESS_EXCLUSIVE,
                    pgdm.HazardLevel.BREAKING,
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
    op: pgdm.MigrationOp,
    online: bool,
    is_new_table: bool,
    expected_hazards: tuple[tuple[pgdm.HazardLevel, str, str], ...],
    expected_steps: tuple[tuple[str, pgdm.LockMode, pgdm.HazardLevel, bool, bool, bool, str], ...],
) -> None:
    assert tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=is_new_table)) == (
        expected_hazards
    )
    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=_base_tbl("item", schema="app")), op) if is_new_table else (op,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=online)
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
    assert pgdm.AddForeignKey(table="app.item", fk=_SAMPLE_FK).requires(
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
    assert pgdm.AddCheck(table="app.item", check=_SAMPLE_CHK).requires(
        "app", known_cols_by_table=known
    ) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("constraint", "app", "item", "ck_item_qty", DependencyState.ABSENT),
            _dep("col", "app", "item", "qty"),
        }
    )
    add_uq = pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ)
    assert add_uq.provides("app") == frozenset({_dep("unique", "app", "item", "code")})
    assert add_uq.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("constraint", "app", "item", "uq_item_code", DependencyState.ABSENT),
            _dep("col", "app", "item", "code"),
        }
    )
    add_pk = pgdm.AddPrimaryKey(table="app.item", name="pk_item", columns=("item_id",))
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
    add_temp = pgdm.AddTemporalConstraint(table="app.item", temporal=_SAMPLE_TEMP)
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
    add_ex = pgdm.AddExclude(table="app.item", exclude=_SAMPLE_EX)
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

    cur_tbl = pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(_col("item_id", primary_key=True), _col("parent_id"), _col("code", "text")),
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
            _dep("constraint", "app", "item", "fk_item_parent", DependencyState.ABSENT),
            _dep("incoming_fk", "core", "parent", state=DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "parent_id", DependencyState.ABSENT),
        }
    )
    assert pgdm.DropConstraint(table="app.item", name="uq_item_code").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            _dep("constraint", "app", "item", "uq_item_code", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "code", DependencyState.ABSENT),
        }
    )
    assert pgdm.DropConstraint(table="app.item", name="ex_item_span").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            _dep("constraint", "app", "item", "ex_item_span", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "code", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "span", DependencyState.ABSENT),
        }
    )
    drop_pk = pgdm.DropConstraint(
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
    assert pgdm.DropConstraint(table="app.missing", name="fk_x").provides(
        "app", current=cur_snap
    ) == frozenset({_dep("constraint", "app", "missing", "fk_x", DependencyState.ABSENT)})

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
        hz = long_op.hazards(is_new_table=False)
        assert [(h.level, h.code, h.table) for h in hz] == [
            (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item")
        ]

    with pytest.raises(ValueError, match="non-empty index name"):
        pgdm.AddUnique(table="app.item", unique=_SAMPLE_UQ, using_index="   ")
    with pytest.raises(TypeError, match="constraint_kind"):
        pgdm.DropConstraint(
            table="app.item",
            name="ck_x",
            constraint_kind="check",  # ty: ignore[invalid-argument-type]
        )
