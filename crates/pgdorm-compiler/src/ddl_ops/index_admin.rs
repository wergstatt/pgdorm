//! Index, rename, maintenance (`REINDEX`/`REPACK`/`ANALYZE`), and collation DDL emitters.

use std::fmt::Write as _;

use crate::ddl::{qualify_table, quote_ident};

use super::table::{format_comment_on_column, format_comment_on_table};
use super::{alter_table, drop_obj_sql, DdlStmt};

pub(super) fn compile_rename_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::RenameConstraint {
            schema,
            table,
            old_name,
            new_name,
        } => alter_table(
            schema,
            table,
            format_args!(
                "RENAME CONSTRAINT {} TO {}",
                quote_ident(old_name),
                quote_ident(new_name)
            ),
        ),
        DdlStmt::RenameIndex {
            schema,
            old_name,
            new_name,
        } => format!(
            "ALTER INDEX {}\n  RENAME TO {}",
            qualify_table(Some(schema), old_name),
            quote_ident(new_name)
        ),
        _ => unreachable!("non-rename variant routed to compile_rename_ddl"),
    }
}

pub(super) fn compile_index_and_admin_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::DropConstraint {
            schema,
            table,
            name,
        } => alter_table(
            schema,
            table,
            format_args!("DROP CONSTRAINT IF EXISTS {}", quote_ident(name)),
        ),
        DdlStmt::ValidateConstraint {
            schema,
            table,
            name,
        } => alter_table(
            schema,
            table,
            format_args!("VALIDATE CONSTRAINT {}", quote_ident(name)),
        ),
        DdlStmt::CreateIndex {
            schema,
            table,
            name,
            columns,
            unique,
            nulls_not_distinct,
            concurrently,
            where_sql,
            method,
            opclasses,
            include,
        } => format_create_index_sql(&CreateIndexSqlSpec {
            unique: *unique,
            nulls_not_distinct: *nulls_not_distinct,
            concurrently: *concurrently,
            only: false,
            name,
            schema: Some(schema),
            table,
            cols: columns,
            column_orders: &[],
            where_sql: where_sql.as_deref(),
            method,
            opclasses,
            include,
            exprs: &[],
            storage_params: &[],
        }),
        DdlStmt::AttachIndexPartition {
            schema,
            parent_index,
            child_schema,
            child_index,
        } => format!(
            "ALTER INDEX {}\n  ATTACH PARTITION {}",
            qualify_table(Some(schema), parent_index),
            qualify_table(Some(child_schema), child_index),
        ),
        DdlStmt::DropIndex {
            schema,
            name,
            concurrently,
        } => {
            let conc = if *concurrently { "CONCURRENTLY " } else { "" };
            format!(
                "DROP INDEX {conc}IF EXISTS {}",
                qualify_table(Some(schema), name)
            )
        }
        DdlStmt::ReindexIndex { .. }
        | DdlStmt::RepackTable { .. }
        | DdlStmt::CreateCollation { .. }
        | DdlStmt::DropCollation { .. } => compile_maintenance_and_collation_ddl(stmt),
        DdlStmt::AnalyzeTable { schema, table } => {
            format!("ANALYZE {}", qualify_table(Some(schema), table))
        }
        DdlStmt::CommentOnTable {
            schema,
            table,
            comment,
        } => format_comment_on_table(schema.as_deref(), table, comment.as_deref()),
        DdlStmt::CommentOnColumn {
            schema,
            table,
            column,
            comment,
        } => format_comment_on_column(schema.as_deref(), table, column, comment.as_deref()),
        DdlStmt::DeallocateAll => "DEALLOCATE ALL".to_string(),
        _ => unreachable!("non-admin variant routed to compile_index_and_admin_ddl"),
    }
}

fn compile_maintenance_and_collation_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::ReindexIndex {
            schema,
            name,
            concurrently,
        } => {
            let conc = if *concurrently { "CONCURRENTLY " } else { "" };
            format!("REINDEX INDEX {conc}{}", qualify_table(Some(schema), name))
        }
        DdlStmt::RepackTable {
            schema,
            table,
            using_index,
            concurrently,
            analyze,
        } => format_repack_table(
            schema,
            table,
            using_index.as_deref(),
            *concurrently,
            *analyze,
        ),
        DdlStmt::CreateCollation {
            schema,
            name,
            provider,
            locale,
            deterministic,
            if_not_exists,
        } => {
            let ine = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            let prov = quote_ident(&provider.trim().to_ascii_lowercase());
            let loc = locale.replace('\'', "''");
            format!(
                "CREATE COLLATION {ine}{} (provider = {prov}, locale = '{loc}', deterministic = {deterministic})",
                qualify_table(Some(schema), name)
            )
        }
        DdlStmt::DropCollation {
            schema,
            name,
            if_exists,
            cascade,
        } => drop_obj_sql(
            "COLLATION",
            &qualify_table(Some(schema), name),
            *if_exists,
            *cascade,
        ),
        _ => unreachable!("non-maintenance/collation variant"),
    }
}

