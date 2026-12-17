//! Column-alteration and constraint-addition DDL emitters.

use crate::ddl::{
    format_check_clause, format_exclude_clause, format_fk_clause, format_ident_list,
    format_temporal_clause, format_unique_clause, quote_ident, FkClauseSpec,
};

use super::{alter_col, alter_table, format_column_ddl, format_pg_type_sql, DdlStmt};

fn alter_col_sql(schema: &str, table: &str, col: &str, sql: &str) -> String {
    alter_col(schema, table, col, format_args!("{sql}"))
}

pub(super) fn compile_column_structure_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::AddColumn {
            schema,
            table,
            column,
        } => alter_table(
            schema,
            table,
            format_args!("ADD COLUMN {}", format_column_ddl(column)),
        ),
        DdlStmt::DropColumn {
            schema,
            table,
            column,
        } => alter_table(
            schema,
            table,
            format_args!("DROP COLUMN IF EXISTS {}", quote_ident(column)),
        ),
        DdlStmt::RenameColumn {
            schema,
            table,
            old_name,
            new_name,
        } => alter_table(
            schema,
            table,
            format_args!(
                "RENAME COLUMN {} TO {}",
                quote_ident(old_name),
                quote_ident(new_name)
            ),
        ),
        DdlStmt::AlterColumnType {
            schema,
            table,
            column,
            new_type,
            using_sql,
        } => {
            let using = using_sql
                .as_deref()
                .map_or_else(String::new, |u| format!(" USING {u}"));
            alter_col(
                schema,
                table,
                column,
                format_args!("TYPE {}{using}", format_pg_type_sql(new_type)),
            )
        }
        DdlStmt::AlterColumnExpression {
            schema,
            table,
            column,
            expr_sql,
        } => alter_col(
            schema,
            table,
            column,
            format_args!("SET EXPRESSION AS ({expr_sql})"),
        ),
        _ => unreachable!("non-column-structure variant"),
    }
}

pub(super) fn compile_column_attr_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::SetColumnDefault {
            schema,
            table,
            column,
            default_sql,
        } => alter_col(
            schema,
            table,
            column,
            format_args!("SET DEFAULT {default_sql}"),
        ),
        DdlStmt::DropColumnDefault {
            schema,
            table,
            column,
        } => alter_col_sql(schema, table, column, "DROP DEFAULT"),
        DdlStmt::AddNotNullNotValid {
            schema,
            table,
            column,
            constraint_name,
        } => alter_table(
            schema,
            table,
            format_args!(
                "ADD CONSTRAINT {} NOT NULL {} NOT VALID",
                quote_ident(constraint_name),
                quote_ident(column)
            ),
        ),
        DdlStmt::SetNotNull {
            schema,
            table,
            column,
        } => alter_col_sql(schema, table, column, "SET NOT NULL"),
        DdlStmt::DropNotNull {
            schema,
            table,
            column,
        } => alter_col_sql(schema, table, column, "DROP NOT NULL"),
        _ => unreachable!("non-column-attr variant"),
    }
}

fn compile_add_fk(
    schema: &str,
    table: &str,
    fk: &super::DdlFk,
    not_valid: bool,
    enforced: bool,
) -> String {
    let eff_enforced = fk.enforced && enforced;
    let clause = format_fk_clause(&FkClauseSpec {
        name: Some(&fk.name),
        cols: &fk.columns,
        ref_schema: Some(fk.ref_schema.as_deref().unwrap_or(schema)),
        ref_table: &fk.ref_table,
        ref_cols: &fk.ref_columns,
        on_delete: fk.on_delete.as_ref(),
        deferrable: fk.deferrable,
        initially_deferred: fk.initially_deferred,
        enforced: eff_enforced,
        period: fk.period,
    });
    let nv = if not_valid && eff_enforced {
        " NOT VALID"
    } else {
        ""
    };
    alter_table(schema, table, format_args!("ADD {clause}{nv}"))
}

fn compile_add_check(
    schema: &str,
    table: &str,
    name: &str,
    expr_sql: &str,
    not_valid: bool,
    enforced: bool,
) -> String {
    let nv = if not_valid && enforced {
        " NOT VALID"
    } else {
        ""
    };
    alter_table(
        schema,
        table,
        format_args!(
            "ADD {}{nv}",
            format_check_clause(Some(name), expr_sql, enforced)
        ),
    )
}

fn compile_add_exclude(
    schema: &str,
    table: &str,
    exclude: &pgdorm_ir::ExcludeConstraintDef,
) -> String {
    alter_table(
        schema,
        table,
        format_args!("ADD {}", format_exclude_clause(exclude)),
    )
}

pub(super) fn compile_constraint_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::AddTemporalConstraint {
            schema,
            table,
            name,
            columns,
            range_column,
            is_primary_key,
        } => alter_table(
            schema,
            table,
            format_args!(
                "ADD {}",
                format_temporal_clause(Some(name), columns, range_column, *is_primary_key)
            ),
        ),
        DdlStmt::AddExclude {
            schema,
            table,
            exclude,
        } => compile_add_exclude(schema, table, exclude),
        DdlStmt::AddForeignKey {
            schema,
            table,
            fk,
            not_valid,
            enforced,
        } => compile_add_fk(schema, table, fk, *not_valid, *enforced),
        DdlStmt::AddCheck {
            schema,
            table,
            name,
            expr_sql,
            not_valid,
            enforced,
        } => compile_add_check(schema, table, name, expr_sql, *not_valid, *enforced),
        DdlStmt::AddUnique {
            schema,
            table,
            name,
            columns,
            nulls_not_distinct,
        } => alter_table(
            schema,
            table,
            format_args!(
                "ADD {}",
                format_unique_clause(Some(name), columns, *nulls_not_distinct)
            ),
        ),
        DdlStmt::AddUniqueUsingIndex {
            schema,
            table,
            name,
            index_name,
        } => alter_table(
            schema,
            table,
            format_args!(
                "ADD CONSTRAINT {} UNIQUE USING INDEX {}",
                quote_ident(name),
                quote_ident(index_name)
            ),
        ),
        DdlStmt::AddPrimaryKey {
            schema,
            table,
            name,
            columns,
        } => alter_table(
            schema,
            table,
            format_args!(
                "ADD CONSTRAINT {} PRIMARY KEY ({})",
                quote_ident(name),
                format_ident_list(columns)
            ),
        ),
        DdlStmt::AlterConstraintEnforced {
            schema,
            table,
            name,
            enforced,
        } => {
            let mode = if *enforced {
                "ENFORCED"
            } else {
                "NOT ENFORCED"
            };
            alter_table(
                schema,
                table,
                format_args!("ALTER CONSTRAINT {} {mode}", quote_ident(name)),
            )
        }
        _ => unreachable!("non-constraint variant"),
    }
}
