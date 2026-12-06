import pytest

import pgdorm as pg
from pgdorm.migrate import (
    AddForeignKey,
    DropConstraint,
    FkSnapshot,
    SchemaSnapshot,
    compile_plan,
    diff_snapshots,
    scaffold_models,
    snapshot_from_tables,
)
from tests.test_support.dorm import Dormitory, RatePlan, Region

pytestmark = pytest.mark.unit


class DeferrableChild(pg.Table, schema="desk"):
    deferrable_child_id: pg.Col[int] = pg.pk()
    rate_plan_id: pg.Col[int] = pg.fk(
        RatePlan.rate_plan_id,
        on_delete=pg.enums.OnDelete.CASCADE,
        deferrable=True,
        initially_deferred=True,
    )
    imm_rate_plan_id: pg.Col[int] = pg.fk(
        RatePlan.rate_plan_id,
        deferrable=True,
        initially_deferred=False,
        on_delete=pg.enums.OnDelete.NO_ACTION,
    )
    alt_dormitory_id: pg.Col[int] = pg.col()
    alt_rate_plan_id: pg.Col[int] = pg.col()
    alt2_dormitory_id: pg.Col[int] = pg.col()
    alt2_rate_plan_id: pg.Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.alt_dormitory_id, cls.alt_rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                deferrable=True,
                initially_deferred=False,
                on_delete=pg.enums.OnDelete.NO_ACTION,
            ),
            pg.ForeignKey(
                local_refs=(cls.alt2_dormitory_id, cls.alt2_rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                deferrable=True,
                initially_deferred=True,
                on_delete=pg.enums.OnDelete.NO_ACTION,
            ),
        )


def test_initially_deferred_without_deferrable_raises_schema_lint_error() -> None:
    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.fk(Region.region_id, initially_deferred=True, on_delete=pg.enums.OnDelete.NO_ACTION)

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.fk(
            Region.region_id,
            deferrable=False,
            initially_deferred=True,
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.ForeignKey(
            local_refs=(Dormitory.region_id,),
            ref_cols=(Region.region_id,),
            initially_deferred=True,
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )


def test_snapshot_json_roundtrip_and_sparse_defaults() -> None:
    plain = FkSnapshot(
        name="child_parent_id_fkey",
        columns=("parent_id",),
        ref_schema="public",
        ref_table="parent",
        ref_columns=("parent_id",),
    )
    plain_dict = plain.to_dict()
    assert "deferrable" not in plain_dict
    assert "initially_deferred" not in plain_dict
    assert FkSnapshot.from_dict(plain_dict) == plain

    deferred = FkSnapshot(
        name="child_parent_id_fkey",
        columns=("parent_id",),
        ref_schema="public",
        ref_table="parent",
        ref_columns=("parent_id",),
        on_delete="CASCADE",
        deferrable=True,
        initially_deferred=True,
    )
    deferred_dict = deferred.to_dict()
    assert deferred_dict["deferrable"] is True
    assert deferred_dict["initially_deferred"] is True
    assert FkSnapshot.from_dict(deferred_dict) == deferred


def test_snapshot_from_tables_and_create_table_ddl() -> None:
    snap = snapshot_from_tables(RatePlan, DeferrableChild, schema="desk")
    fks = {fk.columns: fk for fk in snap.tables["deferrable_child"].foreign_keys}
    assert fks[("rate_plan_id",)].deferrable is True
    assert fks[("rate_plan_id",)].initially_deferred is True
    assert fks[("alt_dormitory_id", "alt_rate_plan_id")].deferrable is True
    assert fks[("alt_dormitory_id", "alt_rate_plan_id")].initially_deferred is False

    empty = SchemaSnapshot(schema="desk", tables={})
    create_plan = compile_plan(diff_snapshots(empty, snap), schema="desk", online=False)
    ddl_sql = "\n".join(step.sql for step in create_plan.steps if step.sql is not None)
    assert "ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED" in ddl_sql
    alt_fk_name = fks[("alt_dormitory_id", "alt_rate_plan_id")].name
    assert f"CONSTRAINT {alt_fk_name} FOREIGN KEY (alt_dormitory_id, alt_rate_plan_id)" in ddl_sql
    assert "DEFERRABLE INITIALLY IMMEDIATE" in ddl_sql


def test_diff_and_compile_plan_deferrable_transitions() -> None:
    class Plain:
        class Child(pg.Table, schema="core"):
            child_id: pg.Col[int] = pg.pk()
            region_id: pg.Col[int] = pg.fk(Region.region_id, on_delete=pg.enums.OnDelete.CASCADE)

    class Deferred:
        class Child(pg.Table, schema="core"):
            child_id: pg.Col[int] = pg.pk()
            region_id: pg.Col[int] = pg.fk(
                Region.region_id,
                on_delete=pg.enums.OnDelete.CASCADE,
                deferrable=True,
                initially_deferred=True,
            )

    class Immediate:
        class Child(pg.Table, schema="core"):
            child_id: pg.Col[int] = pg.pk()
            region_id: pg.Col[int] = pg.fk(
                Region.region_id,
                on_delete=pg.enums.OnDelete.CASCADE,
                deferrable=True,
                initially_deferred=False,
            )

    snap_plain = snapshot_from_tables(Region, Plain.Child, schema="core")
    snap_def = snapshot_from_tables(Region, Deferred.Child, schema="core")
    snap_imm = snapshot_from_tables(Region, Immediate.Child, schema="core")

    ops_to_def = diff_snapshots(snap_plain, snap_def)
    assert any(isinstance(op, DropConstraint) for op in ops_to_def)
    assert any(isinstance(op, AddForeignKey) and op.fk.initially_deferred for op in ops_to_def)

    plan_online = compile_plan(ops_to_def, schema="core", online=True)
    sqls = [step.sql for step in plan_online.steps if step.sql is not None]
    assert any("ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED NOT VALID" in s for s in sqls)
    assert any("VALIDATE CONSTRAINT" in s for s in sqls)

    ops_to_imm = diff_snapshots(snap_def, snap_imm)
    plan_imm = compile_plan(ops_to_imm, schema="core", online=False)
    imm_sqls = [step.sql for step in plan_imm.steps if step.sql is not None]
    assert any("ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE" in s for s in imm_sqls)

    assert diff_snapshots(snap_def, snap_def) == ()


def test_scaffold_models_emits_deferrable_kwargs() -> None:
    snap = snapshot_from_tables(RatePlan, DeferrableChild, schema="desk")
    code = scaffold_models(snap).code
    assert "deferrable=True, initially_deferred=True" in code
    assert "pg.fk(RatePlan, on_delete=pg.enums.OnDelete.NO_ACTION, deferrable=True)" in code
    assert "pg.ForeignKey(" in code
    assert "deferrable=True, initially_deferred=True)" in code
    assert "deferrable=True)" in code
    assert "name=" not in code
