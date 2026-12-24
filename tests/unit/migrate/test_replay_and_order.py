import pgdorm.migrate as pgdm


def test_topological_order_generated_col_alter_type_and_incoming_fk_drop() -> None:
    # Altering `price` type requires dropping dependent generated `gross` first, then re-adding.
    cur_t = pgdm.TableSnapshot(
        name="item",
        columns=(
            pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="price", pg_type="integer"),
            pgdm.ColumnSnapshot(name="gross", pg_type="integer", generated_expr="price * 2"),
        ),
    )
    des_t = pgdm.TableSnapshot(
        name="item",
        columns=(
            pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="price", pg_type="bigint"),
            pgdm.ColumnSnapshot(name="gross", pg_type="bigint", generated_expr="price * 2"),
        ),
    )
    cur = pgdm.SchemaSnapshot(schema="app", tables={"item": cur_t})
    des = pgdm.SchemaSnapshot(schema="app", tables={"item": des_t})
    ops = pgdm.diff_snapshots(cur, des)
    kinds = [op.op_kind for op in ops]
    assert kinds.index("drop_column") < kinds.index("alter_column_type") < kinds.index("add_column")

    # Dropping a referenced parent table waits until child's incoming FK is dropped.
    parent = pgdm.TableSnapshot(
        name="parent",
        columns=(pgdm.ColumnSnapshot(name="parent_id", pg_type="bigint", primary_key=True),),
    )
    child_cur = pgdm.TableSnapshot(
        name="child",
        columns=(
            pgdm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="parent_id", pg_type="bigint"),
            pgdm.ColumnSnapshot(name="old_u", pg_type="text"),
            pgdm.ColumnSnapshot(name="old_i", pg_type="text"),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="child_parent_id_fkey",
                columns=("parent_id",),
                ref_schema="app",
                ref_table="parent",
                ref_columns=("parent_id",),
            ),
        ),
        unique_constraints=(pgdm.UniqueSnapshot(name="child_old_u_key", columns=("old_u",)),),
        indexes=(pgdm.IndexSnapshot(name="idx_child_old_i", columns=("old_i",)),),
    )
    child_des = pgdm.TableSnapshot(
        name="child",
        columns=(pgdm.ColumnSnapshot(name="child_id", pg_type="bigint", primary_key=True),),
    )
    snap_cur = pgdm.SchemaSnapshot(schema="app", tables={"parent": parent, "child": child_cur})
    snap_des = pgdm.SchemaSnapshot(schema="app", tables={"child": child_des})
    drop_ops = pgdm.diff_snapshots(snap_cur, snap_des)
    drop_fk_idx = next(
        i
        for i, op in enumerate(drop_ops)
        if isinstance(op, pgdm.DropConstraint) and op.name == "child_parent_id_fkey"
    )
    drop_parent_idx = next(
        i
        for i, op in enumerate(drop_ops)
        if isinstance(op, pgdm.DropTable) and op.table == "parent"
    )
    drop_parent_col_idx = next(
        i
        for i, op in enumerate(drop_ops)
        if isinstance(op, pgdm.DropColumn) and op.column == "parent_id"
    )
    assert drop_fk_idx < drop_parent_idx
    assert drop_fk_idx < drop_parent_col_idx


def test_order_ops_pk_swap_rename_and_dependencies() -> None:
    cur_tbl = pgdm.TableSnapshot(
        name="link",
        columns=(
            pgdm.ColumnSnapshot(name="a_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="b_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="link_id", pg_type="bigint", default_sql="nextval('s')"),
            pgdm.ColumnSnapshot(name="extra", pg_type="text", generated_expr="upper(label)"),
        ),
        indexes=(
            pgdm.IndexSnapshot(name="idx_link_keep", columns=("b_id",)),
            pgdm.IndexSnapshot(name="idx_link_a", columns=("a_id",)),
        ),
    )
    cur = pgdm.SchemaSnapshot(schema="app", tables={"link": cur_tbl})
    ops: list[pgdm.MigrationOp] = [
        pgdm.DropColumnDefault(table="link", column="link_id"),
        pgdm.AddPrimaryKey(table="link", name="link_pkey", columns=("link_id",)),
        pgdm.DropConstraint(table="link", name="link_pkey"),
        pgdm.AddUnique(
            table="link",
            unique=pgdm.UniqueSnapshot(name="link_a_b_key", columns=("a_id", "b_id")),
        ),
        pgdm.AlterColumnExpression(
            table="link", column="extra", old_expr="upper(label)", new_expr="lower(label)"
        ),
        pgdm.AddColumn(table="link", column=pgdm.ColumnSnapshot(name="label", pg_type="text")),
        pgdm.AddCheck(
            table="link", check=pgdm.CheckSnapshot(name="chk_lbl", expr_sql="length(label) > 0")
        ),
        pgdm.AddTemporalConstraint(
            table="link",
            temporal=pgdm.TemporalSnapshot(
                name="uq_span", columns=("a_id",), range_column="span", is_primary_key=False
            ),
        ),
        pgdm.AddColumn(table="link", column=pgdm.ColumnSnapshot(name="span", pg_type="daterange")),
        pgdm.SetNotNull(table="link", column="label"),
        pgdm.RenameTable(old_name="old_t", new_name="new_t"),
        pgdm.RenameColumn(table="new_t", old_name="old_c", new_name="new_c"),
        pgdm.DropIndex(table="link", name="idx_link_a"),
        pgdm.CreateIndex(
            table="link", index=pgdm.IndexSnapshot(name="idx_link_a", columns=("a_id",))
        ),
    ]
    ordered = pgdm.order_ops_by_dependencies(ops, schema="app", current=cur)
    pos = {op.op_kind: i for i, op in enumerate(ordered)}
    assert pos["drop_constraint"] < pos["add_primary_key"]
    assert pos["drop_index"] < pos["create_index"]

    # Also verify standalone ordering when `current=None` (e.g. ad-hoc Migration ops).
    adhoc = pgdm.order_ops_by_dependencies(
        (
            pgdm.DropColumn(table="t", column="c"),
            pgdm.DropConstraint(table="t", name="con"),
            pgdm.DropIndex(table="t", name="idx"),
        ),
        schema="app",
    )
    assert len(adhoc) == 3


