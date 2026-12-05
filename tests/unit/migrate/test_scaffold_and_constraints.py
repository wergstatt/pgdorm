"""Unit tests for scaffold usability, drift baseline, constraint renames, and Error.matches."""

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.migrate import (
    AdoptionMap,
    AlterColumnType,
    AuditSeverity,
    CatalogExtras,
    CheckSnapshot,
    ColumnSnapshot,
    DriftReport,
    FkSnapshot,
    IndexSnapshot,
    MigrationError,
    RenameConstraint,
    RenameIndex,
    SchemaSnapshot,
    TableMapping,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    ValidateConstraint,
    analyze_onboarding,
    apply_ops,
    assimilate_table_name,
    build_adoption_ops,
    compile_plan,
    detect_rename_impacts,
    diff_snapshots,
    scaffold_models,
    suggest_adoption_map,
)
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


def test_legacy_default_helper_and_codegen() -> None:
    sd = pgm.legacy_default("lower(gen_random_uuid()::text)")
    assert sd.sql == "lower(gen_random_uuid()::text)"
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_default("   ")

    tbl = TableSnapshot(
        name="token_box",
        columns=(
            _col("token_box_id", "bigint", primary_key=True),
            _col("token", default_sql="lower(gen_random_uuid()::text)"),
        ),
        primary_key_columns=("token_box_id",),
    )
    res = scaffold_models(SchemaSnapshot(schema="public", tables={"token_box": tbl}))
    assert "pgm.legacy_default('lower(gen_random_uuid()::text)')" in res.code
    assert "import pgdorm.migrate as pgm" in res.code


def test_assimilate_table_name_singularizes_before_type_suffix() -> None:
    assert assimilate_table_name("room_types") == "room_kind"
    assert assimilate_table_name("room_types", as_type_table=True) == "room_type"
    assert assimilate_table_name("types") == "kind_record"
    assert assimilate_table_name("room_type") == "room_kind"


def test_type_table_promotion_heuristic_for_plural_types() -> None:
    room_types = TableSnapshot(
        name="room_types",
        columns=(
            _col("id", "integer", primary_key=True),
            _col("code", "text"),
        ),
        primary_key_columns=("id",),
        unique_constraints=(UniqueSnapshot(name="room_types_code_key", columns=("code",)),),
    )
    snap = SchemaSnapshot(schema="public", tables={"room_types": room_types})
    report = analyze_onboarding(snap)
    assert [c.table for c in report.type_table_candidates] == ["room_types"]

    default_map = suggest_adoption_map(snap, candidates=report.type_table_candidates)
    assert default_map.tables["room_types"].target == "room_kind"
    assert not default_map.tables["room_types"].as_type_table

    promoted_map = suggest_adoption_map(
        snap, candidates=report.type_table_candidates, promote_type_tables=True
    )
    assert promoted_map.tables["room_types"].target == "room_type"
    assert promoted_map.tables["room_types"].as_type_table


def test_skip_cosmetic_varchar_to_text_when_view_depends_on_column() -> None:
    live_tbl = TableSnapshot(
        name="rooms",
        columns=(
            _col("id", "bigint", primary_key=True),
            _col("label", "character varying(80)"),
            _col("keep_vc", "character varying(40)"),
            _col("notes", "character varying(200)"),
            _col("score", "integer"),
        ),
        primary_key_columns=("id",),
    )
    ignored_tbl = TableSnapshot(
        name="legacy_log",
        columns=(_col("id", "bigint", primary_key=True),),
        primary_key_columns=("id",),
    )
    des_tbl = TableSnapshot(
        name="room",
        columns=(
            _col("room_id", "bigint", primary_key=True),
            _col("label", "text"),
            _col("keep_vc", "character varying(40)"),
            _col("notes", "text"),
            _col("score", "bigint"),
        ),
        primary_key_columns=("room_id",),
    )
    base_live = SchemaSnapshot(
        schema="public", tables={"rooms": live_tbl, "legacy_log": ignored_tbl}
    )
    live_dict = base_live.to_dict()
    live_dict["view_dependencies"] = [
        {
            "view_schema": "public",
            "view_name": "v_rooms",
            "is_materialized": False,
            "table_name": "rooms",
            "column_name": "label",
        },
        {
            "view_schema": "public",
            "view_name": "v_rooms_all",
            "is_materialized": False,
            "table_name": "legacy_log",
            "column_name": None,
        },
    ]
    live = SchemaSnapshot.from_dict(live_dict)
    desired = SchemaSnapshot(schema="public", tables={"room": des_tbl})
    adoption = AdoptionMap(
        tables={"rooms": TableMapping(target="room", columns={"id": "room_id"})},
        ignore_tables=frozenset({"legacy_log"}),
    )

    ops = build_adoption_ops(live, desired, adoption)
    altered_cols = [op.column for op in ops if isinstance(op, AlterColumnType)]
    assert "label" not in altered_cols
    assert "notes" in altered_cols
    assert "score" in altered_cols

    impacts = detect_rename_impacts(adoption, live, CatalogExtras(), desired=desired)
    assert any(w.object_kind == "view" and "v_rooms" in w.object_name for w in impacts)
    # Table absent from desired is skipped cleanly.
    detect_rename_impacts(
        AdoptionMap(), live, CatalogExtras(), desired=SchemaSnapshot(schema="public", tables={})
    )


