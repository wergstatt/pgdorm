from dataclasses import replace

import pytest

import pgdorm as pg
from pgdorm.migrate import (
    AddForeignKey,
    DropConstraint,
    FkSnapshot,
    SchemaSnapshot,
    compile_plan,
    diff_snapshots,
    snapshot_from_tables,
)
from tests.test_support.dorm import Dormitory, RatePlan, Region, StayQuote

pytestmark = pytest.mark.unit


def test_defer_mode_validation_on_fk_builders() -> None:
    fk_def = pg.fk(
        Region.region_id,
        defer=pg.enums.DeferMode.DEFERRED,
        on_delete=pg.enums.OnDelete.NO_ACTION,
    )
    assert fk_def.fk.defer is pg.enums.DeferMode.DEFERRED
    assert fk_def.fk.defer.is_deferrable is True
    assert fk_def.fk.defer.is_initially_deferred is True

    fk_imm = pg.ForeignKey(
        local_refs=(Dormitory.region_id,),
        ref_cols=(Region.region_id,),
        defer=pg.enums.DeferMode.IMMEDIATE,
        on_delete=pg.enums.OnDelete.NO_ACTION,
    )
    assert fk_imm.defer is pg.enums.DeferMode.IMMEDIATE
    assert fk_imm.defer.is_deferrable is True
    assert fk_imm.defer.is_initially_deferred is False

    with pytest.raises(TypeError, match="defer must be a DeferMode"):
        pg.fk(
            Region.region_id,
            defer="deferred",  # ty: ignore[invalid-argument-type]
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
    # Region.parent_region_id is declared deferrable=True, initially_deferred=True in Dormitory.
    core_snap = snapshot_from_tables(Region, schema="core")
    reg_fks = {fk.columns: fk for fk in core_snap.tables["region"].foreign_keys}
    assert reg_fks[("parent_region_id",)].deferrable is True
    assert reg_fks[("parent_region_id",)].initially_deferred is True

    empty_core = SchemaSnapshot(schema="core", tables={})
    core_plan = compile_plan(diff_snapshots(empty_core, core_snap), schema="core", online=False)
    core_sql = "\n".join(step.sql for step in core_plan.steps if step.sql is not None)
    assert "ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED" in core_sql

    # Composite FK with DEFERRABLE INITIALLY IMMEDIATE emits explicit table-level constraint DDL.
    desk_snap = snapshot_from_tables(RatePlan, StayQuote, schema="desk")
    sq_tbl = desk_snap.tables["stay_quote"]
    comp_fk = next(
        fk for fk in sq_tbl.foreign_keys if fk.columns == ("dormitory_id", "rate_plan_id")
    )
    imm_comp_fk = replace(comp_fk, on_delete=None, deferrable=True, initially_deferred=False)
    sq_imm = replace(
        sq_tbl,
        foreign_keys=tuple(
            imm_comp_fk if fk.columns == ("dormitory_id", "rate_plan_id") else fk
            for fk in sq_tbl.foreign_keys
        ),
    )
    imm_snap = SchemaSnapshot(
        schema="desk", tables={"rate_plan": desk_snap.tables["rate_plan"], "stay_quote": sq_imm}
    )
    empty_desk = SchemaSnapshot(schema="desk", tables={})
    desk_plan = compile_plan(diff_snapshots(empty_desk, imm_snap), schema="desk", online=False)
    desk_sql = "\n".join(step.sql for step in desk_plan.steps if step.sql is not None)
    assert f"CONSTRAINT {imm_comp_fk.name} FOREIGN KEY (dormitory_id, rate_plan_id)" in desk_sql
    assert "DEFERRABLE INITIALLY IMMEDIATE" in desk_sql


def test_diff_and_compile_plan_deferrable_transitions() -> None:
    base = snapshot_from_tables(Region, Dormitory, schema="core")
    dorm_plain = base.tables["dormitory"]
    region_fk = next(fk for fk in dorm_plain.foreign_keys if fk.columns == ("region_id",))

    def _with_fk(fk: FkSnapshot) -> SchemaSnapshot:
        updated_dorm = replace(
            dorm_plain,
            foreign_keys=tuple(
                fk if cur.columns == ("region_id",) else cur for cur in dorm_plain.foreign_keys
            ),
        )
        return SchemaSnapshot(
            schema="core", tables={"region": base.tables["region"], "dormitory": updated_dorm}
        )

    snap_plain = _with_fk(
        replace(region_fk, on_delete="CASCADE", deferrable=False, initially_deferred=False)
    )
    snap_def = _with_fk(
        replace(region_fk, on_delete="CASCADE", deferrable=True, initially_deferred=True)
    )
    snap_imm = _with_fk(
        replace(region_fk, on_delete="CASCADE", deferrable=True, initially_deferred=False)
    )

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
