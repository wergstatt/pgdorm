from dataclasses import replace
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm


def test_snapshot_serialization_and_unvalidated_constraints() -> None:
    s_part = pgm.PartitionSnapshot(strategy="range", columns=("ts",))
    s_temp = pgm.TemporalSnapshot(
        name="tpk", columns=("room_id",), range_column="during", is_primary_key=True
    )
    assert s_part.to_dict()["strategy"] == "range"
    assert s_temp.to_dict()["is_primary_key"] is True

    custom_tbl = pgm.TableSnapshot.from_dict(
        {"name": "x", "columns": [{"name": "x_id", "pg_type": "citext"}]}
    )
    assert custom_tbl.columns[0].pg_type == "citext"


def test_diff_snapshots_and_detect_drift() -> None:
    unval_snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="(('a)b'))"),
                    pgm.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pgm.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=False,
                    ),
                ),
                checks=(pgm.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=False),),
            )
        },
    )
    assert ("t", "fk_unval") in unval_snap.unvalidated_constraints
    assert ("t", "chk_unval") in unval_snap.unvalidated_constraints

    target_snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="'{}'"),
                    pgm.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pgm.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                    pgm.FkSnapshot(
                        name="fk_new",
                        columns=("amt",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                ),
                checks=(pgm.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=True),),
            )
        },
    )
    d_kinds = {op.op_kind for op in pgm.diff_snapshots(unval_snap, target_snap)}
    assert {"set_column_default", "validate_constraint", "add_foreign_key"} <= d_kinds
    assert not pgm.detect_drift(recorded=unval_snap, live=target_snap).in_sync
    assert pgm.detect_drift(recorded=unval_snap, live=unval_snap).items == ()


def test_detect_drift_suppresses_invalid_index_drop_and_handles_cycles() -> None:
    inv_idx = pgm.IndexSnapshot(name="idx_broken", columns=("amt",), valid=False)
    valid_idx = pgm.IndexSnapshot(name="idx_broken", columns=("other",), valid=True)
    snap_with_inv = pgm.SchemaSnapshot(
        schema="public",
        tables=MappingProxyType(
            {
                "t": pgm.TableSnapshot(
                    name="t",
                    columns=(pgm.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                    indexes=(inv_idx,),
                )
            }
        ),
    )
    snap_clean = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(pgm.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                indexes=(valid_idx,),
            )
        },
    )
    inv_drift = pgm.detect_drift(recorded=snap_clean, live=snap_with_inv)
    assert inv_drift.invalid_indexes == (("t", "idx_broken"),)
    assert any(i.kind == "create_index" for i in inv_drift.items)
    assert not any(i.kind == "drop_index" for i in inv_drift.items)

    cyc_a = pgm.TableSnapshot(
        name="cyc_a",
        columns=(
            pgm.ColumnSnapshot(name="cyc_a_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="cyc_b_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="plain_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_a_b",
                columns=("cyc_b_id",),
                ref_schema="public",
                ref_table="cyc_b",
                ref_columns=("cyc_b_id",),
            ),
            pgm.FkSnapshot(
                name="fk_a_plain",
                columns=("plain_id",),
                ref_schema="public",
                ref_table="plain_base",
                ref_columns=("plain_base_id",),
            ),
        ),
    )
    cyc_b = pgm.TableSnapshot(
        name="cyc_b",
        columns=(
            pgm.ColumnSnapshot(name="cyc_b_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="cyc_a_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_b_a",
                columns=("cyc_a_id",),
                ref_schema="public",
                ref_table="cyc_a",
                ref_columns=("cyc_a_id",),
            ),
        ),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="public", tables={}),
        pgm.SchemaSnapshot(schema="public", tables={"cyc_a": cyc_a, "cyc_b": cyc_b}),
    )
    assert any(isinstance(op, pgm.AddForeignKey) and op.fk.name == "fk_a_b" for op in ops)


