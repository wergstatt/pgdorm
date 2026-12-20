//! Schema, table, partition, and SQL `COMMENT ON` DDL emitters.

use crate::ddl::{
    format_check_clause, format_partition_clause, format_table_constraints, qualify_table,
    quote_ident, FkClauseSpec, TableConstraintsSpec,
};
use crate::layout::push_indented;

use super::{alter_table, drop_obj_sql, format_column_ddl, DdlStmt};

/// Format multi-line `CREATE TABLE` body with 2-space indent and a blank line separating
/// columns from constraints (ordered: PK -> UNIQUE -> TEMPORAL -> FK -> CHECK).
pub(crate) fn format_table_body(cols: &[String], constraints: &[String]) -> String {
    let total = cols.len() + constraints.len();
    if total == 0 {
        return String::new();
    }
    let mut out = String::new();
    let mut emitted = 0usize;
    for col in cols {
        emitted += 1;
        out.push_str("\n  ");
        out.push_str(col);
        if emitted < total {
            out.push(',');
        }
    }
    if !cols.is_empty() && !constraints.is_empty() {
        out.push('\n');
    }
    for con in constraints {
        emitted += 1;
        out.push_str("\n  ");
        push_indented(&mut out, con, "  ");
        if emitted < total {
            out.push(',');
        }
    }
    out.push('\n');
    out
}

fn compile_create_table_ddl(stmt: &DdlStmt) -> String {
    let DdlStmt::CreateTable {
        schema,
        name,
        columns,
        primary_key_name,
        pk_columns,
        uniques,
        temporals,
        excludes,
        fks,
        checks,
        partition_by,
        unlogged,
    } = stmt
    else {
        unreachable!("expected DdlStmt::CreateTable");
    };
    let col_defs: Vec<String> = columns.iter().map(format_column_ddl).collect();
    let pk_refs: Vec<&str> = pk_columns.iter().map(String::as_str).collect();
    let con_defs = format_table_constraints(&TableConstraintsSpec {
        table: name,
        default_schema: Some(schema),
        pk_name: primary_key_name.as_deref(),
        pk_columns: &pk_refs,
        uniques: uniques
            .iter()
            .map(|(n, c, nnd)| (n.clone(), c.as_slice(), *nnd))
            .collect(),
        temporals: temporals
            .iter()
            .map(|(n, c, r, pk)| (n.clone(), c.as_slice(), r.as_str(), *pk))
            .collect(),
        excludes,
        fks: fks
            .iter()
            .map(|fk| FkClauseSpec {
                name: Some(&fk.name),
                cols: &fk.columns,
                ref_schema: fk.ref_schema.as_deref(),
                ref_table: &fk.ref_table,
                ref_cols: &fk.ref_columns,
                on_delete: fk.on_delete.as_ref(),
                deferrable: fk.deferrable,
                initially_deferred: fk.initially_deferred,
                enforced: fk.enforced,
                period: fk.period,
            })
            .collect(),
        checks: checks
            .iter()
            .map(|(n, e, enf)| (n.clone(), e.as_str(), *enf))
            .collect(),
    });
    let part_sql = format_partition_clause(partition_by.as_ref());
    let unlogged_kw = if *unlogged { "UNLOGGED " } else { "" };
    format!(
        "CREATE {unlogged_kw}TABLE IF NOT EXISTS {} ({}){part_sql}",
        qualify_table(Some(schema), name),
        format_table_body(&col_defs, &con_defs)
    )
}

/// `CREATE EXTENSION` for an extension the schema needs. Extensions are database-wide, so the
/// schema is pinned: a later `DROP SCHEMA ... CASCADE` of an app schema must not take it away.
pub fn compile_create_extension(name: &str, schema: &str) -> String {
    format!(
        "CREATE EXTENSION IF NOT EXISTS {} WITH SCHEMA {}",
        quote_ident(name),
        quote_ident(schema)
    )
}

