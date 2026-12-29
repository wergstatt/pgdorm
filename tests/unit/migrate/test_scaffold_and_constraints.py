"""Unit tests for drift baseline, constraint/index renames, and Error.matches."""

import pytest

import pgdorm as pgd
from pgdorm.migrate import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    RenameConstraint,
    RenameIndex,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    ValidateConstraint,
    compile_plan,
    detect_drift,
    diff_snapshots,
)
from pgdorm.model import auto_nn_ident
from pgdorm.typing import DriftReport
from tests.test_support.dorm import Dormitory, Guest, Region

pytestmark = pytest.mark.unit


def _col(
    name: str,
    pg_type: str = "text",
    *,
    nullable: bool = False,
    primary_key: bool = False,
    default_sql: str | None = None,
    not_null_constraint: str | None = None,
    not_null_validated: bool = True,
) -> ColumnSnapshot:
    return ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=nullable,
        primary_key=primary_key,
        default_sql=default_sql,
        not_null_constraint=not_null_constraint,
        not_null_validated=not_null_validated,
    )


def test_drift_report_no_baseline_flag() -> None:
    report = DriftReport(schema="public", items=(), has_baseline=False)
    assert report.has_baseline is False
    assert report.in_sync is True

    # Auto-named pgdorm NOT NULL constraint matches PG's default `<table>_<col>_not_null` in drift
    rec = SchemaSnapshot(
        schema="public",
        tables={
            "room": TableSnapshot(
                name="room",
                columns=(
                    _col(
                        "room_id",
                        "bigint",
                        primary_key=True,
                        not_null_constraint=auto_nn_ident("room", "room_id"),
                    ),
                ),
                primary_key_columns=("room_id",),
            )
        },
    )
    live = SchemaSnapshot(
        schema="public",
        tables={
            "room": TableSnapshot(
                name="room",
                columns=(
                    _col(
                        "room_id",
                        "bigint",
                        primary_key=True,
                        not_null_constraint="room_room_id_not_null",
                    ),
                ),
                primary_key_columns=("room_id",),
            )
        },
    )
    assert detect_drift(rec, live).items == ()


def test_rename_constraint_and_index_diff_and_compile() -> None:
    cur_tbl = TableSnapshot(
        name="room",
        columns=(
            _col("room_id", "bigint", primary_key=True, not_null_constraint="rooms_id_not_null"),
            _col("code", "text", not_null_constraint="rooms_code_not_null"),
            _col("wing_id", "bigint"),
            _col("during", "tstzrange"),
        ),
        primary_key_columns=("room_id",),
        primary_key_name="rooms_pkey",
        foreign_keys=(
            FkSnapshot(
                name="rooms_wing_fkey",
                columns=("wing_id",),
                ref_table="wing",
                ref_columns=("wing_id",),
                validated=False,
            ),
        ),
        unique_constraints=(
            UniqueSnapshot(name="rooms_code_key", columns=("code",)),
            UniqueSnapshot(name="uq_room_wing_id", columns=("wing_id",)),
            UniqueSnapshot(name="uq_preserved_keep", columns=("code", "wing_id")),
        ),
        checks=(CheckSnapshot(name="rooms_code_chk", expr_sql="length(code) > 0"),),
        temporal_constraints=(
            TemporalSnapshot(
                name="rooms_tu_old", columns=("code",), range_column="during", is_primary_key=False
            ),
            TemporalSnapshot(
                name="tu_room_wing_during",
                columns=("wing_id",),
                range_column="during",
                is_primary_key=False,
            ),
            TemporalSnapshot(
                name="tu_preserved_keep",
                columns=("code", "wing_id"),
                range_column="during",
                is_primary_key=False,
            ),
        ),
        indexes=(IndexSnapshot(name="rooms_wing_idx", columns=("wing_id",)),),
    )
    des_tbl = TableSnapshot(
        name="room",
        columns=(
            _col(
                "room_id", "bigint", primary_key=True, not_null_constraint="room_room_id_not_null"
            ),
            _col("code", "text", not_null_constraint="room_code_not_null"),
            _col("wing_id", "bigint"),
            _col("during", "tstzrange"),
        ),
        primary_key_columns=("room_id",),
        primary_key_name="pk_room_room_id",
        foreign_keys=(
            FkSnapshot(
                name="fk_room_wing_id",
                columns=("wing_id",),
                ref_table="wing",
                ref_columns=("wing_id",),
            ),
        ),
        unique_constraints=(
            UniqueSnapshot(name="uq_room_code", columns=("code",)),
            UniqueSnapshot(name="uq_room_wing_id", columns=("wing_id",)),
        ),
        checks=(CheckSnapshot(name="ck_room_code", expr_sql="length(code) > 0"),),
        temporal_constraints=(
            TemporalSnapshot(
                name="tu_room_code_during",
                columns=("code",),
                range_column="during",
                is_primary_key=False,
            ),
            TemporalSnapshot(
                name="tu_room_wing_during",
                columns=("wing_id",),
                range_column="during",
                is_primary_key=False,
            ),
        ),
        indexes=(IndexSnapshot(name="ix_room_wing_id", columns=("wing_id",)),),
        preserved_constraints=("uq_preserved_keep", "tu_preserved_keep"),
    )
    cur = SchemaSnapshot(schema="public", tables={"room": cur_tbl})
    des = SchemaSnapshot(schema="public", tables={"room": des_tbl})

    ops = diff_snapshots(cur, des)
    ren_con = [op for op in ops if isinstance(op, RenameConstraint)]
    ren_idx = [op for op in ops if isinstance(op, RenameIndex)]
    val_ops = [op for op in ops if isinstance(op, ValidateConstraint)]

    assert {(op.old_name, op.new_name) for op in ren_con} == {
        ("rooms_pkey", "pk_room_room_id"),
        ("rooms_id_not_null", "room_room_id_not_null"),
        ("rooms_code_not_null", "room_code_not_null"),
        ("rooms_wing_fkey", "fk_room_wing_id"),
        ("rooms_code_key", "uq_room_code"),
        ("rooms_code_chk", "ck_room_code"),
        ("rooms_tu_old", "tu_room_code_during"),
    }
    assert [(op.old_name, op.new_name) for op in ren_idx] == [("rooms_wing_idx", "ix_room_wing_id")]
    assert [op.name for op in val_ops] == ["fk_room_wing_id"]

    plan = compile_plan(ops, schema="public", title="rename_convergence")
    sqls = [s.sql or "" for s in plan.steps]
    assert any("RENAME CONSTRAINT rooms_pkey TO pk_room_room_id" in s for s in sqls)
    assert any("ALTER INDEX public.rooms_wing_idx\n  RENAME TO ix_room_wing_id" in s for s in sqls)


