"""Per-table column, constraint, index, RLS, comment, and TypeTable diffing helpers."""

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    MigrationError,
    TableSnapshot,
    canonicalize_sql_expr_for_hash,
    canonicalize_type_for_compare,
    normalize_collation,
)
from pgdorm.migrate._plan._diff_constraints import (
    _diff_checks,
    _diff_fks,
    _diff_indexes,
    _diff_uniques_temporals_excludes,
)
from pgdorm.migrate._plan._diff_rls import _diff_pk_and_seeds, _diff_rls_and_policies
from pgdorm.migrate._plan._op_base import PlanOp
from pgdorm.migrate._plan._ops_col_alter import (
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropNotNull,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn
from pgdorm.migrate._plan._ops_constraints_misc import RenameConstraint, ValidateConstraint
from pgdorm.migrate._plan._ops_maint import SetComment


def _tbl_ref(tbl: TableSnapshot, default_schema: str, *, multi_schema: bool) -> str:
    sch = tbl.schema or default_schema
    return (
        f"{sch}.{tbl.name}"
        if (multi_schema or (tbl.schema and tbl.schema != default_schema))
        else tbl.name
    )


def _diff_generated_column(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    *,
    canon_c: ColumnSnapshot | None,
    type_changed: bool,
) -> tuple[list[PlanOp], bool]:
    if (
        (cur_c.generated_expr is None) != (des_c.generated_expr is None)
        or cur_c.generated_stored != des_c.generated_stored
        or type_changed
    ):
        ops: list[PlanOp] = [
            DropColumn(table=tref, column=cur_c.name),
            AddColumn(table=tref, column=des_c),
        ]
        if des_c.comment is not None:
            ops.append(SetComment(table=tref, column=cur_c.name, comment=des_c.comment))
        return ops, True
    cur_g = canonicalize_sql_expr_for_hash(cur_c.generated_expr)
    des_g = canonicalize_sql_expr_for_hash(des_c.generated_expr)
    can_g = canonicalize_sql_expr_for_hash(canon_c.generated_expr) if canon_c else None
    if cur_g != des_g and (can_g is None or cur_g != can_g):
        return [
            AlterColumnExpression(
                table=tref,
                column=cur_c.name,
                old_expr=cur_c.generated_expr,
                new_expr=des_c.generated_expr or "",
                stored=des_c.generated_stored,
            )
        ], False
    return [], False


def _diff_regular_column(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    *,
    canon_c: ColumnSnapshot | None,
    type_changed: bool,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    if type_changed:
        ops.append(
            AlterColumnType(
                table=tref, column=cur_c.name, old_type=cur_c.pg_type, new_type=des_c.pg_type
            )
        )
    if des_c.server_managed and des_c.default_sql is None:
        return ops
    cur_d = canonicalize_sql_expr_for_hash(cur_c.default_sql)
    des_d = canonicalize_sql_expr_for_hash(des_c.default_sql)
    can_d = canonicalize_sql_expr_for_hash(canon_c.default_sql) if canon_c else None
    if cur_d != des_d and (can_d is None or cur_d != can_d):
        if des_c.default_sql is None:
            ops.append(DropColumnDefault(table=tref, column=cur_c.name))
        else:
            ops.append(
                SetColumnDefault(table=tref, column=cur_c.name, default_sql=des_c.default_sql)
            )
    return ops


def _diff_column(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    *,
    canon_c: ColumnSnapshot | None,
    table_schema: str,
    extensions: tuple[str, ...],
) -> list[PlanOp]:
    if cur_c.identity != des_c.identity:
        raise MigrationError(
            f"Unsupported in-place change: changing identity on '{tref}.{cur_c.name}'"
        )
    if normalize_collation(cur_c.collation, table_schema=table_schema) != normalize_collation(
        des_c.collation, table_schema=table_schema
    ):
        raise MigrationError(
            f"Unsupported in-place change: changing collation on '{tref}.{cur_c.name}'"
        )
    cur_t = canonicalize_type_for_compare(
        cur_c.pg_type, table_schema=table_schema, extensions=extensions
    )
    des_t = canonicalize_type_for_compare(
        des_c.pg_type, table_schema=table_schema, extensions=extensions
    )
    type_changed = cur_t != des_t
    if cur_c.generated_expr is not None or des_c.generated_expr is not None:
        ops, replaced = _diff_generated_column(
            tref, cur_c, des_c, canon_c=canon_c, type_changed=type_changed
        )
        if replaced:
            return ops
    else:
        ops = _diff_regular_column(tref, cur_c, des_c, canon_c=canon_c, type_changed=type_changed)
    _diff_col_nullability_and_comment(tref, cur_c, des_c, ops)
    return ops


def _is_auto_nn_alias(tref: str, col_name: str, a: str, b: str) -> bool:
    auto_pg = f"{tref.rsplit('.', maxsplit=1)[-1]}_{col_name}_not_null"
    return (a == auto_pg and b.startswith("nn__")) or (b == auto_pg and a.startswith("nn__"))


def _diff_col_nullability_and_comment(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    ops: list[PlanOp],
) -> None:
    if cur_c.nullable and not des_c.nullable:
        ops.append(
            SetNotNull(table=tref, column=cur_c.name, constraint_name=des_c.not_null_constraint)
        )
    elif not cur_c.nullable and des_c.nullable:
        ops.append(DropNotNull(table=tref, column=cur_c.name))
    elif not cur_c.nullable and not des_c.nullable:
        if cur_c.not_null_constraint and not cur_c.not_null_validated and des_c.not_null_validated:
            ops.append(ValidateConstraint(table=tref, name=cur_c.not_null_constraint))
        if (
            cur_c.not_null_constraint
            and des_c.not_null_constraint
            and cur_c.not_null_constraint != des_c.not_null_constraint
            and not _is_auto_nn_alias(
                tref, cur_c.name, cur_c.not_null_constraint, des_c.not_null_constraint
            )
        ):
            ops.append(
                RenameConstraint(
                    table=tref,
                    old_name=cur_c.not_null_constraint,
                    new_name=des_c.not_null_constraint,
                )
            )
    if cur_c.comment != des_c.comment:
        ops.append(SetComment(table=tref, column=cur_c.name, comment=des_c.comment))


def diff_existing_table(
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    canon_des: TableSnapshot | None,
    default_schema: str,
    multi_schema: bool,
    extensions: tuple[str, ...],
) -> list[PlanOp]:
    """Diff two snapshots of the same existing table into typed `MigrationOp`s."""
    tref = _tbl_ref(des, default_schema, multi_schema=multi_schema)
    if cur.unlogged != des.unlogged:
        raise MigrationError(f"Unsupported in-place change: changing unlogged on '{tref}'")
    table_schema = des.schema or default_schema
    ops: list[PlanOp] = []

    cur_cols = cur.column_map()
    des_cols = des.column_map()
    can_cols = canon_des.column_map() if canon_des else {}
    for cname, d_col in des_cols.items():
        if cname not in cur_cols:
            ops.append(AddColumn(table=tref, column=d_col))
            if d_col.comment is not None:
                ops.append(SetComment(table=tref, column=cname, comment=d_col.comment))
        else:
            ops.extend(
                _diff_column(
                    tref,
                    cur_cols[cname],
                    d_col,
                    canon_c=can_cols.get(cname),
                    table_schema=table_schema,
                    extensions=extensions,
                )
            )
    for cname in cur_cols:
        if cname not in des_cols:
            ops.append(DropColumn(table=tref, column=cname))

    ops.extend(_diff_pk_and_seeds(tref, cur, des))
    ops.extend(_diff_fks(tref, cur, des, default_schema))
    ops.extend(_diff_uniques_temporals_excludes(tref, cur, des))
    ops.extend(_diff_checks(tref, cur, des, canon_des))
    ops.extend(_diff_indexes(tref, cur, des, canon_des, table_schema))
    ops.extend(_diff_rls_and_policies(tref, cur, des, canon_des))
    if cur.comment != des.comment:
        ops.append(SetComment(table=tref, comment=des.comment))
    return ops
