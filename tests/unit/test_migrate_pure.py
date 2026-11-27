from decimal import Decimal
from types import MappingProxyType
from typing import Annotated

import pytest

import pgdorm as pg


def test_snapshot_serialization_and_unvalidated_constraints() -> None:
    s_part = pg.PartitionSnapshot(strategy="range", columns=("ts",))
    s_temp = pg.TemporalSnapshot(
        name="tpk", columns=("room_id",), range_column="during", is_primary_key=True
    )
    assert s_part.to_dict()["strategy"] == "range"
    assert s_temp.to_dict()["is_primary_key"] is True

    custom_tbl = pg.TableSnapshot.from_dict(
        {"name": "x", "columns": [{"name": "x_id", "pg_type": "citext"}]}
    )
    assert custom_tbl.columns[0].pg_type == "citext"


def test_diff_snapshots_and_detect_drift() -> None:
    unval_snap = pg.SchemaSnapshot(
        schema="public",
        tables={
            "t": pg.TableSnapshot(
                name="t",
                columns=(
                    pg.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pg.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="(('a)b'))"),
                    pg.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pg.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pg.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=False,
                    ),
                ),
                checks=(pg.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=False),),
            )
        },
    )
    assert ("t", "fk_unval") in unval_snap.unvalidated_constraints
    assert ("t", "chk_unval") in unval_snap.unvalidated_constraints

    target_snap = pg.SchemaSnapshot(
        schema="public",
        tables={
            "t": pg.TableSnapshot(
                name="t",
                columns=(
                    pg.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pg.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="'{}'"),
                    pg.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pg.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pg.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                    pg.FkSnapshot(
                        name="fk_new",
                        columns=("amt",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                ),
                checks=(pg.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=True),),
            )
        },
    )
    d_kinds = {op.op_kind for op in pg.diff_snapshots(unval_snap, target_snap)}
    assert {"set_column_default", "validate_constraint", "add_foreign_key"} <= d_kinds
    assert not pg.detect_drift(recorded=unval_snap, live=target_snap).in_sync
    assert pg.detect_drift(recorded=unval_snap, live=unval_snap).items == ()