@pytest.mark.parametrize(
    ("op", "expected_hazard"),
    [
        pytest.param(
            pgm.AddColumn(
                table="t",
                column=pgm.ColumnSnapshot(name="req", pg_type="text", nullable=False),
            ),
            "add_not_null_without_default",
            id="not-null-without-default",
        ),
        pytest.param(
            pgm.AlterColumnType(
                table="t",
                column="c1",
                old_type="character varying(64)",
                new_type="character varying(16)",
            ),
            "alter_column_type_rewrite",
            id="narrow-varchar",
        ),
        pytest.param(
            pgm.AlterColumnType(
                table="t", column="c2", old_type="numeric(10,2)", new_type="numeric(8,2)"
            ),
            "alter_column_type_rewrite",
            id="narrow-numeric",
        ),
        pytest.param(
            pgm.AlterColumnType(table="t", column="c3", old_type="numeric(10,2)", new_type="text"),
            "alter_column_type_rewrite",
            id="numeric-to-text",
        ),
        pytest.param(pgm.EnableRls(table="t", force=False), None, id="enable-rls-no-force"),
        pytest.param(
            pgm.SyncTypeTable(table="empty_tt", pk_column="id", pk_pg_type="text", seeds=()),
            None,
            id="sync-empty-seeds",
        ),
        pytest.param(
            pgm.SyncTypeTable(
                table="str_tt", pk_column="id", pk_pg_type="text", seeds=(("k", "code"),)
            ),
            None,
            id="sync-text-pk",
        ),
    ],
)
def test_compile_plan_hazards_and_ops(op: pgm.MigrationOp, expected_hazard: str | None) -> None:
    plan = pgm.compile_plan((op,), version="20261203_aaaaaa", title="haz", schema="public")
    codes = {h.code for h in plan.hazards}
    if expected_hazard is None:
        assert not codes
    else:
        assert expected_hazard in codes


def test_snapshot_from_tables_filtering_and_normalization() -> None:
    class MixBase(pg.Table, abstract=True):
        shared: pg.Col[str] = pg.col()

    class TmpTbl(pg.Table, temp=True):
        val: pg.Col[int] = pg.col()

    class RoTbl(pg.Table, read_only=True, schema="public"):
        val: pg.Col[int] = pg.col()

    class PlainBase(pg.Table, schema="public"):
        plain_base_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str] = pg.col()

    class NoAct(pg.Table, schema="public"):
        no_act_id: pg.Col[int] = pg.pk()
        plain_base_id: pg.Col[int] = pg.fk(
            PlainBase.plain_base_id, on_delete=pg.enums.OnDelete.NO_ACTION, auto_index=False
        )

    class RichNorm(pg.Table, schema="public"):
        rich_norm_id: pg.Col[int] = pg.pk()
        tags: pg.Col[list[str]] = pg.col()
        score: pg.Col[Annotated[Decimal, pg.Numeric(precision=12)]] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.tags, where=pgm.legacy_where("TRUE")),
                pg.Index(cls.score, where=pgm.legacy_where("(('a)b'))::text")),
                pgm.legacy_check("(('a)b'))::text = 'a)b'"),
            )

    snap = pgm.snapshot_from_tables(
        MixBase, TmpTbl, RoTbl, PlainBase, NoAct, RichNorm, schema="public"
    )
    assert set(snap.tables) == {"plain_base", "no_act", "rich_norm"}
    assert snap.tables["rich_norm"].column_map()["tags"].pg_type == "text[]"
    assert snap.tables["rich_norm"].column_map()["score"].pg_type == "numeric(12,0)"
    by_cols = {ix.columns: ix.where_sql for ix in snap.tables["rich_norm"].indexes}
    assert by_cols[("tags",)] == "true"
    assert by_cols[("score",)] == "'a)b'"
    assert (
        pgm.CreateIndex(
            table="rich_norm",
            index=pgm.IndexSnapshot(name="ix_rich_tags", columns=("tags",), where_sql="score > 0"),
        ).index.where_sql
        == "score > 0"
    )
    assert (
        pgm.AddColumn(
            table="plain_base",
            column=pgm.ColumnSnapshot(name="label", pg_type="text"),
        ).column.pg_type
        == "text"
    )


def _diff_tables(
    current: tuple[pg.AnyTable, ...], desired: tuple[pg.AnyTable, ...]
) -> tuple[pgm.MigrationOp, ...]:
    return pgm.diff_snapshots(
        pgm.snapshot_from_tables(*current, schema="public"),
        pgm.snapshot_from_tables(*desired, schema="public"),
    )


