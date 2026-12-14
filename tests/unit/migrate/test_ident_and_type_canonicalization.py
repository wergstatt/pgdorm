import pytest

import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog

pytestmark = pytest.mark.unit


def test_unquote_simple_idents_preserves_sql_types_keywords_and_multiline_literals() -> None:
    expr = "setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::\"char\")"
    assert pgm_catalog.normalize_sql_expr(expr) == expr
    assert (
        pgm_catalog.normalize_sql_expr('"user" = current_user AND "order" > 0')
        == '"user" = current_user AND "order" > 0'
    )
    assert (
        pgm_catalog.normalize_sql_expr(
            "title   <>\n  'No peanuts\nafter  midnight' AND \"odd\n col\" > 0"
        )
        == "title <> 'No peanuts\nafter  midnight' AND \"odd\n col\" > 0"
    )


def test_normalize_pg_type_quotes_char_time_and_numeric() -> None:
    snap = pgm.TableSnapshot(
        name="t",
        columns=(
            pgm.ColumnSnapshot(name="a", pg_type='"Role"'),
            pgm.ColumnSnapshot(name="b", pg_type='"MySchema"."Role"[]'),
            pgm.ColumnSnapshot(name="c", pg_type="char(5)"),
            pgm.ColumnSnapshot(name="d", pg_type="bpchar(10)"),
            pgm.ColumnSnapshot(name="e", pg_type="time"),
            pgm.ColumnSnapshot(name="f", pg_type="timetz"),
            pgm.ColumnSnapshot(name="g", pg_type="timestamp(3)"),
            pgm.ColumnSnapshot(name="h", pg_type="timestamptz(6)"),
            pgm.ColumnSnapshot(name="i", pg_type="time(2) with time zone"),
            pgm.ColumnSnapshot(name="j", pg_type="numeric(10)"),
        ),
    )
    rt = pgm.TableSnapshot.from_dict(snap.to_dict())
    cmap = {c.name: c.pg_type for c in rt.columns}
    assert cmap == {
        "a": '"Role"',
        "b": '"MySchema"."Role"[]',
        "c": "character(5)",
        "d": "character(10)",
        "e": "time without time zone",
        "f": "time with time zone",
        "g": "timestamp(3) without time zone",
        "h": "timestamp(6) with time zone",
        "i": "time(2) with time zone",
        "j": "numeric(10,0)",
    }


def test_unbounded_varchar_to_text_is_safe_widening() -> None:
    op = pgm.AlterColumnType(
        table="item", column="label", old_type="character varying", new_type="text"
    )
    plan = pgm.compile_plan((op,), schema="public", version="20261203_aaaaaa", title="widen")
    assert plan.hazards == ()
    assert plan.steps[0].hazard_level is pgm.HazardLevel.LOCK_SENSITIVE


def test_diff_check_matches_raw_desired_when_reparse_diverges() -> None:
    raw_expr = (
        "(lifecycle_stage)::text = ANY "
        "((ARRAY['active'::character varying, 'deleted'::character varying])::text[])"
    )
    reparsed_expr = (
        "(lifecycle_stage)::text = ANY "
        "(ARRAY[('active'::character varying)::text, ('deleted'::character varying)::text])"
    )
    col = pgm.ColumnSnapshot(name="experiment_id", pg_type="integer", primary_key=True)
    chk_name = "experiments_lifecycle_stage_check"
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "experiments": pgm.TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(pgm.CheckSnapshot(name=chk_name, expr_sql=raw_expr),),
            )
        },
    )
    des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "experiments": pgm.TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(pgm.CheckSnapshot(name=chk_name, expr_sql=raw_expr),),
            )
        },
    )
    canon_des = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "experiments": pgm.TableSnapshot(
                name="experiments",
                columns=(col,),
                checks=(pgm.CheckSnapshot(name=chk_name, expr_sql=reparsed_expr),),
            )
        },
    )
    assert pgm.diff_snapshots(cur, des, canonical_desired=canon_des) == ()


def test_pk_drift_and_preserved_pk_diff_branches() -> None:
    cur = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "w": pgm.TableSnapshot(
                name="w",
                columns=(
                    pgm.ColumnSnapshot(name="a", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="b", pg_type="integer"),
                ),
                primary_key_columns=("a",),
                primary_key_name="w_pkey",
            )
        },
    )
    des_no_pk = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "w": pgm.TableSnapshot(
                name="w",
                columns=(
                    pgm.ColumnSnapshot(name="a", pg_type="integer"),
                    pgm.ColumnSnapshot(name="b", pg_type="integer"),
                ),
                preserved_constraints=("w_pkey",),
            )
        },
    )
    assert pgm.diff_snapshots(cur, des_no_pk) == ()

    des_moved = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "w": pgm.TableSnapshot(
                name="w",
                columns=(
                    pgm.ColumnSnapshot(name="a", pg_type="integer"),
                    pgm.ColumnSnapshot(name="b", pg_type="integer", primary_key=True),
                ),
                primary_key_columns=("b",),
                primary_key_name="w_pkey",
            )
        },
    )
    ops = pgm.diff_snapshots(cur, des_moved)
    assert any(isinstance(op, pgm.DropConstraint) and op.constraint_kind == "pk" for op in ops)
    assert any(isinstance(op, pgm.AddPrimaryKey) and op.columns == ("b",) for op in ops)

    # Temporal PK tables skip regular PK diffing.
    temp_tbl = pgm.TableSnapshot(
        name="t",
        columns=(
            pgm.ColumnSnapshot(name="t_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="span", pg_type="daterange"),
        ),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="t_pkey", columns=("t_id",), range_column="span", is_primary_key=True
            ),
        ),
    )
    temp_snap = pgm.SchemaSnapshot(schema="public", tables={"t": temp_tbl})
    assert pgm.diff_snapshots(temp_snap, temp_snap) == ()


def test_drop_constraint_and_identity_add_hazards() -> None:
    ops: tuple[pgm.MigrationOp, ...] = (
        pgm.DropConstraint(
            table="memo", name="memo_staff_fkey", constraint_kind=pgm.enums.ConstraintKind.FK
        ),
        pgm.AddColumn(
            table="memo",
            column=pgm.ColumnSnapshot(
                name="memo_id", pg_type="bigint", primary_key=True, identity=True
            ),
        ),
    )
    plan = pgm.compile_plan(ops, schema="public", version="20261203_aaaaaa", title="hazards")
    codes = {h.code for h in plan.hazards}
    assert "drop_constraint" in codes
    assert "add_identity_column_rewrite" in codes
