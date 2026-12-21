//! Schema, table, partition, and SQL `COMMENT ON` DDL emitters.

use pgdorm_ir::{
    CheckConstraint, ColumnDef, ForeignKeyDef, GeneratedCol, PgType, TableDef, TempMode,
    TemporalConstraint, UniqueConstraint,
};

use crate::ddl::{
    collect_table_defs, format_check_clause, format_partition_clause, qualify_table, quote_ident,
};
use crate::layout::push_indented;

use super::{alter_table, drop_obj_sql, format_column_ddl, format_pg_type_sql, DdlStmt};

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

/// Single unified `CREATE [UNLOGGED|TEMP] TABLE IF NOT EXISTS ...` emitter driven by `TableDef`.
pub(crate) fn format_create_table_sql(
    table: &TableDef,
    default_schema: Option<&str>,
    pk_name: Option<&str>,
) -> String {
    let is_temp = table.temp_mode.is_some();
    let schema = if is_temp {
        None
    } else {
        table.schema.as_deref().or(default_schema)
    };
    let qualified_table = qualify_table(schema, &table.name);
    let (cols, constraints) = collect_table_defs(table, default_schema, pk_name);
    let body = format_table_body(&cols, &constraints);
    let partition_clause = if table.external_partition {
        String::new()
    } else {
        format_partition_clause(table.partition_by.as_ref())
    };
    match table.temp_mode {
        None if table.unlogged => {
            format!(
                "CREATE UNLOGGED TABLE IF NOT EXISTS {qualified_table} ({body}){partition_clause}"
            )
        }
        None => format!("CREATE TABLE IF NOT EXISTS {qualified_table} ({body}){partition_clause}"),
        Some(TempMode::DeleteRows) => {
            format!(
                "CREATE TEMP TABLE IF NOT EXISTS {qualified_table} ({body}) ON COMMIT DELETE ROWS"
            )
        }
        Some(TempMode::Drop) => {
            format!("CREATE TEMP TABLE IF NOT EXISTS {qualified_table} ({body}) ON COMMIT DROP")
        }
    }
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
    let table = TableDef {
        schema: Some(schema.clone()),
        name: name.clone(),
        columns: columns
            .iter()
            .map(|c| ColumnDef {
                name: c.name.clone(),
                pg_type: PgType::Custom(format_pg_type_sql(&c.pg_type)),
                nullable: c.nullable,
                primary_key: false,
                unique: false,
                nulls_not_distinct: false,
                identity: c.identity,
                is_discriminator: false,
                default_sql: c.default_sql.clone(),
                generated: c.generated_expr.as_ref().map(|expr_sql| GeneratedCol {
                    expr_sql: expr_sql.clone(),
                    stored: c.generated_stored,
                }),
                collation: c.collation.clone(),
                comment: None,
            })
            .collect(),
        pk_order: pk_columns.clone(),
        foreign_keys: fks
            .iter()
            .map(|fk| ForeignKeyDef {
                name: Some(fk.name.clone()),
                columns: fk.columns.clone(),
                ref_schema: fk.ref_schema.clone(),
                ref_table: fk.ref_table.clone(),
                ref_columns: fk.ref_columns.clone(),
                on_delete: fk.on_delete.clone(),
                auto_index: false,
                deferrable: fk.deferrable,
                initially_deferred: fk.initially_deferred,
                enforced: fk.enforced,
                period: fk.period,
            })
            .collect(),
        unique_constraints: uniques
            .iter()
            .map(|(n, cols, nnd)| UniqueConstraint {
                name: Some(n.clone()),
                columns: cols.clone(),
                nulls_not_distinct: *nnd,
            })
            .collect(),
        indexes: Vec::new(),
        temporal_constraints: temporals
            .iter()
            .map(|(n, cols, range_col, is_pk)| TemporalConstraint {
                name: Some(n.clone()),
                columns: cols.clone(),
                range_column: range_col.clone(),
                is_primary_key: *is_pk,
            })
            .collect(),
        excludes: excludes.clone(),
        checks: checks
            .iter()
            .map(|(n, expr_sql, enforced)| CheckConstraint {
                name: Some(n.clone()),
                expr_sql: expr_sql.clone(),
                enforced: *enforced,
            })
            .collect(),
        partition_by: partition_by.clone(),
        external_partition: false,
        temp_mode: None,
        unlogged: *unlogged,
        comment: None,
    };
    format_create_table_sql(&table, Some(schema), primary_key_name.as_deref())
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
