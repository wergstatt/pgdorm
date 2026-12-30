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
    assert plan.steps[0].sql is not None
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
    assert plan_back.steps[0].sql is not None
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


async def test_migration_app_upgrade_guards_verify_extract_and_from_tables_roles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from_tables: Any = importlib.import_module("pgdorm.migrate._catalog._from_tables")
    ver_mod: Any = importlib.import_module("pgdorm.migrate._plan._versioning")
    from types import SimpleNamespace

    # 1. MigrationApp.upgrade rejects conflicting to= and target_version=
    app = pgdm.MigrationApp(tables=(Region,), schema="core")
    with pytest.raises(ValueError, match="conflicting to="):
        await app.upgrade(object(), to="001", target_version="002")  # ty: ignore[invalid-argument-type]

    # 2. _unpack_tables_arg handles HasRolesProto (no role_grants) and bare HasTablesProto
    r1 = pgd.Role("app_ro_1")
    only_roles = SimpleNamespace(tables=(Region,), roles=(r1,), extensions=())
    bare_tables = SimpleNamespace(tables=(Region,), extensions=())
    _, rg1, _, _ = _verify._unpack_tables_arg(only_roles)
    _, rg2, _, _ = _verify._unpack_tables_arg(bare_tables)
    assert r1 in rg1
    assert rg1[r1] == ()
    assert rg2 == {}

    # 3. _summarize_drift_op falls back to repr(op) when step descriptions are empty
    monkeypatch.setattr(
        _verify,
        "compile_plan",
        lambda *_a, **_kw: SimpleNamespace(steps=(SimpleNamespace(description=""),)),
    )
    assert "CreateSchema" in _verify._summarize_drift_op(pgdm.CreateSchema(schema="core"), "core")

    # 4. _from_tables role merging: Mapping input, empty-grant merge, conflicting Role def
    r_login = pgd.Role("dup_role", required_settings=(pgd.setting("app.tid", int),))
    r_nologin = pgd.Role("dup_role")
    g_schema = pgd.Grant.schema("core")
    snap_map = from_tables.snapshot_from_tables(Region, schema="core", roles={r_login: (g_schema,)})
    assert any(r.name == "dup_role" for r in snap_map.roles)
    assert from_tables._iter_role_entries({r_login: (g_schema,)}) == [(r_login, (g_schema,))]
    snap_keep = from_tables.snapshot_from_tables(
        Region, schema="core", roles=[(r_login, (g_schema,)), (r_login, ())]
    )
    assert any(g.role == "dup_role" for g in snap_keep.grants)
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        from_tables.snapshot_from_tables(Region, schema="core", roles=(r_login, r_nologin))

    # 5. discover_migration_files(package=...) works on an existing package
    assert ver_mod.discover_migration_files(package="pgdorm.testing") == ()
