//! Schema, table, index, and RLS DDL emitters.

use crate::ddl::{
    format_check_clause, format_partition_clause, format_table_constraints, qualify_table,
    quote_ident, FkClauseSpec, TableConstraintsSpec,
};

use crate::layout::push_indented;

use std::fmt::Write as _;

use super::{alter_table, drop_obj_sql, format_column_ddl, CreatePolicySpec, DdlStmt};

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

pub(super) fn compile_security_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::EnableRls {
            schema,
            table,
            force,
        } => {
            let verb = if *force { "FORCE" } else { "ENABLE" };
            alter_table(schema, table, format_args!("{verb} ROW LEVEL SECURITY"))
        }
        DdlStmt::DisableRls {
            schema,
            table,
            no_force,
        } => {
            let verb = if *no_force { "NO FORCE" } else { "DISABLE" };
            alter_table(schema, table, format_args!("{verb} ROW LEVEL SECURITY"))
        }
        DdlStmt::CreatePolicy { spec } => format_create_policy_sql(spec),
        DdlStmt::DropPolicy {
            schema,
            table,
            name,
            if_exists,
        } => format_drop_policy_sql(schema, table, name, *if_exists),
        _ => unreachable!("non-security variant routed to compile_security_ddl"),
    }
}

fn format_create_policy_sql(spec: &CreatePolicySpec) -> String {
    let mut sql = format!(
        "CREATE POLICY {} ON {}",
        quote_ident(&spec.name),
        qualify_table(Some(&spec.schema), &spec.table)
    );
    if !spec.permissive {
        sql.push_str(" AS RESTRICTIVE");
    }
    let cmd = spec.cmd.trim().to_ascii_uppercase();
    if !cmd.is_empty() && cmd != "ALL" {
        let _ = write!(sql, " FOR {cmd}");
    }
    let roles: Vec<&str> = spec
        .roles
        .iter()
        .map(String::as_str)
        .map(str::trim)
        .filter(|r| !r.is_empty())
        .collect();
    if !roles.is_empty() && !(roles.len() == 1 && roles[0].eq_ignore_ascii_case("public")) {
        sql.push_str(" TO ");
        for (idx, role) in roles.iter().enumerate() {
            if idx > 0 {
                sql.push_str(", ");
            }
            sql.push_str(&super::rbac::format_role_target(role));
        }
    }
    if let Some(u) = spec.using_sql.as_deref() {
        let _ = write!(sql, " USING ({u})");
    }
    if let Some(wc) = spec.with_check_sql.as_deref() {
        let _ = write!(sql, " WITH CHECK ({wc})");
    }
    sql
}

fn format_drop_policy_sql(schema: &str, table: &str, name: &str, if_exists: bool) -> String {
    let ie = if if_exists { "IF EXISTS " } else { "" };
    format!(
        "DROP POLICY {ie}{} ON {}",
        quote_ident(name),
        qualify_table(Some(schema), table)
    )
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
    let using = match spec.method {
        pgdorm_ir::IndexMethod::Btree => String::new(),
        other => format!(" USING {}", other.as_sql()),
    };
    let mut sql = format!(
        "CREATE {uniq}INDEX {conc}IF NOT EXISTS {}\n  ON {}{using} ({})",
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
    pgdorm_ir::validate_opclasses(spec.opclasses)?;
    Ok(format_create_index_sql(spec))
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
