import pytest

import pgdorm as pg
import pgdorm.migrate as pgm


@pytest.mark.unit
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


@pytest.mark.unit
def test_singularize_edge_cases() -> None:
    assert pgm.singularize_ident("movies") == "movie"
    assert pgm.singularize_ident("analyses") == "analysis"
    assert pgm.singularize_ident("aliases") == "alias"
    assert pgm.singularize_ident("atlas") == "atlas"
    assert pgm.singularize_ident("physics") == "physics"


@pytest.mark.unit
def test_set_default_fk_duplicate_pk_ref_and_preserved_constraints() -> None:
    class MediaType(pg.Table, strict_pk=False):
        media_type_id: pg.Col[int] = pg.pk()
        label: pg.Col[str] = pg.col()

    class TrackItem(pg.Table, strict_pk=False, preserved_constraints=("fk_keep", "chk_keep")):
        a_id: pg.Col[int] = pg.col()
        b_id: pg.Col[int] = pg.col()
        media_type_id: pg.Col[int] = pg.fk(
            MediaType.media_type_id, on_delete="set_default", auto_index=False
        )
        __constraints__ = (pg.PrimaryKey("b_id", "a_id", "b_id"),)

    snap = pgm.snapshot_from_tables(MediaType, TrackItem, schema="public")
    t_snap = snap.tables["track_item"]
    assert t_snap.pk_columns() == ("b_id", "a_id")
    assert t_snap.foreign_keys[0].on_delete == "SET DEFAULT"
    assert t_snap.preserved_constraints == ("fk_keep", "chk_keep")

    cur_tbl = pgm.TableSnapshot(
        name="track_item",
        columns=t_snap.columns,
        primary_key_columns=("b_id", "a_id"),
        foreign_keys=(
            *t_snap.foreign_keys,
            pgm.FkSnapshot(
                name="fk_keep",
                columns=("a_id",),
                ref_schema="public",
                ref_table="media_type",
                ref_columns=("media_type_id",),
            ),
        ),
        checks=(pgm.CheckSnapshot(name="chk_keep", expr_sql="a_id > 0"),),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="public", tables={"track_item": cur_tbl}),
        pgm.SchemaSnapshot(schema="public", tables={"track_item": t_snap}),
    )
    assert ops == ()


@pytest.mark.unit
def test_drop_constraint_and_identity_add_hazards() -> None:
    ops: tuple[pgm.MigrationOp, ...] = (
        pgm.DropConstraint(table="memo", name="memo_staff_fkey", constraint_kind="fk"),
        pgm.AddColumn(
            table="memo",
            column=pgm.ColumnSnapshot(
                name="memo_id", pg_type="bigint", primary_key=True, identity=True
            ),
        ),
    )
    plan = pgm.compile_plan(ops, schema="public", version="0001", name="hazards")
    codes = {h.code for h in plan.hazards}
    assert "drop_constraint" in codes
    assert "add_identity_column_rewrite" in codes


@pytest.mark.unit
def test_bind_mode_suggest_and_scaffold_all_table_shapes() -> None:
    snap = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "alembic_version": pgm.TableSnapshot(
                name="alembic_version",
                columns=(pgm.ColumnSnapshot(name="version_num", pg_type="text", primary_key=True),),
            ),
            "status_type": pgm.TableSnapshot(
                name="status_type",
                columns=(
                    pgm.ColumnSnapshot(name="status_type_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            ),
            "media_type": pgm.TableSnapshot(
                name="media_type",
                columns=(
                    pgm.ColumnSnapshot(name="media_type_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="name", pg_type="character varying"),
                ),
            ),
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="character(4)"),
                ),
            ),
            "temporal_item": pgm.TableSnapshot(
                name="temporal_item",
                columns=(
                    pgm.ColumnSnapshot(name="temporal_item_id", pg_type="bigint"),
                    pgm.ColumnSnapshot(name="span", pg_type="daterange"),
                ),
                temporal_constraints=(
                    pgm.TemporalSnapshot(
                        name="temporal_item_pkey",
                        columns=("temporal_item_id",),
                        range_column="span",
                        is_primary_key=True,
                    ),
                ),
            ),
            "part_tbl": pgm.TableSnapshot(
                name="part_tbl",
                columns=(
                    pgm.ColumnSnapshot(name="aid", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="parent_id", pg_type="bigint"),
                    pgm.ColumnSnapshot(name="self_ref", pg_type="integer"),
                ),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="part_tbl_parent_fkey",
                        columns=("parent_id",),
                        ref_schema="public",
                        ref_table="parent",
                        ref_columns=("parent_id",),
                    ),
                    pgm.FkSnapshot(
                        name="part_tbl_aid_fkey",
                        columns=("aid",),
                        ref_schema="public",
                        ref_table="parent",
                        ref_columns=("parent_id",),
                    ),
                    pgm.FkSnapshot(
                        name="part_tbl_self_fkey",
                        columns=("self_ref",),
                        ref_schema="public",
                        ref_table="part_tbl",
                        ref_columns=("aid",),
                    ),
                ),
                partition_by=pgm.PartitionSnapshot(strategy="HASH", columns=("aid",)),
            ),
        },
    )
    am = pgm.suggest_adoption_map(snap, mode="bind", type_tables=frozenset({"status_type"}))
    assert "alembic_version" in am.ignore_tables
    assert am.tables["status_type"].as_type_table is True

    res = pgm.scaffold_models(
        snap,
        adoption=am,
        type_table_rows={"status_type": (("1", "open"),)},
        mode="bind",
    )
    assert "class MediaType(pg.Table, strict_pk=False):" in res.code
    assert "pg.CustomType(pg_type='character varying')" in res.code
    assert "pg.CustomType(pg_type='character(4)')" in res.code
    assert "auto_index=False" in res.code
    assert "class Parent(pg.Table):" in res.code
    assert "class TemporalItem(pg.Table):" in res.code
    assert "class PartTbl(pg.Table, strict_pk=False," in res.code


