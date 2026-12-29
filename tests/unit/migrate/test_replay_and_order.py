import pgdorm.migrate as pgdm
from tests.test_support.plan_builders import col


def _tbl(
    name: str,
    *cols: pgdm.ColumnSnapshot,
    primary_key_name: str | None = None,
    foreign_keys: tuple[pgdm.FkSnapshot, ...] = (),
    unique_constraints: tuple[pgdm.UniqueSnapshot, ...] = (),
    indexes: tuple[pgdm.IndexSnapshot, ...] = (),
) -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        name=name,
        columns=cols,
        primary_key_name=primary_key_name,
        foreign_keys=foreign_keys,
        unique_constraints=unique_constraints,
        indexes=indexes,
    )


def _fk(
    name: str,
    cols: tuple[str, ...],
    ref_table: str,
    ref_cols: tuple[str, ...],
    ref_schema: str | None = None,
) -> pgdm.FkSnapshot:
    return pgdm.FkSnapshot(
        name=name, columns=cols, ref_schema=ref_schema, ref_table=ref_table, ref_columns=ref_cols
    )


def test_topological_order_generated_col_alter_type_and_incoming_fk_drop() -> None:
    cur_t = _tbl(
        "item",
        col("item_id", primary_key=True),
        col("price", "integer"),
        col("gross", "integer", generated_expr="price * 2"),
    )
    des_t = _tbl(
        "item",
        col("item_id", primary_key=True),
        col("price", "bigint"),
        col("gross", "bigint", generated_expr="price * 2"),
    )
    ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="app", tables={"item": cur_t}),
        pgdm.SchemaSnapshot(schema="app", tables={"item": des_t}),
    )
    kinds = [op.op_kind for op in ops]
    assert kinds.index("drop_column") < kinds.index("alter_column_type") < kinds.index("add_column")

    parent = _tbl("parent", col("parent_id", primary_key=True))
    child_cur = _tbl(
        "child",
        col("child_id", primary_key=True),
        col("parent_id"),
        col("old_u", "text"),
        col("old_i", "text"),
        foreign_keys=(
            _fk("child_parent_id_fkey", ("parent_id",), "parent", ("parent_id",), "app"),
        ),
        unique_constraints=(pgdm.UniqueSnapshot(name="child_old_u_key", columns=("old_u",)),),
        indexes=(pgdm.IndexSnapshot(name="idx_child_old_i", columns=("old_i",)),),
    )
    child_des = _tbl("child", col("child_id", primary_key=True))
    drop_ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="app", tables={"parent": parent, "child": child_cur}),
        pgdm.SchemaSnapshot(schema="app", tables={"child": child_des}),
    )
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
    cur_tbl = _tbl(
        "link",
        col("a_id", primary_key=True),
        col("b_id", primary_key=True),
        col("link_id", default_sql="nextval('s')"),
        col("extra", "text", generated_expr="upper(label)"),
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
            table="link", unique=pgdm.UniqueSnapshot(name="link_a_b_key", columns=("a_id", "b_id"))
        ),
        pgdm.AlterColumnExpression(
            table="link", column="extra", old_expr="upper(label)", new_expr="lower(label)"
        ),
        pgdm.AddColumn(table="link", column=col("label", "text")),
        pgdm.AddCheck(
            table="link", check=pgdm.CheckSnapshot(name="chk_lbl", expr_sql="length(label) > 0")
        ),
        pgdm.AddTemporalConstraint(
            table="link",
            temporal=pgdm.TemporalSnapshot(
                name="uq_span", columns=("a_id",), range_column="span", is_primary_key=False
            ),
        ),
        pgdm.AddColumn(table="link", column=col("span", "daterange")),
        pgdm.SetNotNull(table="link", column="label"),
        pgdm.RenameTable(old_name="old_t", new_name="new_t"),
        pgdm.RenameColumn(table="new_t", old_name="old_c", new_name="new_c"),
        pgdm.DropIndex(table="link", name="idx_link_a"),
        pgdm.CreateIndex(
            table="link", index=pgdm.IndexSnapshot(name="idx_link_a", columns=("a_id",))
        ),
    ]
    pos = {
        op.op_kind: i
        for i, op in enumerate(pgdm.order_ops_by_dependencies(ops, schema="app", current=cur))
    }
    assert pos["drop_constraint"] < pos["add_primary_key"]
    assert pos["drop_index"] < pos["create_index"]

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
    alpha = _tbl(
        "alpha",
        col("alpha_id", primary_key=True),
        col("beta_id", nullable=True),
        primary_key_name="pk_alpha_custom",
        foreign_keys=(
            _fk("fk_alpha_beta", ("beta_id",), "beta", ("beta_id",)),
            _fk("fk_alpha_self", ("alpha_id",), "alpha", ("alpha_id",)),
        ),
    )
    beta = _tbl(
        "beta",
        col("beta_id", primary_key=True),
        col("alpha_id", nullable=True),
        foreign_keys=(_fk("fk_beta_alpha", ("alpha_id",), "alpha", ("alpha_id",)),),
    )
    gamma = _tbl("gamma", col("gamma_id", primary_key=True))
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
        {"name": "ix_item_label", "columns": ["label", "created_at"], "column_orders": ["", "DESC"]}
    )
    assert idx_asc.column_orders == (pgdm.enums.IndexOrder.ASC, pgdm.enums.IndexOrder.DESC)
    assert idx_default.column_orders == (pgdm.enums.IndexOrder.ASC, pgdm.enums.IndexOrder.DESC)
    plan = pgdm.compile_plan((pgdm.CreateIndex(table="item", index=idx_asc),), schema="app")
    assert plan.steps[0].sql == (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_item_label\n"
        "  ON app.item (label, created_at DESC)"
    )
    base_item = _tbl(
        "item",
        col("item_id", primary_key=True),
        col("label", "text"),
        col("created_at", "timestamp with time zone"),
        indexes=(idx_default,),
    )
    cur = pgdm.SchemaSnapshot(schema="app", tables={"item": base_item})
    des = pgdm.SchemaSnapshot(
        schema="app", tables={"item": _tbl("item", *base_item.columns, indexes=(idx_asc,))}
    )
    assert pgdm.diff_snapshots(cur, des) == ()

    drop_check_named_pkey = pgdm.DropConstraint(
        table="item", name="item_weird_pkey", constraint_kind=pgdm.enums.ConstraintKind.CHECK
    )
    assert drop_check_named_pkey.requires("app", known_cols_by_table={}) == frozenset()
    drop_plan = pgdm.compile_plan((drop_check_named_pkey,), schema="app")
    assert drop_plan.hazards[0].level is pgdm.HazardLevel.BREAKING
    assert drop_plan.steps[0].hazard_level is pgdm.HazardLevel.BREAKING


