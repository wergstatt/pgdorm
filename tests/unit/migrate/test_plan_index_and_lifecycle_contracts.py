"""Table-driven mutation-hardening contracts for _ops_index and _ops_lifecycle."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import IndexOrder, UniqueNulls
from pgdorm.migrate._catalog import DdlAction
from pgdorm.migrate._plan import PartitionSpec
from tests.test_support.dorm import DoorEvent, Room
from tests.test_support.plan_builders import (
    AE,
    BRK,
    NONE,
    SAFE,
    SENS,
    SRE,
    SUE,
    absent,
    assert_steps,
    base_tbl,
    col,
    dep,
    hz_tuples,
    step,
)

pytestmark = pytest.mark.unit


def _ix_tbl() -> pgdm.TableSnapshot:
    return base_tbl("item", col("note", "text"), col("active", "boolean"))


@pytest.mark.parametrize(
    ("decl_index", "expected_orders", "expected_opclasses", "has_exprs"),
    [
        pytest.param(pgd.Index(Room.number), (), (), False, id="plain-col-default-asc"),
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
    assert (op.index.name, op.index.unique, op.index.nulls_not_distinct) == (
        "ix_room_custom",
        True,
        True,
    )
    assert (op.index.include, op.index.storage_params, op.index.using) == (
        ("dormitory_id",),
        (("fillfactor", "80"),),
        "btree",
    )
    assert op.index.where_sql is not None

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
            dep("extensions", "", ""),
            dep("table", "app", "item"),
            absent("index", "app", "item", "ix_item_expr"),
            dep("col", "app", "item", "code"),
            dep("col_type", "app", "item", "code"),
            dep("col", "app", "item", "item_id"),
            dep("col_type", "app", "item", "item_id"),
            dep("col", "app", "item", "note"),
            dep("col_type", "app", "item", "note"),
            dep("col", "app", "item", "active"),
            dep("col_type", "app", "item", "active"),
        }
    )

    cur_snap = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "item": pgdm.TableSnapshot(
                name="item", schema="app", columns=_ix_tbl().columns, indexes=(idx_snap,)
            )
        },
    )
    assert pgdm.DropIndex(table="app.item", name="ix_item_expr").provides(
        "app", current=cur_snap
    ) == frozenset(
        {
            absent("index", "app", "item", "ix_item_expr"),
            absent("col_dep", "app", "item", "code"),
            absent("col_dep", "app", "item", "item_id"),
            absent("col_dep", "app", "item", "note"),
            absent("col_dep", "app", "item", "active"),
        }
    )
    assert pgdm.DropIndex(table="app.missing", name="ix_x").provides(
        "app", current=cur_snap
    ) == frozenset({absent("index", "app", "missing", "ix_x")})

    long_ix = pgdm.CreateIndex(
        table="app.item", index=pgdm.IndexSnapshot(name="i" * 64, columns=("code",))
    )
    assert hz_tuples(long_ix) == ((BRK, "identifier_too_long", "app.item"),)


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
        (pgdm.CreateTable(table=_ix_tbl()), ci) if is_new_table else (ci,)
    )
    st = pgdm.compile_plan(ops, schema="app", online=online).steps[-1]
    assert isinstance(st.action, DdlAction)
    non_tx = expect_concurrent or expect_part_online
    assert st.transactional is (not non_tx)
    assert st.lock_mode is (SUE if non_tx else pgdm.LockMode.SHARE)
    assert st.hazard_level is (SENS if (partitioned and not is_new_table and not online) else SAFE)
    assert st.action.concurrent_index == (("app", "ix_item_code") if expect_concurrent else None)
    assert (st.action.partitioned_index is not None) is expect_part_online
    assert st.sql is not None
    assert ("CONCURRENTLY" in st.sql) is expect_concurrent
    assert ("ON ONLY" in st.sql) is expect_part_online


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
    di_step = pgdm.compile_plan((di,), schema="app", online=online).steps[0]
    assert (di_step.transactional, di_step.retry_on_lock_timeout, di_step.hazard_level) == (
        not expect_concurrent,
        not expect_concurrent,
        SENS,
    )
    assert di_step.lock_mode is (SUE if expect_concurrent else AE)
    assert di_step.sql is not None
    assert ("CONCURRENTLY" in di_step.sql) is expect_concurrent

    ri = pgdm.ReindexIndex(name="ix_item_code", schema="app", concurrently=expect_concurrent)
    ri_step = pgdm.compile_plan((ri,), schema="public").steps[0]
    assert (ri_step.transactional, ri_step.retry_on_lock_timeout) == (
        not expect_concurrent,
        not expect_concurrent,
    )
    assert ri_step.lock_mode is (SUE if expect_concurrent else pgdm.LockMode.SHARE)
    assert ri_step.hazard_level is (SAFE if expect_concurrent else SENS)
    assert ri_step.sql is not None
    assert ("CONCURRENTLY" in ri_step.sql) is expect_concurrent


def test_lifecycle_ops_partitions_and_append_only_triggers_contracts() -> None:
    p_def = PartitionSpec(name="item_default", is_default=True)
    p_range = PartitionSpec(name="item_2026", for_values="FROM ('2026-01-01') TO ('2027-01-01')")
    cp = pgdm.CreatePartitions(
        table="item", schema="app", partitions=(p_def, p_range), if_not_exists=False
    )
    assert cp.provides("public") == frozenset(
        {
            dep("partition", "app", "item", "item_default"),
            dep("partition", "app", "item", "item_2026"),
        }
    )
    assert cp.requires("public", known_cols_by_table={}) == frozenset({dep("table", "app", "item")})
    cp_plan = pgdm.compile_plan((cp,), schema="public")
    assert len(cp_plan.steps) == 2
    assert all(
        s.lock_mode is SUE
        and s.hazard_level is SAFE
        and s.retry_on_lock_timeout is True
        and s.sql is not None
        and "IF NOT EXISTS" not in s.sql
        for s in cp_plan.steps
    )
    assert (
        pgdm.compile_plan((pgdm.CreateTable(table=_ix_tbl()), cp), schema="app")
        .steps[-1]
        .retry_on_lock_timeout
        is False
    )

    long_part = pgdm.CreatePartitions(
        table="app.item", partitions=(PartitionSpec(name="p" * 64, is_default=True),)
    )
    assert hz_tuples(long_part) == ((BRK, "identifier_too_long", "app.item"),)

    cat = pgdm.CreateAppendOnlyTrigger(
        table="item",
        schema="app",
        name="trg_item_ro",
        function_name="fn_item_ro",
        message="Immutable audit row",
    )
    assert cat.provides("public") == frozenset(
        {dep("append_only_trigger", "app", "item", "trg_item_ro")}
    )
    assert cat.requires("public", known_cols_by_table={}) == frozenset(
        {dep("table", "app", "item"), absent("append_only_trigger", "app", "item", "trg_item_ro")}
    )
    assert_steps(
        pgdm.compile_plan((cat,), schema="public").steps,
        (
            step(NONE, SAFE, "Immutable audit row"),
            step(SRE, SENS, "TRIGGER", retry=True),
        ),
    )
    cat_new_steps = pgdm.compile_plan((pgdm.CreateTable(table=_ix_tbl()), cat), schema="app").steps
    assert (cat_new_steps[-1].hazard_level, cat_new_steps[-1].retry_on_lock_timeout) == (
        SAFE,
        False,
    )

    long_cat = pgdm.CreateAppendOnlyTrigger(table="app.item", name="t" * 64, function_name="f" * 64)
    assert hz_tuples(long_cat) == (
        (BRK, "identifier_too_long", "app.item"),
        (BRK, "identifier_too_long", "app.item"),
    )

    dat = pgdm.DropAppendOnlyTrigger(
        table="item", schema="app", name="trg_item_ro", function_name="fn_item_ro", if_exists=False
    )
    assert hz_tuples(dat) == ((BRK, "drop_append_only_trigger", "item"),)
    assert dat.provides("public") == frozenset(
        {absent("append_only_trigger", "app", "item", "trg_item_ro")}
    )
    assert dat.requires("public", known_cols_by_table={}) == frozenset(
        {dep("table", "app", "item")}
    )
    dat_steps = pgdm.compile_plan((dat,), schema="public").steps
    assert_steps(
        dat_steps, (step(AE, BRK, "DROP TRIGGER", retry=True), step(NONE, BRK, "DROP FUNCTION"))
    )
    assert dat_steps[0].sql is not None
    assert "IF EXISTS" not in dat_steps[0].sql


@pytest.mark.parametrize(
    ("fn", "exc_type", "match"),
    [
        pytest.param(
            lambda: pgdm.CreatePartitions(
                table=Room, partitions=(PartitionSpec(name="d", is_default=True),)
            ),
            pgd.errors.SchemaLintError,
            "partition_by",
            id="unpartitioned-table",
        ),
        pytest.param(
            lambda: pgdm.CreatePartitions(
                table=DoorEvent,
                partitions=(
                    PartitionSpec(name="d", is_default=True),
                    PartitionSpec(name="d", is_default=True),
                ),
            ),
            ValueError,
            "Duplicate partition name",
            id="duplicate-partition-name",
        ),
        pytest.param(
            lambda: pgdm.CreatePartitions(
                table="app.item",
                schema="bad\x00",
                partitions=(PartitionSpec(name="d", is_default=True),),
            ),
            ValueError,
            "non-empty schema name",
            id="schema-nul-byte",
        ),
        pytest.param(
            lambda: pgdm.CreateAppendOnlyTrigger(table="app.item", message="bad\x00msg"),
            ValueError,
            "non-empty string without NUL",
            id="trigger-message-nul-byte",
        ),
    ],
)
def test_lifecycle_ops_validation_errors(fn: object, exc_type: type[Exception], match: str) -> None:
    assert callable(fn)
    with pytest.raises(exc_type, match=match):
        fn()