def test_changed_check_expression_with_stable_name_is_migrated() -> None:
    class V1:
        class UnitWidget(pg.Table, schema="public"):
            unit_widget_id: pg.Col[int] = pg.pk(default=pg.identity())
            qty: pg.Col[int] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Check(cls.qty > 0),)

    class V2:
        class UnitWidget(pg.Table, schema="public"):
            unit_widget_id: pg.Col[int] = pg.pk(default=pg.identity())
            qty: pg.Col[int] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Check(cls.qty > 10),)

    ops = _diff_tables((V1.UnitWidget,), (V2.UnitWidget,))
    old_name = V1.UnitWidget.__pg_resolved_checks__[0].name
    drop_idx = next(
        i for i, op in enumerate(ops) if isinstance(op, pgm.DropConstraint) and op.name == old_name
    )
    add_idx = next(i for i, op in enumerate(ops) if isinstance(op, pgm.AddCheck))
    assert drop_idx < add_idx, ops

    # Same-name legacy check whose expression changed in a snapshot also emits Drop + Add.
    s1 = pgm.snapshot_from_tables(V1.UnitWidget, schema="public")
    t1 = s1.tables["unit_widget"]
    c1 = pgm.CheckSnapshot(name="legacy_qty_chk", expr_sql="qty > 0")
    c2 = pgm.CheckSnapshot(name="legacy_qty_chk", expr_sql="qty > 10")
    cur = pgm.SchemaSnapshot(schema="public", tables={"unit_widget": replace(t1, checks=(c1,))})
    des = pgm.SchemaSnapshot(schema="public", tables={"unit_widget": replace(t1, checks=(c2,))})
    legacy_ops = pgm.diff_snapshots(cur, des)
    assert any(
        isinstance(op, pgm.DropConstraint) and op.name == "legacy_qty_chk" for op in legacy_ops
    )
    assert any(
        isinstance(op, pgm.AddCheck) and op.check.expr_sql == "qty > 10" for op in legacy_ops
    )


def test_adding_an_sti_variant_widens_the_generated_variant_check() -> None:
    class UnitShapeType(pg.TypeTable, schema="public"):
        CIRCLE = 1
        SQUARE = 2

    Shape = UnitShapeType

    class V1:
        class UnitFigure(pg.Table, schema="public"):
            unit_figure_id: pg.Col[int] = pg.pk(default=pg.identity())
            unit_shape_type_id: pg.Col[UnitShapeType] = pg.discriminator(UnitShapeType)

        class Circle(UnitFigure, variant=Shape.CIRCLE):
            radius: pg.Col[int] = pg.col()

    class V2:
        class UnitFigure(pg.Table, schema="public"):
            unit_figure_id: pg.Col[int] = pg.pk(default=pg.identity())
            unit_shape_type_id: pg.Col[UnitShapeType] = pg.discriminator(UnitShapeType)

        class Circle(UnitFigure, variant=Shape.CIRCLE):
            radius: pg.Col[int] = pg.col()

        class Square(UnitFigure, variant=Shape.SQUARE):
            side: pg.Col[int] = pg.col()

    assert V1.Circle.__pg_table__ == V2.Circle.__pg_table__ == V2.Square.__pg_table__
    ops = _diff_tables((UnitShapeType, V1.UnitFigure), (UnitShapeType, V2.UnitFigure))
    assert any(isinstance(op, pgm.AddColumn) and op.column.name == "side" for op in ops)
    added_checks = {op.check.expr_sql for op in ops if isinstance(op, pgm.AddCheck)}
    assert any("unit_shape_type_id" in expr and "1, 2" in expr for expr in added_checks), ops
    assert any("side" in expr for expr in added_checks), ops
    assert any("radius" in expr for expr in added_checks), ops


def test_changed_generated_column_expression_is_detected() -> None:
    class V1:
        class UnitTotals(pg.Table, schema="public"):
            unit_totals_id: pg.Col[int] = pg.pk(default=pg.identity())
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 2),)

    class V2:
        class UnitTotals(pg.Table, schema="public"):
            unit_totals_id: pg.Col[int] = pg.pk(default=pg.identity())
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 3),)

    ops = _diff_tables((V1.UnitTotals,), (V2.UnitTotals,))
    assert any(
        isinstance(op, pgm.AlterColumnExpression) and op.column == "gross" and op.stored
        for op in ops
    ), ops

    # Virtual <-> Stored flip falls back to DropColumn + AddColumn in dependency order
    class V3:
        class UnitTotals(pg.Table, schema="public"):
            unit_totals_id: pg.Col[int] = pg.pk(default=pg.identity())
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 3),)

    flip_ops = _diff_tables((V2.UnitTotals,), (V3.UnitTotals,))
    drop_i = next(i for i, o in enumerate(flip_ops) if isinstance(o, pgm.DropColumn))
    add_i = next(i for i, o in enumerate(flip_ops) if isinstance(o, pgm.AddColumn))
    assert drop_i < add_i


