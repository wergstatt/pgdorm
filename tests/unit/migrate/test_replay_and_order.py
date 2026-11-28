import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import pgdorm as pg
import pgdorm.migrate as pgm

_PG_TYPES = ("bigint", "integer", "text", "boolean", "uuid", "character varying(40)")
_TABLE_NAMES = ("alpha", "beta", "gamma", "delta")
_COL_NAMES = ("c1", "c2", "c3", "c4")


@st.composite
def _schema_snapshot_strategy(draw: st.DrawFn) -> pgm.SchemaSnapshot:
    chosen_tables = draw(
        st.lists(st.sampled_from(_TABLE_NAMES), min_size=0, max_size=3, unique=True)
    )
    tables: dict[str, pgm.TableSnapshot] = {}
    for tname in chosen_tables:
        pk_name = f"{tname}_id"
        pk_id = draw(st.booleans())
        cols: list[pgm.ColumnSnapshot] = [
            pgm.ColumnSnapshot(
                name=pk_name,
                pg_type="bigint",
                nullable=False,
                not_null_constraint=f"{tname}_{pk_name}_not_null",
                primary_key=True,
                identity=pk_id,
            )
        ]
        extra_names = draw(
            st.lists(st.sampled_from(_COL_NAMES), min_size=0, max_size=3, unique=True)
        )
        for cname in extra_names:
            pg_ty = draw(st.sampled_from(_PG_TYPES))
            nullable = draw(st.booleans())
            default_sql: str | None = None
            if pg_ty == "boolean" and draw(st.booleans()):
                default_sql = draw(st.sampled_from(("true", "false")))
            elif pg_ty == "integer" and draw(st.booleans()):
                default_sql = draw(st.sampled_from(("0", "1")))
            cols.append(
                pgm.ColumnSnapshot(
                    name=cname,
                    pg_type=pg_ty,
                    nullable=nullable,
                    not_null_constraint=None if nullable else f"{tname}_{cname}_not_null",
                    default_sql=default_sql,
                )
            )

        uqs: list[pgm.UniqueSnapshot] = []
        idxs: list[pgm.IndexSnapshot] = []
        chks: list[pgm.CheckSnapshot] = []
        if extra_names:
            first_c = extra_names[0]
            if draw(st.booleans()):
                uqs.append(pgm.UniqueSnapshot(name=f"{tname}_{first_c}_key", columns=(first_c,)))
            if draw(st.booleans()):
                idxs.append(pgm.IndexSnapshot(name=f"idx_{tname}_{first_c}", columns=(first_c,)))
            if cols[1].pg_type == "integer" and draw(st.booleans()):
                chks.append(
                    pgm.CheckSnapshot(name=f"chk_{tname}_{first_c}", expr_sql=f"{first_c} >= 0")
                )

        tables[tname] = pgm.TableSnapshot(
            name=tname,
            columns=tuple(cols),
            unique_constraints=tuple(sorted(uqs, key=lambda u: u.name)),
            checks=tuple(sorted(chks, key=lambda c: c.name)),
            indexes=tuple(sorted(idxs, key=lambda i: i.name)),
        )

    # Optionally wire same-schema FKs to earlier tables (valid target PKs).
    ordered_names = list(tables)
    for idx_t, tname in enumerate(ordered_names):
        if idx_t == 0 or not draw(st.booleans()):
            continue
        target = ordered_names[idx_t - 1]
        fk_col = f"{target}_id"
        tbl = tables[tname]
        if fk_col not in tbl.column_map():
            new_cols = (
                *tbl.columns,
                pgm.ColumnSnapshot(
                    name=fk_col,
                    pg_type="bigint",
                    nullable=False,
                    not_null_constraint=f"{tname}_{fk_col}_not_null",
                ),
            )
            fk = pgm.FkSnapshot(
                name=f"{tname}_{fk_col}_fkey",
                columns=(fk_col,),
                ref_schema="app",
                ref_table=target,
                ref_columns=(f"{target}_id",),
            )
            tables[tname] = pgm.TableSnapshot(
                name=tbl.name,
                columns=new_cols,
                foreign_keys=(fk,),
                unique_constraints=tbl.unique_constraints,
                checks=tbl.checks,
                indexes=tbl.indexes,
            )

    return pgm.SchemaSnapshot(schema="app", tables=tables)