def test_error_matches_on_violation_errors() -> None:
    uq_err = pgd.errors.UniqueViolationError("dup")
    assert not uq_err.matches(Dormitory.code)
    uq_err.table_name = "dormitory"
    uq_err.constraint_name = pgd.model.auto_uq_ident("dormitory", ("code",))
    assert isinstance(uq_err, pgd.errors.UniqueViolationError)
    assert uq_err.matches(Dormitory.code)
    assert uq_err.matches(pgd.Unique(Dormitory.code))
    assert uq_err.matches(uq_err.constraint_name)
    assert not uq_err.matches(Guest.full_name)
    assert not uq_err.matches(123)  # ty: ignore[invalid-argument-type]

    pk_err = pgd.errors.UniqueViolationError("pk dup")
    pk_err.table_name = "dormitory"
    pk_err.constraint_name = pgd.model.auto_pk_ident("dormitory", ("dormitory_id",))
    assert pk_err.matches(Dormitory.dormitory_id)

    ck_err = pgd.errors.CheckViolationError("chk")
    assert not ck_err.matches("ck_x")
    ck_err.table_name = "dormitory"
    ck_err.constraint_name = pgd.model.auto_ck_ident("dormitory", "length(code) > 0")
    assert ck_err.matches(ck_err.constraint_name)
    assert not ck_err.matches(pgd.Check(Dormitory.code != ""))
    assert not ck_err.matches(123)  # ty: ignore[invalid-argument-type]

    fk_err = pgd.errors.ForeignKeyViolationError("fk")
    assert not fk_err.matches(Dormitory.region_id)
    dorm_region_fk = next(
        fk for fk in Dormitory.__pg_resolved_fks__ if fk.columns == ("region_id",)
    )
    fk_err.table_name = "dormitory"
    fk_err.constraint_name = dorm_region_fk.name
    assert fk_err.matches(Dormitory.region_id)
    assert fk_err.matches(
        pgd.ForeignKey(
            (Dormitory.region_id,), (Region.region_id,), on_delete=pgd.enums.OnDelete.RESTRICT
        )
    )
    assert dorm_region_fk.name is not None
    assert fk_err.matches(dorm_region_fk.name)
    assert not fk_err.matches(123)  # ty: ignore[invalid-argument-type]