def test_order_ops_breaks_mutual_create_table_fk_cycles() -> None:
    alpha = pgdm.TableSnapshot(
        name="alpha",
        columns=(
            pgdm.ColumnSnapshot(name="alpha_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="beta_id", pg_type="bigint", nullable=True),
        ),
        primary_key_name="pk_alpha_custom",
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_alpha_beta",
                columns=("beta_id",),
                ref_table="beta",
                ref_columns=("beta_id",),
            ),
            pgdm.FkSnapshot(
                name="fk_alpha_self",
                columns=("alpha_id",),
                ref_table="alpha",
                ref_columns=("alpha_id",),
            ),
        ),
    )
    beta = pgdm.TableSnapshot(
        name="beta",
        columns=(
            pgdm.ColumnSnapshot(name="beta_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="alpha_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_beta_alpha",
                columns=("alpha_id",),
                ref_table="alpha",
                ref_columns=("alpha_id",),
            ),
        ),
    )
    gamma = pgdm.TableSnapshot(
        name="gamma",
        columns=(pgdm.ColumnSnapshot(name="gamma_id", pg_type="bigint", primary_key=True),),
    )
    ordered = pgdm.order_ops_by_dependencies(
        (
            pgdm.CreateTable(table=alpha, defer_fks=("fk_alpha_self",)),
            pgdm.CreateTable(table=beta),
            pgdm.CreateTable(table=gamma),
        ),
        schema="app",
    )
    assert [op.op_kind for op in ordered] == [
        "create_table",
        "create_table",
        "create_table",
        "add_foreign_key",
    ]
    alpha_op = next(
        op for op in ordered if isinstance(op, pgdm.CreateTable) and op.table.name == "alpha"
    )
    assert alpha_op.defer_fks == ("fk_alpha_beta", "fk_alpha_self")
    trailing_fk = ordered[-1]
    assert isinstance(trailing_fk, pgdm.AddForeignKey)
    assert trailing_fk.fk.name == "fk_alpha_beta"

    plan = pgdm.compile_plan(ordered, schema="app")
    alpha_sql = next(
        s.sql for s in plan.steps if s.sql and "CREATE TABLE IF NOT EXISTS app.alpha" in s.sql
    )
    assert "CONSTRAINT pk_alpha_custom PRIMARY KEY (alpha_id)" in alpha_sql
    assert "fk_alpha_beta" not in alpha_sql
    assert any(s.sql and "fk_alpha_beta" in s.sql for s in plan.steps)


def test_index_order_asc_normalization_and_drop_constraint_contracts() -> None:
    idx_asc = pgdm.IndexSnapshot.from_dict(
        {
            "name": "ix_item_label",
            "columns": ["label", "created_at"],
            "column_orders": ["ASC", "desc"],
        }
    )
    idx_default = pgdm.IndexSnapshot.from_dict(
        {
            "name": "ix_item_label",
            "columns": ["label", "created_at"],
            "column_orders": ["", "DESC"],
        }
    )
    assert idx_asc.column_orders == (pgdm.enums.IndexOrder.ASC, pgdm.enums.IndexOrder.DESC)
    assert idx_default.column_orders == (pgdm.enums.IndexOrder.ASC, pgdm.enums.IndexOrder.DESC)
    plan = pgdm.compile_plan((pgdm.CreateIndex(table="item", index=idx_asc),), schema="app")
    assert plan.steps[0].sql == (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_item_label\n"
        "  ON app.item (label, created_at DESC)"
    )
    cur = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                columns=(
                    pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True),
                    pgdm.ColumnSnapshot(name="label", pg_type="text"),
                    pgdm.ColumnSnapshot(name="created_at", pg_type="timestamp with time zone"),
                ),
                indexes=(idx_default,),
            )
        },
    )
    des = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "item": pgdm.TableSnapshot(
                name="item",
                columns=cur.tables["item"].columns,
                indexes=(idx_asc,),
            )
        },
    )
    assert pgdm.diff_snapshots(cur, des) == ()

    drop_check_named_pkey = pgdm.DropConstraint(
        table="item", name="item_weird_pkey", constraint_kind=pgdm.enums.ConstraintKind.CHECK
    )
    assert drop_check_named_pkey.requires("app", known_cols_by_table={}) == frozenset()
    drop_plan = pgdm.compile_plan((drop_check_named_pkey,), schema="app")
    assert drop_plan.hazards[0].level is pgdm.HazardLevel.BREAKING
    assert drop_plan.steps[0].hazard_level is pgdm.HazardLevel.BREAKING