@given(cur=_schema_snapshot_strategy(), des=_schema_snapshot_strategy())
@settings(max_examples=80, deadline=None)
def test_hypothesis_diff_and_replay_converge_to_zero_diff(
    cur: pgm.SchemaSnapshot, des: pgm.SchemaSnapshot
) -> None:
    ops = pgm.diff_snapshots(cur, des)
    replayed = pgm.apply_ops(cur, ops)
    assert pgm.diff_snapshots(replayed, des) == ()


def test_topological_order_generated_col_alter_type_and_incoming_fk_drop() -> None:
    # Altering `price` type requires dropping dependent generated `gross` first, then re-adding.
    cur_t = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="price", pg_type="integer"),
            pgm.ColumnSnapshot(name="gross", pg_type="integer", generated_expr="price * 2"),
        ),
    )
    des_t = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="price", pg_type="bigint"),
            pgm.ColumnSnapshot(name="gross", pg_type="bigint", generated_expr="price * 2"),
        ),
    )
    cur = pgm.SchemaSnapshot(schema="app", tables={"item": cur_t})
    des = pgm.SchemaSnapshot(schema="app", tables={"item": des_t})
    ops = pgm.diff_snapshots(cur, des)
    kinds = [op.op_kind for op in ops]
    assert kinds.index("drop_column") < kinds.index("alter_column_type") < kinds.index("add_column")
    assert pgm.diff_snapshots(pgm.apply_ops(cur, ops), des) == ()

    # Dropping a referenced parent table waits until child's incoming FK is dropped.
    parent = pgm.TableSnapshot(
        name="parent",
        columns=(pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", primary_key=True),),
    )
    child_cur = pgm.TableSnapshot(
        name="child",
        columns=(
            pgm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="parent_id", pg_type="bigint"),
            pgm.ColumnSnapshot(name="old_u", pg_type="text"),
            pgm.ColumnSnapshot(name="old_i", pg_type="text"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="child_parent_id_fkey",
                columns=("parent_id",),
                ref_schema="app",
                ref_table="parent",
                ref_columns=("parent_id",),
            ),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="child_old_u_key", columns=("old_u",)),),
        indexes=(pgm.IndexSnapshot(name="idx_child_old_i", columns=("old_i",)),),
    )
    child_des = pgm.TableSnapshot(
        name="child",
        columns=(pgm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),),
    )
    snap_cur = pgm.SchemaSnapshot(schema="app", tables={"parent": parent, "child": child_cur})
    snap_des = pgm.SchemaSnapshot(schema="app", tables={"child": child_des})
    drop_ops = pgm.diff_snapshots(snap_cur, snap_des)
    drop_fk_idx = next(
        i
        for i, op in enumerate(drop_ops)
        if isinstance(op, pgm.DropConstraint) and op.name == "child_parent_id_fkey"
    )
    drop_parent_idx = next(
        i for i, op in enumerate(drop_ops) if isinstance(op, pgm.DropTable) and op.table == "parent"
    )
    drop_parent_col_idx = next(
        i
        for i, op in enumerate(drop_ops)
        if isinstance(op, pgm.DropColumn) and op.column == "parent_id"
    )
    assert drop_fk_idx < drop_parent_idx
    assert drop_fk_idx < drop_parent_col_idx
    assert pgm.diff_snapshots(pgm.apply_ops(snap_cur, drop_ops), snap_des) == ()