def test_unindexed_fk_downgraded_to_info_and_grouped_per_table() -> None:
    child = TableSnapshot(
        name="stay",
        columns=(
            _col("stay_id", "bigint", primary_key=True),
            _col("room_id", "bigint"),
            _col("elephant_id", "bigint"),
        ),
        primary_key_columns=("stay_id",),
        foreign_keys=(
            FkSnapshot(
                name="fk_room",
                columns=("room_id",),
                ref_table="room",
                ref_columns=("room_id",),
            ),
            FkSnapshot(
                name="fk_elephant",
                columns=("elephant_id",),
                ref_table="elephant",
                ref_columns=("elephant_id",),
            ),
        ),
    )
    report = analyze_onboarding(SchemaSnapshot(schema="public", tables={"stay": child}))
    fk_findings = [f for f in report.findings if f.code == "UNINDEXED_FK"]
    assert len(fk_findings) == 1
    assert fk_findings[0].severity is AuditSeverity.INFO
    assert "2 FK(s)" in fk_findings[0].message


def test_drift_report_no_baseline_flag() -> None:
    report = DriftReport(schema="public", items=(), has_baseline=False)
    assert report.has_baseline is False
    assert report.in_sync is True


def test_rename_constraint_and_index_diff_apply_compile() -> None:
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

    replayed = apply_ops(cur, ops)
    assert diff_snapshots(replayed, des) == ()

    plan = compile_plan(ops, schema="public", title="rename_convergence")
    sqls = [s.sql or "" for s in plan.steps]
    assert any("RENAME CONSTRAINT rooms_pkey TO pk_room_room_id" in s for s in sqls)
    assert any("ALTER INDEX public.rooms_wing_idx\n  RENAME TO ix_room_wing_id" in s for s in sqls)

    with pytest.raises(MigrationError, match="not found"):
        RenameConstraint(table="room", old_name="missing", new_name="x").apply(cur)
    with pytest.raises(MigrationError, match="not found"):
        RenameIndex(table="room", old_name="missing", new_name="x").apply(cur)


def test_error_matches_on_violation_errors() -> None:
    uq_err = pg.UniqueViolationError("dup")
    assert not uq_err.matches(Dormitory.code)
    uq_err.table_name = "dormitory"  # ty: ignore[unresolved-attribute]
    uq_err.constraint_name = pg.model.auto_uq_ident("dormitory", ("code",))  # ty: ignore[unresolved-attribute]
    assert isinstance(uq_err, pg.UniqueViolationError)
    assert uq_err.matches(Dormitory.code)
    assert uq_err.matches(pg.Unique(Dormitory.code))
    assert uq_err.matches(uq_err.constraint_name)  # ty: ignore[unresolved-attribute]
    assert not uq_err.matches(Guest.full_name)
    assert not uq_err.matches(123)

    pk_err = pg.UniqueViolationError("pk dup")
    pk_err.table_name = "dormitory"  # ty: ignore[unresolved-attribute]
    pk_err.constraint_name = pg.model.auto_pk_ident("dormitory", ("dormitory_id",))  # ty: ignore[unresolved-attribute]
    assert pk_err.matches(Dormitory.dormitory_id)

    ck_err = pg.CheckViolationError("chk")
    assert not ck_err.matches("ck_x")
    ck_err.table_name = "dormitory"  # ty: ignore[unresolved-attribute]
    ck_err.constraint_name = pg.model.auto_ck_ident("dormitory", "length(code) > 0")  # ty: ignore[unresolved-attribute]
    assert ck_err.matches(pgm.legacy_check("length(code) > 0"))
    assert ck_err.matches(ck_err.constraint_name)  # ty: ignore[unresolved-attribute]
    assert not ck_err.matches(pg.Check(Dormitory.code != ""))
    assert not ck_err.matches(123)

    fk_err = pg.ForeignKeyViolationError("fk")
    assert not fk_err.matches(Dormitory.region_id)
    dorm_region_fk = next(
        fk for fk in Dormitory.__pg_resolved_fks__ if fk.columns == ("region_id",)
    )
    fk_err.table_name = "dormitory"  # ty: ignore[unresolved-attribute]
    fk_err.constraint_name = dorm_region_fk.name  # ty: ignore[unresolved-attribute]
    assert fk_err.matches(Dormitory.region_id)
    assert fk_err.matches(
        pg.ForeignKey(
            (Dormitory.region_id,), (Region.region_id,), on_delete=pg.enums.OnDelete.RESTRICT
        )
    )
    assert fk_err.matches(dorm_region_fk.name)
    assert not fk_err.matches(123)
