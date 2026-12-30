"""Unit tests for Migration(atomic=True) and unprotected-window hazard detection."""

import importlib

import pytest

import pgdorm.migrate as pgdm

pytestmark = pytest.mark.unit


async def _noop_rewrite(_conn: object) -> None:
    return None


def test_atomic_migration_merges_run_python_and_structural_barriers_into_single_tx() -> None:
    batch_mod = importlib.import_module("pgdorm.migrate._exec._batch")
    plan_mod = importlib.import_module("pgdorm.migrate._plan")
    ops = (
        pgdm.SetAppendOnly(table="ops.entry", enabled=False),
        pgdm.RunPython(name="rewrite", fn=_noop_rewrite, target_table="ops.entry"),
        pgdm.SetAppendOnly(table="ops.entry", enabled=True),
    )

    # Default (non-atomic) splits across 3 transactions and emits unprotected_window_across_tx
    non_atomic_plan = pgdm.compile_plan(ops, schema="ops", title="rewrite_entry")
    non_atomic_groups = batch_mod._group_steps(non_atomic_plan.steps, atomic=False)
    assert len(non_atomic_groups) == 3
    assert any(h.code == "unprotected_window_across_tx" for h in non_atomic_plan.hazards)

    # Migration(atomic=True) runs all steps in one single transaction with no window warning
    mig = pgdm.Migration(version="20260101_01", title="rewrite_entry", ops=ops, atomic=True)
    assert mig.atomic is True
    atomic_plan = plan_mod.compile_migration(mig, schema="ops")
    atomic_groups = batch_mod._group_steps(atomic_plan.steps, atomic=atomic_plan.atomic)
    assert len(atomic_groups) == 1
    assert atomic_groups[0][0] is True
    assert len(atomic_groups[0][1]) == len(atomic_plan.steps)
    assert not any(h.code == "unprotected_window_across_tx" for h in atomic_plan.hazards)


def test_atomic_migration_rejects_non_transactional_steps_at_plan_time() -> None:
    plan_mod = importlib.import_module("pgdorm.migrate._plan")
    with pytest.raises(pgdm.MigrationError, match=r"non-transactional step.*Run Python"):
        plan_mod.compile_migration(
            pgdm.Migration(
                version="20260101_01",
                title="bad_atomic_py",
                ops=(pgdm.RunPython(name="batch", fn=_noop_rewrite, atomic=False),),
                atomic=True,
            ),
            schema="ops",
        )

    with pytest.raises(pgdm.MigrationError, match=r"non-transactional step.*create_index"):
        plan_mod.compile_migration(
            pgdm.Migration(
                version="20260101_02",
                title="bad_atomic_cic",
                ops=(
                    pgdm.CreateIndex(
                        table="ops.entry",
                        index=pgdm.IndexSnapshot(name="ix_entry_x", columns=("x",)),
                    ),
                ),
                atomic=True,
            ),
            schema="ops",
            online=True,
        )

    with pytest.raises(TypeError, match="atomic"):
        pgdm.Migration(version="20260101_01", title="bad", atomic="yes")  # ty: ignore[invalid-argument-type]