def test_new_table_fk_is_created_after_the_referenced_column_and_unique_exist() -> None:
    class V1:
        class UnitCountry(pg.Table, schema="public"):
            unit_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

    class V2:
        class UnitCountry(pg.Table, schema="public"):
            unit_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()
            iso: pg.Col[str] = pg.col(unique=True)

    class UnitCity(pg.Table, schema="public"):
        unit_city_id: pg.Col[int] = pg.pk(default=pg.identity())
        country_iso: pg.Col[str] = pg.fk(V2.UnitCountry.iso, on_delete=pg.enums.OnDelete.NO_ACTION)

    ops = _diff_tables((V1.UnitCountry,), (V2.UnitCountry, UnitCity))
    add_unique_at = next(
        i
        for i, op in enumerate(ops)
        if isinstance(op, pgm.AddUnique) and op.table == "unit_country"
    )
    create_city_at, create_city = next(
        (i, op)
        for i, op in enumerate(ops)
        if isinstance(op, pgm.CreateTable) and op.table.name == "unit_city"
    )
    if create_city.defer_fks:
        fk_at = next(
            i
            for i, op in enumerate(ops)
            if isinstance(op, pgm.AddForeignKey) and op.table == "unit_city"
        )
    else:
        fk_at = create_city_at
    assert fk_at > add_unique_at, [type(op).__name__ for op in ops]


def test_identity_temporal_check_sig_and_rename_hints() -> None:
    s1 = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="seq", pg_type="bigint", identity=False),
                    pgm.ColumnSnapshot(name="old_title", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="during", pg_type="tstzrange", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_old_sig", expr_sql="seq > 0", validated=False),
                    pgm.CheckSnapshot(name="chk_drop_me", expr_sql="seq < 100", validated=True),
                ),
                temporal_constraints=(
                    pgm.TemporalSnapshot(
                        name="t_old_uq",
                        columns=("seq",),
                        range_column="during",
                        is_primary_key=False,
                    ),
                ),
            )
        },
    )
    s2 = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgm.TableSnapshot(
                name="t",
                columns=(
                    pgm.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=False
                    ),
                    pgm.ColumnSnapshot(name="seq", pg_type="bigint", identity=True),
                    pgm.ColumnSnapshot(name="new_title", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="during", pg_type="tstzrange", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_renamed_sig", expr_sql="seq > 0", validated=True),
                    pgm.CheckSnapshot(name="chk_brand_new", expr_sql="seq < 50", validated=True),
                ),
                temporal_constraints=(
                    pgm.TemporalSnapshot(
                        name="t_new_uq",
                        columns=("t_id",),
                        range_column="during",
                        is_primary_key=False,
                    ),
                ),
            )
        },
    )
    ops = pgm.diff_snapshots(s1, s2)
    kinds = {op.op_kind for op in ops}
    assert {
        "add_column_identity",
        "drop_column_identity",
        "add_temporal_constraint",
        "drop_constraint",
        "validate_constraint",
        "add_check",
    } <= kinds
    assert pgm.detect_potential_renames(s1, s2) == (("t", "old_title", "new_title"),)

    # Compile & render coverage for all 4 new ops (including virtual vs stored expression hazards)
    extra_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.AlterColumnExpression(table="t", column="g", new_expr="a * 2", stored=False),
        pgm.AlterColumnExpression(table="t", column="gs", new_expr="a * 3", stored=True),
        pgm.AddColumnIdentity(table="t", column="seq"),
        pgm.DropColumnIdentity(table="t", column="t_id"),
        pgm.AddTemporalConstraint(
            table="t",
            temporal=pgm.TemporalSnapshot(
                name="t_new_uq", columns=("t_id",), range_column="during", is_primary_key=False
            ),
        ),
    )
    plan = pgm.compile_plan(extra_ops, version="20261203_aaaadj", title="extra", schema="public")
    assert any(h.code == "stored_generated_column_rewrite" for h in plan.hazards)
    rendered = pgm.render_python_migration(plan)
    assert "AlterColumnExpression" in rendered
    assert "AddTemporalConstraint" in rendered

    # Self-referential FK + cyclic deferred FKs combined with existing-table AddColumn,
    # renamed validated check, partition_by change, and ambiguous rename detection.
    s_cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "base": pgm.TableSnapshot(
                name="base",
                columns=(
                    pgm.ColumnSnapshot(name="base_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="x", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="y", pg_type="text", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_old_val", expr_sql="base_id > 0", validated=True),
                ),
            ),
            "ev": pgm.TableSnapshot(
                name="ev",
                columns=(pgm.ColumnSnapshot(name="ev_id", pg_type="bigint", primary_key=True),),
            ),
        },
    )
    s_des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "base": pgm.TableSnapshot(
                name="base",
                columns=(
                    pgm.ColumnSnapshot(name="base_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="a", pg_type="text", nullable=False),
                    pgm.ColumnSnapshot(name="b", pg_type="text", nullable=False),
                ),
                checks=(
                    pgm.CheckSnapshot(name="chk_new_val", expr_sql="base_id > 0", validated=True),
                ),
            ),
            "ev": pgm.TableSnapshot(
                name="ev",
                columns=(pgm.ColumnSnapshot(name="ev_id", pg_type="bigint", primary_key=True),),
                partition_by=pgm.PartitionSnapshot(strategy="range", columns=("ev_id",)),
            ),
            "node": pgm.TableSnapshot(
                name="node",
                columns=(
                    pgm.ColumnSnapshot(name="node_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
                    pgm.ColumnSnapshot(name="other_id", pg_type="bigint", nullable=True),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_node_self",
                        columns=("parent_id",),
                        ref_table="node",
                        ref_columns=("node_id",),
                    ),
                    pgm.FkSnapshot(
                        name="fk_node_other",
                        columns=("other_id",),
                        ref_table="other",
                        ref_columns=("other_id",),
                    ),
                ),
            ),
            "other": pgm.TableSnapshot(
                name="other",
                columns=(
                    pgm.ColumnSnapshot(name="other_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="node_id", pg_type="bigint", nullable=True),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="fk_other_node",
                        columns=("node_id",),
                        ref_table="node",
                        ref_columns=("node_id",),
                    ),
                ),
            ),
        },
    )
    ops_mix = pgm.diff_snapshots(s_cur, s_des)
    drop_ev = next(
        i for i, op in enumerate(ops_mix) if isinstance(op, pgm.DropTable) and op.table == "ev"
    )
    create_ev = next(
        i
        for i, op in enumerate(ops_mix)
        if isinstance(op, pgm.CreateTable) and op.table.name == "ev"
    )
    assert drop_ev < create_ev
    assert pgm.detect_potential_renames(s_cur, s_des) == ()


