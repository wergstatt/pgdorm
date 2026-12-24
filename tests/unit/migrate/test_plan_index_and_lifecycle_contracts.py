"""Table-driven mutation-hardening contracts for _ops_index and _ops_lifecycle."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import IndexOrder, UniqueNulls
from pgdorm.migrate._catalog import DdlAction
from pgdorm.migrate._plan import OperationDependency, PartitionSpec
from pgdorm.migrate.enums import DependencyState
from tests.test_support.dorm import DoorEvent, Room

pytestmark = pytest.mark.unit


def _dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = DependencyState.PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def _base_tbl(name: str = "item", *, schema: str = "app") -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name=name,
        schema=schema,
        columns=(
            pgdm.ColumnSnapshot(name=f"{name}_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="code", pg_type="text"),
            pgdm.ColumnSnapshot(name="note", pg_type="text"),
            pgdm.ColumnSnapshot(name="active", pg_type="boolean"),
        ),
        primary_key_columns=(f"{name}_id",),
    )


@pytest.mark.parametrize(
    ("decl_index", "expected_orders", "expected_opclasses", "has_exprs"),
    [
        pytest.param(
            pgd.Index(Room.number),
            (),
            (),
            False,
            id="plain-col-default-asc",
        ),
        pytest.param(
            pgd.Index(pgd.Index.asc(Room.number, nulls_first=True)),
            (IndexOrder.ASC_NULLS_FIRST,),
            (),
            False,
            id="asc-nulls-first",
        ),
        pytest.param(
            pgd.Index(pgd.Index.asc(Room.number, nulls_first=False, opclass="text_pattern_ops")),
            (),
            ("text_pattern_ops",),
            False,
            id="asc-with-opclass",
        ),
        pytest.param(
            pgd.Index(pgd.Index.desc(Room.max_guests, nulls_last=False)),
            (IndexOrder.DESC,),
            (),
            False,
            id="desc-default-nulls",
        ),
        pytest.param(
            pgd.Index(pgd.Index.desc(Room.max_guests, nulls_last=True)),
            (IndexOrder.DESC_NULLS_LAST,),
            (),
            False,
            id="desc-nulls-last",
        ),
        pytest.param(
            pgd.Index(
                pgd.func("lower", Room.number),
                pgd.Index.desc(
                    pgd.func("upper", Room.number), nulls_last=True, opclass="text_pattern_ops"
                ),
            ),
            (IndexOrder.ASC, IndexOrder.DESC_NULLS_LAST),
            (None, "text_pattern_ops"),
            True,
            id="expr-and-ordered-expr-with-opclass",
        ),
    ],
)
def test_create_index_declarative_coercion_matrix(
    decl_index: pgd.Index,
    expected_orders: tuple[IndexOrder, ...],
    expected_opclasses: tuple[str | None, ...],
    has_exprs: bool,
) -> None:
    op = pgdm.CreateIndex(table=Room, index=decl_index)
    assert op.index.valid is True
    assert op.index.column_orders == expected_orders
    assert op.index.opclasses == expected_opclasses
    assert bool(op.index.exprs) is has_exprs


def test_create_index_coercion_storage_params_include_where_and_requires() -> None:
    decl = pgd.Index(
        Room.number,
        include=(Room.dormitory_id,),
        where=Room.max_guests > 0,
        unique=UniqueNulls.NOT_DISTINCT,
        with_={"fillfactor": 80},
        using=pgd.IndexAccessMethod("btree"),
    )
    op = pgdm.CreateIndex(table=Room, index=decl, name="ix_room_custom")
    assert op.index.name == "ix_room_custom"
    assert op.index.unique is True
    assert op.index.nulls_not_distinct is True
    assert op.index.include == ("dormitory_id",)
    assert op.index.storage_params == (("fillfactor", "80"),)
    assert op.index.using == "btree"
    assert op.index.where_sql is not None

    # CreateIndex.requires excludes synthetic expr slugs and extracts expr/where/include cols
    idx_snap = pgdm.IndexSnapshot(
        name="ix_item_expr",
        columns=("code", "expr_deadbeef"),
        exprs=(None, "lower(note)"),
        include=("item_id",),
        where_sql="active = true",
    )
    ci_op = pgdm.CreateIndex(table="app.item", index=idx_snap)
    known = {"app.item": {"item_id", "code", "note", "active", "unused"}}
    assert ci_op.requires("app", known_cols_by_table=known) == frozenset(
        {
            _dep("extensions", "", ""),
            _dep("table", "app", "item"),
            _dep("index", "app", "item", "ix_item_expr", DependencyState.ABSENT),
            _dep("col", "app", "item", "code"),
            _dep("col", "app", "item", "item_id"),
            _dep("col", "app", "item", "note"),
            _dep("col", "app", "item", "active"),
        }
    )

    # DropIndex.provides emits col_dep absent for all referenced cols and handles missing table
    cur_snap = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                schema="app",
                columns=_base_tbl().columns,
                indexes=(idx_snap,),
            )
        },
    )
    assert pgdm.DropIndex(table="app.item", name="ix_item_expr").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            _dep("index", "app", "item", "ix_item_expr", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "code", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "item_id", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "note", DependencyState.ABSENT),
            _dep("col_dep", "app", "item", "active", DependencyState.ABSENT),
        }
    )
    assert pgdm.DropIndex(table="app.missing", name="ix_x").provides(
        "app", current=cur_snap
    ) == frozenset({_dep("index", "app", "missing", "ix_x", DependencyState.ABSENT)})

    # 64-byte index name triggers identifier_too_long hazard
    long_ix = pgdm.CreateIndex(
        table="app.item", index=pgdm.IndexSnapshot(name="i" * 64, columns=("code",))
    )
    assert [(h.level, h.code, h.table) for h in long_ix.hazards(is_new_table=False)] == [
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item")
    ]


@pytest.mark.parametrize(
    ("online", "is_new_table", "partitioned", "expect_concurrent", "expect_part_online"),
    [
        pytest.param(True, False, False, True, False, id="online-existing-unpartitioned"),
        pytest.param(False, False, False, False, False, id="offline-existing"),
        pytest.param(True, True, False, False, False, id="online-new-table"),
        pytest.param(True, False, True, False, True, id="online-partitioned"),
        pytest.param(False, False, True, False, False, id="offline-partitioned"),
    ],
)
def test_create_index_concurrency_lock_and_action_matrix(
    online: bool,
    is_new_table: bool,
    partitioned: bool,
    expect_concurrent: bool,
    expect_part_online: bool,
) -> None:
    ci = pgdm.CreateIndex(
        table="app.item",
        index=pgdm.IndexSnapshot(name="ix_item_code", columns=("code",)),
        partitioned=partitioned,
    )
    ops: tuple[pgdm.MigrationOp, ...] = (
        (pgdm.CreateTable(table=_base_tbl()), ci) if is_new_table else (ci,)
    )
    plan = pgdm.compile_plan(ops, schema="app", online=online)
    step = plan.steps[-1]
    assert isinstance(step.action, DdlAction)
    non_tx = expect_concurrent or expect_part_online
    assert step.transactional is (not non_tx)
    assert step.lock_mode is (
        pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE if non_tx else pgdm.LockMode.SHARE
    )
    expected_hazard = (
        pgdm.HazardLevel.LOCK_SENSITIVE
        if (partitioned and not is_new_table and not online)
        else pgdm.HazardLevel.SAFE
    )
    assert step.hazard_level is expected_hazard
    assert step.action.concurrent_index == (("app", "ix_item_code") if expect_concurrent else None)
    assert (step.action.partitioned_index is not None) is expect_part_online
    assert step.sql is not None
    assert ("CONCURRENTLY" in step.sql) is expect_concurrent
    assert ("ON ONLY" in step.sql) is expect_part_online


@pytest.mark.parametrize(
    ("online", "partitioned", "expect_concurrent"),
    [
        pytest.param(True, False, True, id="drop-online-concurrent"),
        pytest.param(False, False, False, id="drop-offline"),
        pytest.param(True, True, False, id="drop-partitioned"),
    ],
)
def test_drop_index_and_reindex_compile_contracts(
    online: bool,
    partitioned: bool,
    expect_concurrent: bool,
) -> None:
    di = pgdm.DropIndex(table="app.item", name="ix_item_code", partitioned=partitioned)
    plan = pgdm.compile_plan((di,), schema="app", online=online)
    step = plan.steps[0]
    assert step.transactional is (not expect_concurrent)
    assert step.lock_mode is (
        pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE
        if expect_concurrent
        else pgdm.LockMode.ACCESS_EXCLUSIVE
    )
    assert step.hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE
    assert step.retry_on_lock_timeout is (not expect_concurrent)
    assert step.sql is not None
    assert ("CONCURRENTLY" in step.sql) is expect_concurrent

    ri = pgdm.ReindexIndex(name="ix_item_code", schema="app", concurrently=expect_concurrent)
    ri_step = pgdm.compile_plan((ri,), schema="public").steps[0]
    assert ri_step.transactional is (not expect_concurrent)
    assert ri_step.lock_mode is (
        pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE if expect_concurrent else pgdm.LockMode.SHARE
    )
    assert ri_step.hazard_level is (
        pgdm.HazardLevel.SAFE if expect_concurrent else pgdm.HazardLevel.LOCK_SENSITIVE
    )
    assert ri_step.retry_on_lock_timeout is (not expect_concurrent)
    assert ri_step.sql is not None
    assert ("CONCURRENTLY" in ri_step.sql) is expect_concurrent


def test_lifecycle_ops_partitions_and_append_only_triggers_contracts() -> None:
    p_def = PartitionSpec(name="item_default", is_default=True)
    p_range = PartitionSpec(name="item_2026", for_values="FROM ('2026-01-01') TO ('2027-01-01')")
    cp = pgdm.CreatePartitions(
        table="item",
        schema="app",
        partitions=(p_def, p_range),
        if_not_exists=False,
    )
    assert cp.provides("public") == frozenset(
        {
            _dep("partition", "app", "item", "item_default"),
            _dep("partition", "app", "item", "item_2026"),
        }
    )
    assert cp.requires("public", known_cols_by_table={}) == frozenset(
        {_dep("table", "app", "item")}
    )
    cp_plan = pgdm.compile_plan((cp,), schema="public")
    assert len(cp_plan.steps) == 2
    assert all(
        s.lock_mode is pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE
        and s.hazard_level is pgdm.HazardLevel.SAFE
        and s.retry_on_lock_timeout is True
        and s.sql is not None
        and "IF NOT EXISTS" not in s.sql
        for s in cp_plan.steps
    )
    cp_new = pgdm.compile_plan((pgdm.CreateTable(table=_base_tbl()), cp), schema="app")
    assert cp_new.steps[-1].retry_on_lock_timeout is False

    long_part = pgdm.CreatePartitions(
        table="app.item", partitions=(PartitionSpec(name="p" * 64, is_default=True),)
    )
    assert [(h.level, h.code, h.table) for h in long_part.hazards(is_new_table=False)] == [
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item")
    ]

    # CreateAppendOnlyTrigger provides, requires, hazards, and 2-step compilation
    cat = pgdm.CreateAppendOnlyTrigger(
        table="item",
        schema="app",
        name="trg_item_ro",
        function_name="fn_item_ro",
        message="Immutable audit row",
    )
    assert cat.provides("public") == frozenset(
        {_dep("append_only_trigger", "app", "item", "trg_item_ro")}
    )
    assert cat.requires("public", known_cols_by_table={}) == frozenset(
        {
            _dep("table", "app", "item"),
            _dep("append_only_trigger", "app", "item", "trg_item_ro", DependencyState.ABSENT),
        }
    )
    cat_steps = pgdm.compile_plan((cat,), schema="public").steps
    assert len(cat_steps) == 2
    assert cat_steps[0].lock_mode is pgdm.LockMode.NONE
    assert cat_steps[0].hazard_level is pgdm.HazardLevel.SAFE
    assert cat_steps[0].retry_on_lock_timeout is False
    assert cat_steps[0].sql is not None
    assert "Immutable audit row" in cat_steps[0].sql
    assert cat_steps[1].lock_mode is pgdm.LockMode.SHARE_ROW_EXCLUSIVE
    assert cat_steps[1].hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE
    assert cat_steps[1].retry_on_lock_timeout is True

    cat_new_steps = pgdm.compile_plan(
        (pgdm.CreateTable(table=_base_tbl()), cat), schema="app"
    ).steps
    assert cat_new_steps[-1].hazard_level is pgdm.HazardLevel.SAFE
    assert cat_new_steps[-1].retry_on_lock_timeout is False

    long_cat = pgdm.CreateAppendOnlyTrigger(table="app.item", name="t" * 64, function_name="f" * 64)
    assert [(h.level, h.code, h.table) for h in long_cat.hazards(is_new_table=False)] == [
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item"),
        (pgdm.HazardLevel.BREAKING, "identifier_too_long", "app.item"),
    ]

    # DropAppendOnlyTrigger hazards (BREAKING), provides, requires, and 2-step BREAKING compile
    dat = pgdm.DropAppendOnlyTrigger(
        table="item",
        schema="app",
        name="trg_item_ro",
        function_name="fn_item_ro",
        if_exists=False,
    )
    assert [(h.level, h.code, h.table) for h in dat.hazards(is_new_table=False)] == [
        (pgdm.HazardLevel.BREAKING, "drop_append_only_trigger", "item")
    ]
    assert dat.provides("public") == frozenset(
        {_dep("append_only_trigger", "app", "item", "trg_item_ro", DependencyState.ABSENT)}
    )
    assert dat.requires("public", known_cols_by_table={}) == frozenset(
        {_dep("table", "app", "item")}
    )
    dat_steps = pgdm.compile_plan((dat,), schema="public").steps
    assert len(dat_steps) == 2
    assert dat_steps[0].lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE
    assert dat_steps[0].hazard_level is pgdm.HazardLevel.BREAKING
    assert dat_steps[0].retry_on_lock_timeout is True
    assert dat_steps[0].sql is not None
    assert "IF EXISTS" not in dat_steps[0].sql
    assert dat_steps[1].lock_mode is pgdm.LockMode.NONE
    assert dat_steps[1].hazard_level is pgdm.HazardLevel.BREAKING
    assert dat_steps[1].retry_on_lock_timeout is False

    # Validation edge cases on lifecycle ops
    with pytest.raises(pgd.SchemaLintError, match="partition_by"):
        pgdm.CreatePartitions(table=Room, partitions=(p_def,))
    with pytest.raises(ValueError, match="Duplicate partition name"):
        pgdm.CreatePartitions(table=DoorEvent, partitions=(p_def, p_def))
    with pytest.raises(ValueError, match="non-empty schema name"):
        pgdm.CreatePartitions(table="app.item", schema="bad\x00", partitions=(p_def,))
    with pytest.raises(ValueError, match="non-empty string without NUL"):
        pgdm.CreateAppendOnlyTrigger(table="app.item", message="bad\x00msg")