def test_column_type_change_orders_dependents_generated_cols_policies_and_warns() -> None:
    cur_tbl = pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(
            col("item_id", primary_key=True),
            col("qty", "integer", default_sql="1"),
            pgdm.ColumnSnapshot(
                name="qty_label",
                pg_type="text",
                generated_expr="qty::text",
                generated_stored=True,
                comment="computed label",
            ),
            pgdm.ColumnSnapshot(
                name="unrelated_copy",
                pg_type="text",
                generated_expr="unrelated",
                generated_stored=True,
            ),
            col("unrelated", "text"),
        ),
        primary_key_columns=("item_id",),
        unique_constraints=(pgdm.UniqueSnapshot(name="uq_item_qty", columns=("qty",)),),
        checks=(pgdm.CheckSnapshot(name="ck_item_qty", expr_sql="qty > 0"),),
        indexes=(pgdm.IndexSnapshot(name="ix_item_qty", columns=("qty",), where_sql="qty > 0"),),
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(
                name="pol_qty",
                cmd=pgdm.enums.PolicyCmd.SELECT,
                using_sql="qty > 0",
            ),
        ),
    )
    des_tbl = pgdm.TableSnapshot(
        name="item",
        schema="app",
        columns=(
            col("item_id", primary_key=True),
            col("qty", "bigint", default_sql="2"),
            pgdm.ColumnSnapshot(
                name="qty_label",
                pg_type="text",
                generated_expr="qty::text || 'x'",
                generated_stored=True,
                comment="computed label",
            ),
            pgdm.ColumnSnapshot(
                name="unrelated_copy",
                pg_type="text",
                generated_expr="unrelated",
                generated_stored=True,
            ),
            col("unrelated", "text"),
        ),
        primary_key_columns=("item_id",),
        unique_constraints=(
            pgdm.UniqueSnapshot(name="uq_item_qty_big", columns=("qty", "unrelated")),
        ),
        checks=(pgdm.CheckSnapshot(name="ck_item_qty_big", expr_sql="qty >= 0"),),
        indexes=(
            pgdm.IndexSnapshot(
                name="ix_item_qty_big", columns=("qty",), unique=True, where_sql="qty >= 0"
            ),
        ),
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(
                name="pol_qty",
                cmd=pgdm.enums.PolicyCmd.SELECT,
                using_sql="qty >= 0",
            ),
        ),
    )
    cur = pgdm.SchemaSnapshot(schema="app", tables={"item": cur_tbl})
    des = pgdm.SchemaSnapshot(schema="app", tables={"item": des_tbl})
    ops = pgdm.diff_snapshots(cur, des)
    kinds = [op.op_kind for op in ops]
    alter_i = kinds.index("alter_column_type")

    # Every dependent drop (default, generated col, check, unique, index, policy) precedes alter
    for before_kind in (
        "drop_column_default",
        "drop_column",
        "drop_constraint",
        "drop_index",
        "drop_policy",
    ):
        assert kinds.index(before_kind) < alter_i, (before_kind, kinds)

    # Every dependent add/set runs strictly after alter
    for after_kind in (
        "set_column_default",
        "add_column",
        "add_check",
        "add_unique",
        "create_index",
        "create_policy",
    ):
        assert kinds.index(after_kind) > alter_i, (after_kind, kinds)

    online_plan = pgdm.compile_plan(
        ops, schema="app", online=True, current_snapshot=cur, target_snapshot=des
    )
    win_hazards = [h for h in online_plan.hazards if h.code == "unindexed_type_change_window"]
    assert len(win_hazards) == 2
    assert any("uniqueness protection" in h.message for h in win_hazards)

    offline_plan = pgdm.compile_plan(
        ops, schema="app", online=False, current_snapshot=cur, target_snapshot=des
    )
    assert not any(h.code == "unindexed_type_change_window" for h in offline_plan.hazards)

    # Diamond DAG in _can_reach: DropIndex(a, b) -> Alter(a) & Alter(b) -> CreateIndex(a, b)
    dia_cur = pgdm.TableSnapshot(
        name="pair",
        schema="app",
        columns=(
            col("pair_id", primary_key=True),
            col("a", "integer"),
            col("b", "integer"),
        ),
        primary_key_columns=("pair_id",),
        indexes=(pgdm.IndexSnapshot(name="ix_pair_ab_old", columns=("a", "b"), where_sql="a > 0"),),
    )
    dia_des = pgdm.TableSnapshot(
        name="pair",
        schema="app",
        columns=(
            col("pair_id", primary_key=True),
            col("a", "bigint"),
            col("b", "bigint"),
        ),
        primary_key_columns=("pair_id",),
        indexes=(
            pgdm.IndexSnapshot(name="ix_pair_ab_new", columns=("a", "b"), where_sql="a >= 0"),
        ),
    )
    dia_ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="app", tables={"pair": dia_cur}),
        pgdm.SchemaSnapshot(schema="app", tables={"pair": dia_des}),
    )
    dia_kinds = [op.op_kind for op in dia_ops]
    assert dia_kinds[0] == "drop_index"
    assert dia_kinds[-1] == "create_index"

    # Explicit diamond reachability check where DFS visits a shared node via two paths
    import importlib

    order_mod = importlib.import_module("pgdorm.migrate._plan._order")
    assert order_mod._can_reach([[1, 2], [3], [3], []], 0, 99) is False