def test_create_table_with_registered_expression_index_emits_function_ddl() -> None:
    from tests.test_support.dorm import Guest

    snap = pgm.snapshot_from_tables(Guest, schema="desk")
    guest_tbl = snap.tables["guest"]
    plan = pgm.compile_plan([pgm.CreateTable(table=guest_tbl)], schema="desk")
    sql = "\n".join(s.sql for s in plan.steps if s.sql)
    assert "CREATE EXTENSION IF NOT EXISTS" in sql
    assert "unaccent" in sql
    assert "CREATE OR REPLACE FUNCTION" in sql
    assert "immutable_unaccent" in sql


def test_compile_plan_collects_explicit_and_default_table_schemas() -> None:
    explicit_tbl = pgm.TableSnapshot(
        name="guest",
        schema="desk",
        columns=(pgm.ColumnSnapshot(name="guest_id", pg_type="bigint", primary_key=True),),
    )
    default_tbl = pgm.TableSnapshot(
        name="note",
        schema="",
        columns=(pgm.ColumnSnapshot(name="note_id", pg_type="bigint", primary_key=True),),
    )
    current = pgm.SchemaSnapshot(schema="public", tables={"guest": explicit_tbl})
    target = pgm.SchemaSnapshot(
        schema="public", tables={"guest": explicit_tbl, "note": default_tbl}
    )
    ops = (
        pgm.AddColumn(
            table="guest", column=pgm.ColumnSnapshot(name="badge", pg_type="text", nullable=True)
        ),
        pgm.AddColumn(
            table="note", column=pgm.ColumnSnapshot(name="body", pg_type="text", nullable=True)
        ),
    )
    plan = pgm.compile_plan(
        ops,
        version="20261205_aaaaaa",
        title="multi_schema",
        schema="public",
        current_snapshot=current,
        target_snapshot=target,
    )
    sql = "\n".join(s.sql for s in plan.steps if s.sql)
    assert "ALTER TABLE desk.guest" in sql
    assert "ALTER TABLE public.note" in sql
