import pgdorm.migrate as pgm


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


def test_order_ops_pk_swap_rename_and_dependencies() -> None:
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
