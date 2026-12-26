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
    with pytest.raises(pgd.UniqueViolationError) as exc_info:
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

    with pytest.raises(pgd.CheckViolationError):
        await pg_db.insert(
            Region(code="CHILD2", name="Invalid Child", parent_region_id=root.region_id)
        )

    with pytest.raises(pgd.CheckViolationError):
        await pg_db.insert(Region(code="CHILD", name="Orphan Child", parent_region_id=None))
