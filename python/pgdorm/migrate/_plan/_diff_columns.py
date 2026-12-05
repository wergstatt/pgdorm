from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_sql_expr,
)
from pgdorm.migrate._plan._ops import (
    AddColumn,
    AddColumnIdentity,
    AlterColumnExpression,
    AlterColumnType,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropNotNull,
    MigrationOp,
    RenameConstraint,
    SetColumnDefault,
    SetNotNull,
    ValidateConstraint,
)
from pgdorm.migrate._plan._order import expr_referenced_columns


def _diff_column_identity_and_default(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot, cmp_col: ColumnSnapshot
) -> list[MigrationOp]:
    if col.server_managed and not col.identity and col.default_sql is None:
        return []
    ops: list[MigrationOp] = []
    if not old.identity and col.identity:
        if old.default_sql is not None:
            ops.append(DropColumnDefault(table=tname, column=col.name))
        ops.append(AddColumnIdentity(table=tname, column=col.name))
    elif old.identity and not col.identity:
        ops.append(DropColumnIdentity(table=tname, column=col.name))
    if old.default_sql != cmp_col.default_sql and not col.identity and col.generated_expr is None:
        ops.append(
            DropColumnDefault(table=tname, column=col.name)
            if col.default_sql is None
            else SetColumnDefault(table=tname, column=col.name, default_sql=col.default_sql)
        )
    return ops


def _diff_generated_column(
    tname: str,
    old: ColumnSnapshot,
    col: ColumnSnapshot,
    cmp_col: ColumnSnapshot,
    *,
    cur_col_names: set[str],
    altered_type_cols: set[str],
) -> tuple[list[MigrationOp], bool]:
    """Diff generated column expression/storage; returns `(ops, replaced_by_drop_add)`."""
    old_gen_norm = (normalize_sql_expr(old.generated_expr) or "").lower() or None
    des_gen_norm = (normalize_sql_expr(cmp_col.generated_expr) or "").lower() or None
    gen_depends_on_altered = old.generated_expr is not None and bool(
        expr_referenced_columns(old.generated_expr, cur_col_names) & altered_type_cols
    )
    if (
        old_gen_norm == des_gen_norm
        and old.generated_stored == col.generated_stored
        and not gen_depends_on_altered
    ):
        return [], False
    if (
        old.generated_expr is not None
        and col.generated_expr is not None
        and old.generated_stored == col.generated_stored
        and not gen_depends_on_altered
    ):
        return [
            AlterColumnExpression(
                table=tname,
                column=col.name,
                old_expr=old.generated_expr,
                new_expr=col.generated_expr,
                stored=col.generated_stored,
            )
        ], False
    return [DropColumn(table=tname, column=col.name), AddColumn(table=tname, column=col)], True


def _diff_column_nullability(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot
) -> list[MigrationOp]:
    if old.nullable and not col.nullable:
        return [SetNotNull(table=tname, column=col.name, constraint_name=col.not_null_constraint)]
    if not old.nullable and col.nullable:
        return [DropNotNull(table=tname, column=col.name)]
    ops: list[MigrationOp] = []
    if not old.nullable and not col.nullable and old.not_null_constraint is not None:
        bare_tname = tname.rsplit(".", 1)[-1]
        raw_nn = f"{bare_tname}_{col.name}_not_null"
        pg_default_nn = clamp_pg_ident(raw_nn)
        des_nn = col.not_null_constraint or pg_default_nn
        eff_name = old.not_null_constraint
        is_pg_default = eff_name == pg_default_nn or (
            len(raw_nn) > 63 and eff_name.endswith("_not_null")
        )
        if eff_name != des_nn and not is_pg_default:
            ops.append(
                RenameConstraint(table=tname, old_name=old.not_null_constraint, new_name=des_nn)
            )
            eff_name = des_nn
        if not old.not_null_validated:
            ops.append(ValidateConstraint(table=tname, name=eff_name))
    return ops


def _pg_types_equal(old_ty: str, new_ty: str, *, schema: str) -> bool:
    if old_ty == new_ty:
        return True
    old_arr, new_arr = old_ty.endswith("[]"), new_ty.endswith("[]")
    if old_arr != new_arr:
        return False
    old_base = old_ty.removesuffix("[]")
    new_base = new_ty.removesuffix("[]")
    old_q = old_base if "." in old_base else f"{schema}.{old_base}"
    new_q = new_base if "." in new_base else f"{schema}.{new_base}"
    return old_q == new_q


def _diff_existing_column(
    tname: str,
    old: ColumnSnapshot,
    col: ColumnSnapshot,
    cmp_col: ColumnSnapshot,
    *,
    schema: str,
    cur_col_names: set[str],
    altered_type_cols: set[str],
) -> list[MigrationOp]:
    gen_ops, replaced = _diff_generated_column(
        tname,
        old,
        col,
        cmp_col,
        cur_col_names=cur_col_names,
        altered_type_cols=altered_type_cols,
    )
    if replaced:
        return gen_ops
    ops: list[MigrationOp] = list(gen_ops)
    if not _pg_types_equal(old.pg_type, col.pg_type, schema=schema):
        ops.append(
            AlterColumnType(
                table=tname, column=col.name, old_type=old.pg_type, new_type=col.pg_type
            )
        )
    ops.extend(_diff_column_identity_and_default(tname, old, col, cmp_col))
    ops.extend(_diff_column_nullability(tname, old, col))
    return ops


def diff_table_columns(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str = "public",
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_cols = cur.column_map()
    canon_cols = canon_des.column_map() if canon_des is not None else None
    deferred_generated_cols: list[ColumnSnapshot] = []
    for col in des.columns:
        if col.name not in cur_cols:
            if col.generated_expr is not None:
                deferred_generated_cols.append(col)
            else:
                ops.append(AddColumn(table=tname, column=col))

    altered_type_cols = {
        col.name
        for col in des.columns
        if (old := cur_cols.get(col.name)) is not None
        and old.generated_expr is None
        and col.generated_expr is None
        and not _pg_types_equal(old.pg_type, col.pg_type, schema=schema)
    }
    cur_col_names = set(cur_cols)
    for col in des.columns:
        old = cur_cols.get(col.name)
        if old is None:
            continue
        cmp_col = canon_cols[col.name] if canon_cols is not None else col
        ops.extend(
            _diff_existing_column(
                tname,
                old,
                col,
                cmp_col,
                schema=schema,
                cur_col_names=cur_col_names,
                altered_type_cols=altered_type_cols,
            )
        )

    ops.extend(AddColumn(table=tname, column=col) for col in deferred_generated_cols)
    return ops
