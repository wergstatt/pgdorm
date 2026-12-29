"""Live PG 18 integration tests for constraint/index name convergence and Error.matches."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_live_rename_constraint_and_index_convergence(pg_db: TestDB) -> None:
    schema = "core"
    init_plan = pgdm.compile_plan(
        (pgdm.CreateSchema(schema=schema),), schema=schema, title="create_core"
    )
    for step in init_plan.steps:
        await pgdm.execute_step(pg_db, step)

    await pgdm.sync_schema(pg_db, [Region], title="init_region", schema=schema)

    snap = await pgdm.introspect_schema(pg_db, schema)
    r_snap = snap.tables["region"]
    orig_uq = r_snap.unique_constraints[0].name

    # Simulate a hand-named constraint on live PG 18.
    ren_plan = pgdm.compile_plan(
        (
            pgdm.RenameConstraint(
                table="region", old_name=orig_uq, new_name="legacy_region_code_uq"
            ),
        ),
        schema=schema,
        title="hand_rename",
    )
    for step in ren_plan.steps:
        await pgdm.execute_step(pg_db, step)

    plan = await pgdm.plan_migration(pg_db, [Region], schema=schema)
    ren_ops = [op for op in plan.ops if isinstance(op, pgdm.RenameConstraint)]
    assert any(op.old_name == "legacy_region_code_uq" and op.new_name == orig_uq for op in ren_ops)

    # Sync converges the constraint name back to canonical.
    await pgdm.sync_schema(
        pg_db,
        [Region],
        title="converge_uq",
        schema=schema,
        policy=pgdm.MigrationPolicy(allow_drift=True),
    )
    plan_after = await pgdm.plan_migration(pg_db, [Region], schema=schema)
    assert plan_after.is_empty

    # Verify Error.matches against a real PG 18 UniqueViolationError.
    await pg_db.insert(Region(code="EU", name="Europe"))
    with pytest.raises(pgd.errors.UniqueViolationError) as exc_info:
        await pg_db.insert(Region(code="EU", name="Europe 2"))
    assert exc_info.value.matches(Region.code)
    assert exc_info.value.matches(pgd.Unique(Region.code))


async def test_live_drift_no_baseline_flag(pg_db: TestDB) -> None:
    schema = pg_db.search_path or "public"
    report = await pgdm.check_drift(pg_db, schema=schema)
    assert report.has_baseline is False
    assert report.in_sync is True


async def test_live_check_constraint_preserves_boolean_equality_precedence(pg_db: TestDB) -> None:
    schema = "core"
    init_plan = pgdm.compile_plan(
        (pgdm.CreateSchema(schema=schema),), schema=schema, title="create_core"
    )
    for step in init_plan.steps:
        await pgdm.execute_step(pg_db, step)
    await pgdm.sync_schema(pg_db, [Region], title="init_region", schema=schema)

    check_op = pgdm.AddCheck(
        table=Region,
        check=pgd.Check((Region.code == "CHILD") == Region.parent_region_id.is_not_null()),
        name="ck_region_child_parent_biconditional",
    )
    check_plan = pgdm.compile_plan((check_op,), schema=schema, title="add_biconditional_check")
    for step in check_plan.steps:
        await pgdm.execute_step(pg_db, step)

    root = await pg_db.insert(Region(code="ROOT", name="Root Wing"))
    child = await pg_db.insert(
        Region(code="CHILD", name="Child Wing", parent_region_id=root.region_id)
    )
    assert child.parent_region_id == root.region_id

    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.insert(
            Region(code="CHILD2", name="Invalid Child", parent_region_id=root.region_id)
        )

    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.insert(Region(code="CHILD", name="Orphan Child", parent_region_id=None))


async def test_live_not_enforced_exclude_where_and_cross_schema_public_fk_zero_drift(
    pg_db: TestDB,
) -> None:
    """NOT ENFORCED checks/FKs, Exclude(where=...), and FKs to public produce 0 drift."""
    await pg_db.drop_schema("billing", cascade=True)
    await pg_db.create_schema("billing", if_not_exists=True)
    await pgdm.apply_ddl(
        pg_db, pgdm.CreateExtension(name="btree_gist", schema="public"), schema="public"
    )
    cur_tbl = pgdm.TableSnapshot(
        name="currency",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(
                name="currency_id",
                pg_type="bigint",
                nullable=False,
                primary_key=True,
                identity=True,
            ),
            pgdm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
        primary_key_columns=("currency_id",),
    )
    inv_tbl = pgdm.TableSnapshot(
        name="invoice",
        schema="billing",
        columns=(
            pgdm.ColumnSnapshot(
                name="invoice_id", pg_type="bigint", nullable=False, primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="currency_id", pg_type="bigint", nullable=False),
            pgdm.ColumnSnapshot(name="room_id", pg_type="bigint", nullable=False),
            pgdm.ColumnSnapshot(name="stay", pg_type="daterange", nullable=False),
            pgdm.ColumnSnapshot(name="amount", pg_type="integer", nullable=False),
            pgdm.ColumnSnapshot(name="status", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="active", pg_type="boolean", nullable=False),
        ),
        primary_key_columns=("invoice_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_invoice_currency_unenforced",
                columns=("currency_id",),
                ref_schema="public",
                ref_table="currency",
                ref_columns=("currency_id",),
                on_delete="RESTRICT",
                enforced=False,
                validated=False,
            ),
        ),
        checks=(
            pgdm.CheckSnapshot(
                name="ck_invoice_amt_status",
                expr_sql="(amount > 0) AND (status <> 'void')",
                enforced=False,
                validated=False,
            ),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(
                name="ex_invoice_room_stay",
                using="gist",
                elements=(("room_id", "="), ("stay", "&&")),
                where_sql="(status = 'open') AND (active IS TRUE)",
            ),
        ),
    )
    await pgdm.apply_ddl(
        pg_db, pgdm.CreateTable(table=cur_tbl), pgdm.CreateTable(table=inv_tbl), schema="billing"
    )
    # Connect with search_path=("billing", "public") so pg_get_constraintdef omits `public.`!
    sp_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2, search_path=("billing", "public"))
    try:
        live = await pgdm.introspect_schema(sp_pool, "billing", schemas=("billing", "public"))
        inv_live = live.tables["billing.invoice"]
        assert inv_live.foreign_keys[0].ref_schema == "public"
        assert inv_live.foreign_keys[0].enforced is False
        assert inv_live.checks[0].enforced is False
        assert live.unvalidated_constraints == ()

        desired = pgdm.SchemaSnapshot(
            schema="billing",
            schemas=("billing", "public"),
            tables={"public.currency": cur_tbl, "billing.invoice": inv_tbl},
            extensions=live.extensions,
        )
        canon = await pgdm.canonicalize_snapshot_with_pg(
            sp_pool, desired, installed_extensions=frozenset(live.extensions)
        )
        assert pgdm.diff_snapshots(live, desired, canonical_desired=canon) == ()
        drift = pgdm.detect_drift(desired, live, canonical_recorded=canon)
        assert drift.in_sync
        assert live.canonical_hash() == canon.canonical_hash()
    finally:
        await sp_pool.close()
        await pg_db.drop_schema("billing", cascade=True)
        await pgdm.apply_ddl(pg_db, pgdm.DropTable(table="public.currency"), schema="public")