fn compile_partition_ddl(stmt: &DdlStmt) -> Option<String> {
    match stmt {
        DdlStmt::CreatePartition {
            schema,
            parent,
            name,
            for_values,
            is_default,
            if_not_exists,
        } => {
            let clause = if *is_default {
                "DEFAULT".to_string()
            } else {
                format!("FOR VALUES {}", for_values.as_deref().unwrap_or_default())
            };
            let ine = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            Some(format!(
                "CREATE TABLE {ine}{} PARTITION OF {} {clause}",
                qualify_table(schema.as_deref(), name),
                qualify_table(schema.as_deref(), parent)
            ))
        }
        DdlStmt::AttachPartition {
            schema,
            parent,
            partition_schema,
            partition,
            for_values,
            is_default,
        } => {
            let clause = if *is_default {
                "DEFAULT".to_string()
            } else {
                format!("FOR VALUES {}", for_values.as_deref().unwrap_or_default())
            };
            Some(format!(
                "ALTER TABLE {} ATTACH PARTITION {} {clause}",
                qualify_table(schema.as_deref(), parent),
                qualify_table(partition_schema.as_deref().or(schema.as_deref()), partition),
            ))
        }
        DdlStmt::DetachPartition {
            schema,
            parent,
            partition_schema,
            partition,
            concurrently,
            finalize,
        } => {
            let suffix = if *finalize {
                " FINALIZE"
            } else if *concurrently {
                " CONCURRENTLY"
            } else {
                ""
            };
            Some(format!(
                "ALTER TABLE {} DETACH PARTITION {}{suffix}",
                qualify_table(schema.as_deref(), parent),
                qualify_table(partition_schema.as_deref().or(schema.as_deref()), partition),
            ))
        }
        _ => None,
    }
}

pub(super) fn compile_schema_and_table_ddl(stmt: &DdlStmt) -> String {
    if let Some(sql) = compile_partition_ddl(stmt) {
        return sql;
    }
    match stmt {
        DdlStmt::CreateSchema {
            schema,
            if_not_exists,
        } => {
            let clause = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            format!("CREATE SCHEMA {clause}{}", quote_ident(schema))
        }
        DdlStmt::DropSchema {
            schema,
            if_exists,
            cascade,
        } => drop_obj_sql("SCHEMA", &quote_ident(schema), *if_exists, *cascade),
        DdlStmt::CreateTable { .. } => compile_create_table_ddl(stmt),
        DdlStmt::CreateTempScratch {
            name,
            columns,
            checks,
        } => {
            let col_defs: Vec<String> = columns.iter().map(format_column_ddl).collect();
            let con_defs: Vec<String> = checks
                .iter()
                .map(|(n, e)| format_check_clause(Some(n), e, true))
                .collect();
            format!(
                "CREATE TEMP TABLE {} ({}) ON COMMIT DROP",
                quote_ident(name),
                format_table_body(&col_defs, &con_defs)
            )
        }
        DdlStmt::DropTable {
            schema,
            table,
            cascade,
        } => drop_obj_sql(
            "TABLE",
            &qualify_table(schema.as_deref(), table),
            true,
            *cascade,
        ),
        DdlStmt::RenameTable {
            schema,
            old_name,
            new_name,
        } => alter_table(
            schema,
            old_name,
            format_args!("RENAME TO {}", quote_ident(new_name)),
        ),
        _ => unreachable!("non-table variant routed to compile_schema_and_table_ddl"),
    }
}

fn format_sql_comment_literal(comment: Option<&str>) -> String {
    match comment {
        Some(text) => format!("'{}'", text.replace('\'', "''")),
        None => "NULL".to_owned(),
    }
}

pub(crate) fn format_comment_on_table(
    schema: Option<&str>,
    table: &str,
    comment: Option<&str>,
) -> String {
    format!(
        "COMMENT ON TABLE {} IS {}",
        qualify_table(schema, table),
        format_sql_comment_literal(comment)
    )
}

pub(crate) fn format_comment_on_column(
    schema: Option<&str>,
    table: &str,
    column: &str,
    comment: Option<&str>,
) -> String {
    format!(
        "COMMENT ON COLUMN {}.{} IS {}",
        qualify_table(schema, table),
        quote_ident(column),
        format_sql_comment_literal(comment)
    )
}
