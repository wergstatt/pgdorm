from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.migrate.enums import CommentPolicy
from tests.test_support.dorm import DoorEvent, Guest, RoomAvailability

pytestmark = pytest.mark.unit


def test_nd_array_type_resolution_and_auto_check() -> None:
    resolved_2d = pg.model._types.resolve_pg_type(list[list[pg.Int4]], col_origin=pg.Col)
    assert resolved_2d.pg_type == "int4[][]"
    assert resolved_2d.array_dims == 2

    resolved_3d = pg.model._types.resolve_pg_type(list[list[list[str]]], col_origin=pg.Col)
    assert resolved_3d.pg_type == "text[][][]"
    assert resolved_3d.array_dims == 3


def test_unlogged_table_lint_and_ddl() -> None:
    assert RoomAvailability.__pg_unlogged__ is True
    assert RoomAvailability._to_ir_spec().unlogged is True

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*temp=True"):

        class BadTempUnlogged(pg.Table, unlogged=True, temp=True):
            bad_temp_unlogged_id: pg.Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*PartitionBy"):

        class BadPartUnlogged(pg.Table, schema="dorm", unlogged=True):
            bad_part_unlogged_id: pg.Col[int] = pg.pk(default=pg.identity())
            bucket: pg.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.PartitionBy(strategy=pg.enums.PartitionStrategy.HASH, columns=("bucket",)),
                )


def test_set_table_persistence_op_diff_and_hazards() -> None:
    base = pgm.snapshot_from_tables(RoomAvailability, schema="dorm")
    logged_tbl = replace(base.tables["room_availability"], unlogged=False)
    logged_snap = replace(base, tables={"room_availability": logged_tbl})

    ops = pgm.diff_snapshots(logged_snap, base)
    persist_ops = [op for op in ops if op.op_kind == "set_table_persistence"]
    assert len(persist_ops) == 1
    op = persist_ops[0]
    assert op.hazards(is_new_table=True) == ()
    hazards = op.hazards(is_new_table=False)
    assert len(hazards) == 1
    assert hazards[0].level is pgm.HazardLevel.LOCK_SENSITIVE
    assert op.apply(logged_snap).tables["room_availability"].unlogged is True
    plan = pgm.compile_plan([op], schema="dorm")
    assert "SET UNLOGGED" in (plan.steps[0].sql or "")


def test_model_comments_and_policy_diff() -> None:
    assert Guest.__pg_comment__ == "Registered elephant guests across all dormitories."
    assert Guest.__pg_columns__["email"].comment == (
        "Primary contact email for booking confirmations."
    )

    des = pgm.snapshot_from_tables(Guest, schema="dorm", schema_comment="Main dormitory schema.")
    cur_guest = replace(
        des.tables["guest"],
        comment="Old table comment",
        columns=tuple(
            replace(c, comment="Legacy undeclared col comment" if c.name == "first_name" else None)
            for c in des.tables["guest"].columns
        ),
    )
    cur = replace(des, tables={"guest": cur_guest}, schema_comment=None)

    ops_ignore = pgm.diff_snapshots(cur, des, comment_policy=CommentPolicy.IGNORE_UNDECLARED)
    comment_ops_ignore = [op for op in ops_ignore if op.op_kind == "set_comment"]
    assert len(comment_ops_ignore) == 3

    ops_manage = pgm.diff_snapshots(cur, des, comment_policy=CommentPolicy.MANAGE)
    comment_ops_manage = [op for op in ops_manage if op.op_kind == "set_comment"]
    assert len(comment_ops_manage) == 4
    # Unchanged schema_comment must emit zero ops; clearing it respects comment_policy:
    assert pgm.diff_snapshots(des, des) == ()
    des_no_schema_comment = replace(des, schema_comment=None)
    assert pgm.diff_snapshots(des, des_no_schema_comment) == ()
    clear_ops = pgm.diff_snapshots(des, des_no_schema_comment, comment_policy=CommentPolicy.MANAGE)
    clear_comments = [op for op in clear_ops if op.op_kind == "set_comment"]
    assert len(clear_comments) == 1
    assert clear_comments[0].apply(des).schema_comment is None

    # Existing-table index diff propagates `partitioned` flag accurately:
    part_des = pgm.snapshot_from_tables(DoorEvent, schema="ops")
    part_cur = replace(
        part_des,
        tables={"door_event": replace(part_des.tables["door_event"], indexes=())},
    )
    part_idx_ops = [
        op for op in pgm.diff_snapshots(part_cur, part_des) if isinstance(op, pgm.CreateIndex)
    ]
    assert part_idx_ops
    assert all(op.partitioned is True for op in part_idx_ops)
    plain_cur = replace(des, tables={"guest": replace(des.tables["guest"], indexes=())})
    plain_idx_ops = [
        op for op in pgm.diff_snapshots(plain_cur, des) if isinstance(op, pgm.CreateIndex)
    ]
    assert plain_idx_ops
    assert all(op.partitioned is False for op in plain_idx_ops)

    assert des.to_dict()["schema_comment"] == "Main dormitory schema."
    applied = cur
    for op in comment_ops_manage:
        applied = op.apply(applied)
    assert applied.schema_comment == "Main dormitory schema."
    assert applied.tables["guest"].comment == Guest.__pg_comment__
    assert applied.tables["guest"].column_map()["first_name"].comment is None
    plan = pgm.compile_plan(comment_ops_manage, schema="dorm")
    sqls = "\n".join(s.sql or "" for s in plan.steps)
    assert "COMMENT ON SCHEMA dorm IS 'Main dormitory schema.'" in sqls
    assert "COMMENT ON TABLE dorm.guest IS" in sqls
    assert "COMMENT ON COLUMN dorm.guest.first_name IS NULL" in sqls

    app = pgm.MigrationApp(
        schemas=("desk",),
        tables=(Guest,),
        comments={"schema": "Main dormitory schema."},
        comment_policy=CommentPolicy.MANAGE,
    )
    assert app.comment_policy is CommentPolicy.MANAGE


def test_non_btree_and_expression_index_snapshots() -> None:
    gin_snap = pgm.IndexSnapshot(
        name="ix_guest_prefs_gin",
        columns=("preferences",),
        using="gin",
        opclass="jsonb_path_ops",
        exprs=("lower(email)",),
    )
    assert pgm.IndexSnapshot.from_dict(gin_snap.to_dict()) == gin_snap
    plan = pgm.compile_plan([pgm.CreateIndex(table="guest", index=gin_snap)], schema="dorm")
    step_sql = plan.steps[0].sql or ""
    assert "USING gin" in step_sql
    assert "jsonb_path_ops" in step_sql
    assert "(lower(email))" in step_sql

    with pytest.raises(pg.SchemaLintError, match="Duplicate index name"):

        class DupExprIdx(pg.Table, schema="dorm"):
            dup_expr_idx_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(pg.func("lower", cls.email)),
                    pg.Index(pg.func("lower", cls.email)),
                )
