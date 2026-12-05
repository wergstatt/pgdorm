import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._assimilate as pgm_assimilate

pytestmark = pytest.mark.unit


def test_unquote_simple_idents_preserves_sql_types_and_keywords() -> None:
    expr = "setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::\"char\")"
    expected = (
        "setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::\"char\")"
    )

    class SearchDoc(pg.Table, schema="public"):
        search_doc_id: pg.Col[int] = pg.pk()
        title: pg.Col[str]
        search_vec: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pgm.legacy_generated(cls.search_vec, expr),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pgm.legacy_check('"user" = current_user AND "order" > 0'),)

    snap = pgm.snapshot_from_tables(SearchDoc, schema="public")
    tbl = snap.tables["search_doc"]
    vec_col = next(c for c in tbl.columns if c.name == "search_vec")
    assert vec_col.generated_expr == expected
    assert tbl.checks[0].expr_sql == '"user" = current_user AND "order" > 0'


def test_expression_whitespace_collapses_outside_literals_only() -> None:
    class HouseRule(pg.Table, schema="public"):
        house_rule_id: pg.Col[int] = pg.pk()
        rule: pg.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pgm.legacy_check(
                    "rule   <>\n  'No peanuts\nafter  midnight' AND \"odd\n col\" > 0"
                ),
            )

    (check,) = pgm.snapshot_from_tables(HouseRule, schema="public").tables["house_rule"].checks
    assert check.expr_sql == "rule <> 'No peanuts\nafter  midnight' AND \"odd\n col\" > 0"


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


def test_singularize_edge_cases() -> None:
    assert pgm_assimilate.singularize_ident("movies") == "movie"
    assert pgm_assimilate.singularize_ident("analyses") == "analysis"
    assert pgm_assimilate.singularize_ident("aliases") == "alias"
    assert pgm_assimilate.singularize_ident("atlas") == "atlas"
    assert pgm_assimilate.singularize_ident("physics") == "physics"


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


def test_replay_add_foreign_key_is_deterministic() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", primary_key=True),),
            ),
            "child": pgm.TableSnapshot(
                name="child",
                columns=(
                    pgm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint"),
                ),
            ),
        },
    )
    fk = pgm.FkSnapshot(
        name="child_parent_id_fkey",
        columns=("parent_id",),
        ref_table="parent",
        ref_columns=("parent_id",),
    )
    after = pgm.apply_ops(snap, (pgm.AddForeignKey(table="child", fk=fk),))
    assert [f.name for f in after.tables["child"].foreign_keys] == ["child_parent_id_fkey"]
    assert after.tables["child"].foreign_keys[0].validated is True