def test_order_ops_pk_swap_rename_and_identity_dependencies() -> None:
    cur_tbl = pgm.TableSnapshot(
        name="link",
        columns=(
            pgm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="b_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="link_id", pg_type="bigint", default_sql="nextval('s')"),
            pgm.ColumnSnapshot(name="extra", pg_type="text", generated_expr="upper(label)"),
        ),
        indexes=(
            pgm.IndexSnapshot(name="idx_link_keep", columns=("b_id",)),
            pgm.IndexSnapshot(name="idx_link_a", columns=("a_id",)),
        ),
    )
    cur = pgm.SchemaSnapshot(schema="app", tables={"link": cur_tbl})
    ops: list[pgm.MigrationOp] = [
        pgm.RestartIdentity(table="link", column="link_id", start_with=10),
        pgm.AddColumnIdentity(table="link", column="link_id"),
        pgm.DropColumnDefault(table="link", column="link_id"),
        pgm.AddPrimaryKey(table="link", name="link_pkey", columns=("link_id",)),
        pgm.DropConstraint(table="link", name="link_pkey"),
        pgm.AddUnique(
            table="link",
            unique=pgm.UniqueSnapshot(name="link_a_b_key", columns=("a_id", "b_id")),
        ),
        pgm.AlterColumnExpression(
            table="link", column="extra", old_expr="upper(label)", new_expr="lower(label)"
        ),
        pgm.AddColumn(table="link", column=pgm.ColumnSnapshot(name="label", pg_type="text")),
        pgm.AddCheck(
            table="link", check=pgm.CheckSnapshot(name="chk_lbl", expr_sql="length(label) > 0")
        ),
        pgm.AddTemporalConstraint(
            table="link",
            temporal=pgm.TemporalSnapshot(
                name="uq_span", columns=("a_id",), range_column="span", is_primary_key=False
            ),
        ),
        pgm.AddColumn(table="link", column=pgm.ColumnSnapshot(name="span", pg_type="daterange")),
        pgm.SetNotNull(table="link", column="label"),
        pgm.RenameTable(old_name="old_t", new_name="new_t"),
        pgm.RenameColumn(table="new_t", old_name="old_c", new_name="new_c"),
        pgm.DropIndex(table="link", name="idx_link_a"),
        pgm.CreateIndex(
            table="link", index=pgm.IndexSnapshot(name="idx_link_a", columns=("a_id",))
        ),
    ]
    ordered = pgm.order_ops_by_dependencies(ops, schema="app", current=cur)
    pos = {op.op_kind: i for i, op in enumerate(ordered)}
    assert pos["drop_column_default"] < pos["add_column_identity"] < pos["restart_identity"]
    assert pos["drop_constraint"] < pos["add_primary_key"]
    assert pos["drop_index"] < pos["create_index"]

    # Also verify standalone ordering when `current=None` (e.g. ad-hoc Migration ops).
    adhoc = pgm.order_ops_by_dependencies(
        (
            pgm.DropColumn(table="t", column="c"),
            pgm.DropConstraint(table="t", name="con"),
            pgm.DropIndex(table="t", name="idx"),
        ),
        schema="app",
    )
    assert len(adhoc) == 3


async def _noop_py(_tx: pg.Transaction) -> None:
    return None


