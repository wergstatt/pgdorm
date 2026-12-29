"""Live PostgreSQL & Hypothesis tests for column-type-change dependency ordering."""

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB

pytestmark = pytest.mark.integration


async def _apply_snapshot_diff(
    pg_db: TestDB,
    cur_tbl: pgdm.TableSnapshot,
    des_tbl: pgdm.TableSnapshot,
    *,
    online: bool = True,
) -> pgdm.MigrationPlan:
    cur_snap = pgdm.SchemaSnapshot(schema="public", tables={cur_tbl.name: cur_tbl})
    des_snap = pgdm.SchemaSnapshot(schema="public", tables={des_tbl.name: des_tbl})
    ops = pgdm.diff_snapshots(cur_snap, des_snap)
    plan = pgdm.compile_plan(
        ops,
        schema="public",
        title="type_change",
        online=online,
        current_snapshot=cur_snap,
        target_snapshot=des_snap,
    )
    await pgdm.apply_ddl(pg_db, *ops, schema="public", online=online)
    return plan


async def test_column_type_change_drops_dependent_check_and_partial_index_first(
    pg_db: TestDB,
) -> None:
    # 1. Check constraint: bool | None with CHECK (active IS TRUE) -> text without check
    v1_chk = pgdm.TableSnapshot(
        name="room_chk",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="room_chk_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="active", pg_type="boolean", nullable=True),
        ),
        primary_key_columns=("room_chk_id",),
        checks=(
            pgdm.CheckSnapshot(name="ck__room_chk__active_is_true", expr_sql="active IS TRUE"),
        ),
    )
    v2_chk = pgdm.TableSnapshot(
        name="room_chk",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="room_chk_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="active", pg_type="text", nullable=True),
        ),
        primary_key_columns=("room_chk_id",),
    )
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=v1_chk), schema="public")
    plan_chk = await _apply_snapshot_diff(pg_db, v1_chk, v2_chk)
    kinds_chk = [op.op_kind for op in plan_chk.ops]
    assert kinds_chk.index("drop_constraint") < kinds_chk.index("alter_column_type")

    # 2. Partial index & opclass index: double precision with WHERE value > 0.5 -> text with new
    #    text_pattern_ops index in one migration, emitting unindexed-window hazard warning.
    v1_ix = pgdm.TableSnapshot(
        name="room_ix",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="room_ix_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="val", pg_type="double precision", nullable=True),
        ),
        primary_key_columns=("room_ix_id",),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix__room_ix__val_gt",
                columns=("val",),
                where_sql="val > 0.5",
            ),
        ),
    )
    v2_ix = pgdm.TableSnapshot(
        name="room_ix",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="room_ix_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="val", pg_type="text", nullable=True),
        ),
        primary_key_columns=("room_ix_id",),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix__room_ix__val_pat",
                columns=("val",),
                opclasses=("text_pattern_ops",),
            ),
        ),
    )
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=v1_ix), schema="public")
    plan_ix = await _apply_snapshot_diff(pg_db, v1_ix, v2_ix, online=True)
    kinds_ix = [op.op_kind for op in plan_ix.ops]
    assert (
        kinds_ix.index("drop_index")
        < kinds_ix.index("alter_column_type")
        < kinds_ix.index("create_index")
    )
    assert any(h.code == "unindexed_type_change_window" for h in plan_ix.hazards)


@given(
    has_check=st.booleans(),
    has_index=st.booleans(),
    has_unique=st.booleans(),
    has_generated=st.booleans(),
    has_default=st.booleans(),
    keep_new_default=st.booleans(),
    keep_new_index=st.booleans(),
)
@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
async def test_hypothesis_column_type_change_with_dependents_applies_in_one_migration(
    pg_db: TestDB,
    has_check: bool,
    has_index: bool,
    has_unique: bool,
    has_generated: bool,
    has_default: bool,
    keep_new_default: bool,
    keep_new_index: bool,
) -> None:
    tag = (
        f"{int(has_check)}{int(has_index)}{int(has_unique)}"
        f"{int(has_generated)}{int(has_default)}{int(keep_new_default)}{int(keep_new_index)}"
    )
    tname = f"hyp_tc_{tag}"
    cols_v1 = [
        pgdm.ColumnSnapshot(name=f"{tname}_id", pg_type="bigint", primary_key=True),
        pgdm.ColumnSnapshot(
            name="metric",
            pg_type="integer",
            nullable=True,
            default_sql="10" if has_default else None,
        ),
    ]
    if has_generated:
        cols_v1.append(
            pgdm.ColumnSnapshot(
                name="metric_doubled",
                pg_type="integer",
                nullable=True,
                generated_expr="metric * 2",
                generated_stored=True,
            )
        )
    v1 = pgdm.TableSnapshot(
        name=tname,
        schema="public",
        columns=tuple(cols_v1),
        primary_key_columns=(f"{tname}_id",),
        checks=(
            (pgdm.CheckSnapshot(name=f"ck_{tname}_pos", expr_sql="metric > 0"),)
            if has_check
            else ()
        ),
        unique_constraints=(
            (pgdm.UniqueSnapshot(name=f"uq_{tname}_metric", columns=("metric",)),)
            if has_unique
            else ()
        ),
        indexes=(
            (
                pgdm.IndexSnapshot(
                    name=f"ix_{tname}_pos",
                    columns=("metric",),
                    where_sql="metric > 0",
                ),
            )
            if has_index
            else ()
        ),
    )

    cols_v2 = [
        pgdm.ColumnSnapshot(name=f"{tname}_id", pg_type="bigint", primary_key=True),
        pgdm.ColumnSnapshot(
            name="metric",
            pg_type="text",
            nullable=True,
            default_sql="'ten'" if keep_new_default else None,
        ),
    ]
    if has_generated:
        cols_v2.append(
            pgdm.ColumnSnapshot(
                name="metric_doubled",
                pg_type="text",
                nullable=True,
                generated_expr="metric || '_2'",
                generated_stored=True,
            )
        )
    v2 = pgdm.TableSnapshot(
        name=tname,
        schema="public",
        columns=tuple(cols_v2),
        primary_key_columns=(f"{tname}_id",),
        checks=(
            (pgdm.CheckSnapshot(name=f"ck_{tname}_nonempty", expr_sql="metric <> ''"),)
            if has_check
            else ()
        ),
        unique_constraints=(
            (pgdm.UniqueSnapshot(name=f"uq_{tname}_metric_txt", columns=("metric",)),)
            if has_unique
            else ()
        ),
        indexes=(
            (
                pgdm.IndexSnapshot(
                    name=f"ix_{tname}_txt",
                    columns=("metric",),
                    opclasses=("text_pattern_ops",),
                ),
            )
            if keep_new_index
            else ()
        ),
    )

    await pgdm.apply_ddl(
        pg_db,
        pgdm.DropTable(table=tname, schema="public"),
        schema="public",
    )
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=v1), schema="public")
    await _apply_snapshot_diff(pg_db, v1, v2, online=True)

    live = await pgdm.introspect_schema(pg_db)
    assert live.tables[tname].column_map()["metric"].pg_type == "text"