fn format_repack_table(
    schema: &str,
    table: &str,
    using_index: Option<&str>,
    concurrently: bool,
    analyze: bool,
) -> String {
    let mut sql = match (concurrently, analyze) {
        (true, true) => "REPACK (CONCURRENTLY, ANALYZE) ".to_owned(),
        (true, false) => "REPACK (CONCURRENTLY) ".to_owned(),
        (false, true) => "REPACK (ANALYZE) ".to_owned(),
        (false, false) => "REPACK ".to_owned(),
    };
    sql.push_str(&qualify_table(Some(schema), table));
    if let Some(idx) = using_index.map(str::trim).filter(|s| !s.is_empty()) {
        sql.push_str(" USING INDEX ");
        pgdorm_ir::push_quoted_ident(&mut sql, idx);
    }
    sql
}

pub(crate) fn format_index_col_list(
    cols: &[String],
    orders: &[pgdorm_ir::IndexColumnOrder],
    exprs: &[Option<String>],
    opclasses: &[Option<String>],
) -> String {
    let key_count = cols.len().max(exprs.len());
    (0..key_count)
        .map(|i| {
            let mut key = match exprs.get(i).and_then(|e| e.as_deref()) {
                Some(expr) => format!("({expr})"),
                None => quote_ident(cols.get(i).map_or("", String::as_str)),
            };
            if let Some(oc) = opclasses
                .get(i)
                .and_then(|o| o.as_deref())
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                key.push(' ');
                key.push_str(oc);
            }
            if let Some(ord) = orders.get(i).map(|o| o.as_sql()).filter(|s| !s.is_empty()) {
                key.push(' ');
                key.push_str(ord);
            }
            key
        })
        .collect::<Vec<_>>()
        .join(", ")
}

pub struct CreateIndexSqlSpec<'a> {
    pub unique: bool,
    pub nulls_not_distinct: bool,
    pub concurrently: bool,
    pub only: bool,
    pub name: &'a str,
    pub schema: Option<&'a str>,
    pub table: &'a str,
    pub cols: &'a [String],
    pub column_orders: &'a [pgdorm_ir::IndexColumnOrder],
    pub where_sql: Option<&'a str>,
    pub method: &'a pgdorm_ir::IndexMethod,
    pub opclasses: &'a [Option<String>],
    pub include: &'a [String],
    pub exprs: &'a [Option<String>],
    pub storage_params: &'a [pgdorm_ir::StorageParam],
}

pub fn format_create_index_sql(spec: &CreateIndexSqlSpec<'_>) -> String {
    let uniq = if spec.unique { "UNIQUE " } else { "" };
    let conc = if spec.concurrently {
        "CONCURRENTLY "
    } else {
        ""
    };
    let only = if spec.only { "ONLY " } else { "" };
    let using = match spec.method {
        pgdorm_ir::IndexMethod::Btree => String::new(),
        other => format!(" USING {}", other.as_sql()),
    };
    let mut sql = format!(
        "CREATE {uniq}INDEX {conc}IF NOT EXISTS {}\n  ON {only}{}{using} ({})",
        quote_ident(spec.name),
        qualify_table(spec.schema, spec.table),
        format_index_col_list(spec.cols, spec.column_orders, spec.exprs, spec.opclasses)
    );
    if !spec.include.is_empty() {
        let _ = write!(
            sql,
            " INCLUDE ({})",
            crate::ddl::format_ident_list(spec.include)
        );
    }
    if spec.unique && spec.nulls_not_distinct {
        sql.push_str(" NULLS NOT DISTINCT");
    }
    if !spec.storage_params.is_empty() {
        let formatted: Vec<String> = spec
            .storage_params
            .iter()
            .map(|p| format!("{} = {}", p.key(), p.value_sql()))
            .collect();
        let _ = write!(sql, "\n  WITH ({})", formatted.join(", "));
    }
    if let Some(w) = spec.where_sql {
        sql.push_str("\n  WHERE ");
        sql.push_str(w);
    }
    sql
}

/// Validate per-column operator classes and compile a `CREATE INDEX` statement.
pub fn format_create_index_sql_checked(
    spec: &CreateIndexSqlSpec<'_>,
) -> Result<String, pgdorm_ir::IrError> {
    if spec.only && spec.concurrently {
        return Err(pgdorm_ir::IrError::InvalidDdlExpression {
            reason: "CREATE INDEX ON ONLY cannot be combined with CONCURRENTLY".to_owned(),
        });
    }
    pgdorm_ir::validate_opclasses(spec.opclasses)?;
    Ok(format_create_index_sql(spec))
}