def test_detect_drift_suppresses_invalid_index_drop_and_handles_cycles() -> None:
    inv_idx = pg.IndexSnapshot(name="idx_broken", columns=("amt",), valid=False)
    valid_idx = pg.IndexSnapshot(name="idx_broken", columns=("other",), valid=True)
    snap_with_inv = pg.SchemaSnapshot(
        schema="public",
        tables=MappingProxyType(
            {
                "t": pg.TableSnapshot(
                    name="t",
                    columns=(pg.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                    indexes=(inv_idx,),
                )
            }
        ),
    )
    snap_clean = pg.SchemaSnapshot(
        schema="public",
        tables={
            "t": pg.TableSnapshot(
                name="t",
                columns=(pg.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                indexes=(valid_idx,),
            )
        },
    )
    inv_drift = pg.detect_drift(recorded=snap_clean, live=snap_with_inv)
    assert inv_drift.invalid_indexes == (("t", "idx_broken"),)
    assert any(i.kind == "create_index" for i in inv_drift.items)
    assert not any(i.kind == "drop_index" for i in inv_drift.items)

    cyc_a = pg.TableSnapshot(
        name="cyc_a",
        columns=(
            pg.ColumnSnapshot(name="cyc_a_id", pg_type="bigint", primary_key=True),
            pg.ColumnSnapshot(name="cyc_b_id", pg_type="bigint"),
            pg.ColumnSnapshot(name="plain_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pg.FkSnapshot(
                name="fk_a_b",
                columns=("cyc_b_id",),
                ref_schema="public",
                ref_table="cyc_b",
                ref_columns=("cyc_b_id",),
            ),
            pg.FkSnapshot(
                name="fk_a_plain",
                columns=("plain_id",),
                ref_schema="public",
                ref_table="plain_base",
                ref_columns=("plain_base_id",),
            ),
        ),
    )
    cyc_b = pg.TableSnapshot(
        name="cyc_b",
        columns=(
            pg.ColumnSnapshot(name="cyc_b_id", pg_type="bigint", primary_key=True),
            pg.ColumnSnapshot(name="cyc_a_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pg.FkSnapshot(
                name="fk_b_a",
                columns=("cyc_a_id",),
                ref_schema="public",
                ref_table="cyc_a",
                ref_columns=("cyc_a_id",),
            ),
        ),
    )
    ops = pg.diff_snapshots(
        pg.SchemaSnapshot(schema="public", tables={}),
        pg.SchemaSnapshot(schema="public", tables={"cyc_a": cyc_a, "cyc_b": cyc_b}),
    )
    assert any(isinstance(op, pg.AddForeignKey) and op.fk.name == "fk_a_b" for op in ops)


@pytest.mark.parametrize(
    ("op", "expected_hazard"),
    [
        pytest.param(
            pg.AddColumn(
                table="t",
                column=pg.ColumnSnapshot(name="req", pg_type="text", nullable=False),
            ),
            "add_not_null_without_default",
            id="not-null-without-default",
        ),
        pytest.param(
            pg.AlterColumnType(
                table="t",
                column="c1",
                old_type="character varying(64)",
                new_type="character varying(16)",
            ),
            "alter_column_type_rewrite",
            id="narrow-varchar",
        ),
        pytest.param(
            pg.AlterColumnType(
                table="t", column="c2", old_type="numeric(10,2)", new_type="numeric(8,2)"
            ),
            "alter_column_type_rewrite",
            id="narrow-numeric",
        ),
        pytest.param(
            pg.AlterColumnType(table="t", column="c3", old_type="numeric(10,2)", new_type="text"),
            "alter_column_type_rewrite",
            id="numeric-to-text",
        ),
        pytest.param(pg.EnableRls(table="t", force=False), None, id="enable-rls-no-force"),
        pytest.param(
            pg.SyncTypeTable(table="empty_tt", pk_column="id", pk_pg_type="text", seeds=()),
            None,
            id="sync-empty-seeds",
        ),
        pytest.param(
            pg.SyncTypeTable(
                table="str_tt", pk_column="id", pk_pg_type="text", seeds=(("k", "code"),)
            ),
            None,
            id="sync-text-pk",
        ),
    ],
)
def test_compile_plan_hazards_and_ops(op: pg.MigrationOp, expected_hazard: str | None) -> None:
    plan = pg.compile_plan((op,), version="0001", name="haz", schema="public")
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

    class RoTbl(pg.Table, read_only=True):
        val: pg.Col[int] = pg.col()

    class PlainBase(pg.Table, name="plain_base"):
        plain_base_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str] = pg.col()

    class NoActionChild(pg.Table, name="no_act"):
        no_act_id: pg.Col[int] = pg.pk()
        plain_base_id: pg.Col[int] = pg.fk(
            PlainBase.plain_base_id, on_delete="no_action", auto_index=False
        )

    class RichNorm(pg.Table, name="rich_norm"):
        rich_norm_id: pg.Col[int] = pg.pk()
        tags: pg.Col[list[str]] = pg.col()
        score: pg.Col[Annotated[Decimal, pg.Numeric(precision=12)]] = pg.col()
        __constraints__ = (
            pg.Index(tags, name="idx_rich_tags", where="TRUE"),
            pg.Check(expr_sql="(('a)b'))::text = 'a)b'", name="chk_paren_lit"),
        )

    snap = pg.snapshot_from_tables(
        MixBase, TmpTbl, RoTbl, PlainBase, NoActionChild, RichNorm, schema="public"
    )
    assert set(snap.tables) == {"plain_base", "no_act", "rich_norm"}
    assert snap.tables["rich_norm"].column_map()["tags"].pg_type == "text[]"
    assert snap.tables["rich_norm"].column_map()["score"].pg_type == "numeric(12)"
    assert snap.tables["rich_norm"].indexes[0].where_sql == "true"
    assert pg.create_index("t", "c", where_sql="(('a)b'))::text").index.where_sql == "'a)b'"
    assert pg.add_column(PlainBase.label).column.pg_type == "text"