def test_apply_op_renames_validations_noops_and_precondition_errors() -> None:
    parent = pgm.TableSnapshot(
        name="users",
        columns=(
            pgm.ColumnSnapshot(
                name="id",
                pg_type="bigint",
                primary_key=True,
                nullable=False,
                not_null_constraint="users_id_nn",
                not_null_validated=False,
                default_sql="nextval('users_id_seq')",
            ),
            pgm.ColumnSnapshot(name="span", pg_type="daterange"),
            pgm.ColumnSnapshot(name="tag", pg_type="text", nullable=True),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_u_tag", columns=("tag",)),),
        checks=(pgm.CheckSnapshot(name="chk_u", expr_sql="id > 0", validated=False),),
        temporal_constraints=(
            pgm.TemporalSnapshot(
                name="tc_u", columns=("id",), range_column="span", is_primary_key=False
            ),
        ),
        indexes=(pgm.IndexSnapshot(name="idx_u_tag", columns=("tag",), valid=False),),
        partition_by=pgm.PartitionSnapshot(strategy="RANGE", columns=("id",)),
    )
    child = pgm.TableSnapshot(
        name="orders",
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="user_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="orders_user_fk",
                columns=("user_id",),
                ref_schema="app",
                ref_table="users",
                ref_columns=("id",),
                validated=False,
            ),
            pgm.FkSnapshot(
                name="orders_ext_fk",
                columns=("user_id",),
                ref_schema="other",
                ref_table="ext",
                ref_columns=("id",),
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="app", tables={"users": parent, "orders": child})

    # Rename table + column propagates across FKs, UNIQUEs, temporals, indexes, and partitions.
    s1 = pgm.apply_ops(
        snap,
        (
            pgm.RenameTable(old_name="users", new_name="app_user"),
            pgm.RenameColumn(table="app_user", old_name="id", new_name="app_user_id"),
            pgm.RenameColumn(table="app_user", old_name="span", new_name="active_span"),
            pgm.RenameColumn(table="orders", old_name="user_id", new_name="app_user_id"),
            pgm.ValidateConstraint(table="app_user", name="users_id_nn"),
            pgm.ValidateConstraint(table="app_user", name="chk_u"),
            pgm.ValidateConstraint(table="orders", name="orders_user_fk"),
            pgm.DropConstraint(table="app_user", name="app_user_pkey"),
            pgm.AddPrimaryKey(table="app_user", name="app_user_pkey", columns=("app_user_id",)),
            pgm.DropColumnDefault(table="app_user", column="app_user_id"),
            pgm.AddColumnIdentity(table="app_user", column="app_user_id"),
            pgm.DropColumnIdentity(table="app_user", column="app_user_id"),
            pgm.SetColumnDefault(table="app_user", column="tag", default_sql="'x'"),
            pgm.SetNotNull(table="app_user", column="tag"),
            pgm.DropNotNull(table="app_user", column="tag"),
            pgm.AlterColumnExpression(
                table="app_user", column="tag", new_expr="lower('x')", stored=False
            ),
            pgm.AddTemporalConstraint(
                table="orders",
                temporal=pgm.TemporalSnapshot(
                    name="tc_ord", columns=("id",), range_column="id", is_primary_key=False
                ),
            ),
            pgm.SyncTypeTable(
                table="orders", pk_column="id", pk_pg_type="bigint", seeds=(("1", "a"),)
            ),
            pgm.CreateIndex(
                table="orders",
                index=pgm.IndexSnapshot(name="idx_orders_user", columns=("app_user_id",)),
            ),
            pgm.DropIndex(table="orders", name="idx_orders_user"),
            pgm.AddCheck(
                table="orders",
                check=pgm.CheckSnapshot(name="chk_orders_pos", expr_sql="id > 0"),
            ),
            pgm.AddUnique(
                table="orders",
                unique=pgm.UniqueSnapshot(name="uq_orders_user", columns=("app_user_id",)),
            ),
            pgm.CreateSchema(schema="app"),
            pgm.DropSchema(schema="tmp"),
            pgm.RestartIdentity(table="app_user", column="app_user_id", start_with=5),
            pgm.AnalyzeTable(table="app_user"),
            pgm.EnableRls(table="app_user"),
            pgm.CreatePolicy(table="app_user", name="p", using_sql="true"),
            pgm.GrantSchema(schema="app", role="r"),
            pgm.RunPython(name="noop", fn=_noop_py),
        ),
    )
    assert "app_user" in s1.tables
    assert "users" not in s1.tables
    assert s1.tables["app_user"].partition_by is not None
    assert s1.tables["app_user"].partition_by.columns == ("app_user_id",)
    assert s1.tables["app_user"].temporal_constraints[0].range_column == "active_span"
    ord_fk = next(f for f in s1.tables["orders"].foreign_keys if f.name == "orders_user_fk")
    assert ord_fk.ref_table == "app_user"
    assert ord_fk.ref_columns == ("app_user_id",)
    assert ord_fk.columns == ("app_user_id",)
    assert ord_fk.validated is True

    # Strict precondition errors on invalid ops
    bad_ops: list[pgm.MigrationOp] = [
        pgm.CreateTable(table=s1.tables["orders"]),
        pgm.DropTable(table="missing"),
        pgm.RenameTable(old_name="app_user", new_name="orders"),
        pgm.AddColumn(table="orders", column=pgm.ColumnSnapshot(name="id", pg_type="bigint")),
        pgm.DropColumn(table="orders", column="missing"),
        pgm.RenameColumn(table="orders", old_name="missing", new_name="x"),
        pgm.RenameColumn(table="orders", old_name="id", new_name="app_user_id"),
        pgm.AlterColumnType(table="orders", column="missing", new_type="text"),
        pgm.AlterColumnExpression(table="orders", column="missing", new_expr="1"),
        pgm.AddColumnIdentity(table="orders", column="missing"),
        pgm.AddColumnIdentity(table="app_user", column="tag"),  # still has default_sql
        pgm.DropColumnIdentity(table="orders", column="missing"),
        pgm.SetColumnDefault(table="orders", column="missing", default_sql="1"),
        pgm.DropColumnDefault(table="orders", column="missing"),
        pgm.SetNotNull(table="orders", column="missing"),
        pgm.DropNotNull(table="orders", column="missing"),
        pgm.AddPrimaryKey(table="orders", name="pk", columns=("missing",)),
        pgm.DropConstraint(table="orders", name="no_such_con"),
        pgm.DropIndex(table="orders", name="no_such_idx"),
    ]
    for bad in bad_ops:
        with pytest.raises(pgm.MigrationError):
            pgm.apply_op(s1, bad)
