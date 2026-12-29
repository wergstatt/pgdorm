"""Unit tests for MigrationApp schema lint, AlterConstraintDeferrable, and CLI DX polish."""

import importlib
import inspect

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from tests.test_support.dorm import Region

_cli_app = importlib.import_module("pgdorm.migrate._cli._app")
_cli_types = importlib.import_module("pgdorm.migrate._cli._types")
_diff = importlib.import_module("pgdorm.migrate._plan._diff")
_replay = importlib.import_module("pgdorm.migrate._plan._replay")
_verify = importlib.import_module("pgdorm.migrate._exec._verify")


@pytest.mark.negative_guardrail
def test_migration_app_validates_schema_rules_like_freeze() -> None:
    class UnrefIdTable(pgd.Table, schema="core"):
        unref_id_table_id: pgd.Col[int] = pgd.pk()
        region_id: pgd.Col[int] = pgd.col()

    with pytest.raises(pgd.errors.SchemaLintError, match="logical_fk"):
        pgdm.MigrationApp(tables=(Region, UnrefIdTable), schema="core")


def test_alter_constraint_deferrable_diff_sql_and_replay() -> None:
    fk_non_def = pgdm.FkSnapshot(
        name="fk__visit__shift_id",
        columns=("shift_id",),
        ref_table="shift",
        ref_columns=("shift_id",),
        ref_schema="public",
        deferrable=False,
        initially_deferred=False,
    )
    fk_def = pgdm.FkSnapshot(
        name="fk__visit__shift_id",
        columns=("shift_id",),
        ref_table="shift",
        ref_columns=("shift_id",),
        ref_schema="public",
        deferrable=True,
        initially_deferred=True,
    )
    col_id = pgdm.ColumnSnapshot(
        name="visit_id", pg_type="bigint", nullable=False, primary_key=True, identity=True
    )
    col_fk = pgdm.ColumnSnapshot(name="shift_id", pg_type="bigint", nullable=False)
    t_cur = pgdm.TableSnapshot(
        name="visit",
        schema="public",
        columns=(col_id, col_fk),
        foreign_keys=(fk_non_def,),
    )
    t_des = pgdm.TableSnapshot(
        name="visit",
        schema="public",
        columns=(col_id, col_fk),
        foreign_keys=(fk_def,),
    )
    cur = pgdm.SchemaSnapshot(schema="public", schemas=("public",), tables={"public.visit": t_cur})
    des = pgdm.SchemaSnapshot(schema="public", schemas=("public",), tables={"public.visit": t_des})

    ops = _diff.diff_snapshots(cur, des)
    assert len(ops) == 1
    assert isinstance(ops[0], pgdm.AlterConstraintDeferrable)
    plan = pgdm.compile_plan(ops, schema="public")
    assert not plan.hazards
    assert "ALTER CONSTRAINT fk__visit__shift_id DEFERRABLE INITIALLY DEFERRED" in plan.steps[0].sql

    # Replay updates snapshot cleanly and roundtrips back to NOT DEFERRABLE
    m0 = pgdm.Migration(version="000", title="init", ops=(pgdm.CreateTable(table=t_cur),))
    m1 = pgdm.Migration(version="001", title="defer_fk", ops=tuple(ops))
    replayed = _replay.replay_migrations_to_snapshot((m0, m1), schema="public")
    vt = replayed.tables.get("visit") or replayed.tables["public.visit"]
    assert vt.foreign_keys[0].deferrable is True
    assert vt.foreign_keys[0].initially_deferred is True

    ops_back = _diff.diff_snapshots(des, cur)
    assert len(ops_back) == 1
    assert isinstance(ops_back[0], pgdm.AlterConstraintDeferrable)
    plan_back = pgdm.compile_plan(ops_back, schema="public")
    assert "ALTER CONSTRAINT fk__visit__shift_id NOT DEFERRABLE" in plan_back.steps[0].sql


async def test_cli_dx_upgrade_to_param_new_stub_and_readable_drift(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sig = inspect.signature(pgdm.MigrationApp.upgrade)
    assert "to" in sig.parameters
    assert "target_version" in sig.parameters

    # pgdorm migration new includes the RunPython stub documented in cookbook
    rc = await _cli_app._handle_new(_cli_types.NewCmd(title="backfill_notes", out_dir=None))
    assert rc == 0
    out = capsys.readouterr().out
    assert 'pgdm.RunPython(name="backfill", fn=backfill)' in out

    # Drift item detail is human-readable, not raw dataclass repr
    pol = pgdm.PolicySnapshot(name="own", using_sql="true")
    op = pgdm.CreatePolicy(table="public.region", policy=pol)
    empty = pgdm.SchemaSnapshot(schema="public", schemas=("public",), tables={})
    items = _verify._plan_ops_to_drift_items((op,), live=empty, desired=empty)
    assert len(items) == 1
    assert "PolicySnapshot(" not in items[0].detail
    assert "own" in items[0].detail
    assert Region.__pg_meta__.table == "region"