@pytest.mark.unit
def test_build_adoption_ops_rebinds_fks_referencing_demoted_composite_pk() -> None:
    live = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(
                    pgm.ColumnSnapshot(name="a_id", pg_type="integer", primary_key=True),
                    pgm.ColumnSnapshot(name="b_id", pg_type="integer", primary_key=True),
                ),
                primary_key_columns=("b_id", "a_id"),
                primary_key_name="parent_custom_pkey",
            ),
            "other": pgm.TableSnapshot(
                name="other",
                columns=(pgm.ColumnSnapshot(name="other_id", pg_type="bigint", primary_key=True),),
                primary_key_columns=("other_id",),
            ),
            "child": pgm.TableSnapshot(
                name="child",
                columns=(
                    pgm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="a_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="b_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="other_id", pg_type="bigint"),
                ),
                primary_key_columns=("child_id",),
                foreign_keys=(
                    pgm.FkSnapshot(
                        name="child_parent_fkey",
                        columns=("b_id", "a_id"),
                        ref_schema="public",
                        ref_table="parent",
                        ref_columns=("b_id", "a_id"),
                    ),
                    pgm.FkSnapshot(
                        name="child_other_fkey",
                        columns=("other_id",),
                        ref_schema="public",
                        ref_table="other",
                        ref_columns=("other_id",),
                    ),
                ),
            ),
        },
    )
    desired = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "parent": pgm.TableSnapshot(
                name="parent",
                columns=(
                    pgm.ColumnSnapshot(
                        name="parent_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="a_id", pg_type="integer"),
                    pgm.ColumnSnapshot(name="b_id", pg_type="integer"),
                ),
                primary_key_columns=("parent_id",),
                unique_constraints=(
                    pgm.UniqueSnapshot(name="parent_b_id_a_id_key", columns=("b_id", "a_id")),
                ),
            ),
            "other": live.tables["other"],
            "child": live.tables["child"],
        },
    )
    adoption = pgm.AdoptionMap(
        tables={"parent": pgm.TableMapping(target="parent", pk_strategy="add_surrogate")}
    )
    ops = pgm.build_adoption_ops(live, desired, adoption)
    drop_fk_i = next(
        i
        for i, o in enumerate(ops)
        if isinstance(o, pgm.DropConstraint) and o.name == "child_parent_fkey"
    )
    drop_pk_i = next(
        i
        for i, o in enumerate(ops)
        if isinstance(o, pgm.DropConstraint) and o.name == "parent_custom_pkey"
    )
    add_uq_i = next(
        i for i, o in enumerate(ops) if isinstance(o, pgm.AddUnique) and o.table == "parent"
    )
    add_fk_i = next(
        i for i, o in enumerate(ops) if isinstance(o, pgm.AddForeignKey) and o.table == "child"
    )
    assert drop_fk_i < drop_pk_i < add_fk_i
    add_uq_op = ops[add_uq_i]
    assert isinstance(add_uq_op, pgm.AddUnique)
    assert add_uq_op.transactional_only is True
    assert add_uq_i < add_fk_i

    # Also exercise build_adoption_ops when no PK is demoted (pure bind/keep path).
    noop_ops = pgm.build_adoption_ops(live, live, pgm.AdoptionMap())
    assert noop_ops == ()


@pytest.mark.unit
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
