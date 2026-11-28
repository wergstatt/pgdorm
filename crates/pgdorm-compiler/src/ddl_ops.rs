//! Pure algebraic PostgreSQL 18+ DDL statement AST and deterministic SQL emitter.

use std::fmt::Arguments;

use crate::ddl::{
    format_check_clause, format_column_def, format_create_index_sql, format_fk_clause,
    format_ident_list, format_temporal_clause, format_unique_clause, qualify_table, quote_ident,
    ColumnDdlSpec,
};

/// Column definition for `CREATE TABLE` / `ALTER TABLE ADD COLUMN`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdlColumn {
    pub name: String,
    pub pg_type: String,
    pub nullable: bool,
    pub identity: bool,
    pub default_sql: Option<String>,
    pub generated_expr: Option<String>,
    pub generated_stored: bool,
}

/// Foreign key specification for `CREATE TABLE` / `ALTER TABLE ADD CONSTRAINT`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdlFk {
    pub name: String,
    pub columns: Vec<String>,
    pub ref_schema: Option<String>,
    pub ref_table: String,
    pub ref_columns: Vec<String>,
    pub on_delete: Option<String>,
}

/// Privilege scope for `GRANT ... ON ... IN SCHEMA ... TO <role>`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GrantScope {
    SchemaUsage,
    AllTables,
    AllSequences,
}

/// Closed algebraic enum of every PostgreSQL DDL statement `pgdorm` can emit.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DdlStmt {
    CreateSchema {
        schema: String,
        if_not_exists: bool,
    },
    DropSchema {
        schema: String,
        if_exists: bool,
        cascade: bool,
    },
    CreateTable {
        schema: String,
        name: String,
        columns: Vec<DdlColumn>,
        pk_columns: Vec<String>,
        uniques: Vec<(String, Vec<String>)>,
        temporals: Vec<(String, Vec<String>, String, bool)>,
        fks: Vec<DdlFk>,
        checks: Vec<(String, String)>,
        partition_by: Option<(String, Vec<String>)>,
    },
    CreateTempScratch {
        name: String,
        columns: Vec<DdlColumn>,
        checks: Vec<(String, String)>,
    },
    CreatePartition {
        schema: Option<String>,
        parent: String,
        name: String,
        for_values: Option<String>,
        is_default: bool,
    },
    DropTable {
        schema: String,
        table: String,
        cascade: bool,
    },
    RenameTable {
        schema: String,
        old_name: String,
        new_name: String,
    },
    AddColumn {
        schema: String,
        table: String,
        column: DdlColumn,
    },
    DropColumn {
        schema: String,
        table: String,
        column: String,
    },
    RenameColumn {
        schema: String,
        table: String,
        old_name: String,
        new_name: String,
    },
    AlterColumnType {
        schema: String,
        table: String,
        column: String,
        new_type: String,
        using_sql: Option<String>,
    },
    AlterColumnExpression {
        schema: String,
        table: String,
        column: String,
        expr_sql: String,
    },
    AddColumnIdentity {
        schema: String,
        table: String,
        column: String,
    },
    DropColumnIdentity {
        schema: String,
        table: String,
        column: String,
    },
    AddTemporalConstraint {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
    },
    SetColumnDefault {
        schema: String,
        table: String,
        column: String,
        default_sql: String,
    },
    DropColumnDefault {
        schema: String,
        table: String,
        column: String,
    },
    AddNotNullNotValid {
        schema: String,
        table: String,
        column: String,
        constraint_name: String,
    },
    SetNotNull {
        schema: String,
        table: String,
        column: String,
    },
    DropNotNull {
        schema: String,
        table: String,
        column: String,
    },
    AddForeignKey {
        schema: String,
        table: String,
        fk: DdlFk,
        not_valid: bool,
    },
    AddCheck {
        schema: String,
        table: String,
        name: String,
        expr_sql: String,
        not_valid: bool,
    },
    AddUnique {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
    },
    AddUniqueUsingIndex {
        schema: String,
        table: String,
        name: String,
        index_name: String,
    },
    AddPrimaryKey {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
    },
    RestartIdentity {
        schema: String,
        table: String,
        column: String,
        start_with: i64,
    },
    DropConstraint {
        schema: String,
        table: String,
        name: String,
    },
    ValidateConstraint {
        schema: String,
        table: String,
        name: String,
    },
    CreateIndex {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        unique: bool,
        concurrently: bool,
        where_sql: Option<String>,
    },
    DropIndex {
        schema: String,
        name: String,
        concurrently: bool,
    },
    AnalyzeTable {
        schema: String,
        table: String,
    },
    EnableRls {
        schema: String,
        table: String,
        force: bool,
    },
    CreatePolicy {
        schema: String,
        table: String,
        name: String,
        using_sql: String,
        with_check_sql: Option<String>,
    },
    GrantSchema {
        schema: String,
        role: String,
        scope: GrantScope,
    },
    DeallocateAll,
}

/// Uppercase SQL type keywords while preserving case inside double-quoted identifiers (e.g. `"Role"`).
fn format_pg_type_sql(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut in_quotes = false;
    for ch in raw.chars() {
        if ch == '"' {
            in_quotes = !in_quotes;
            out.push(ch);
        } else if in_quotes {
            out.push(ch);
        } else {
            for up in ch.to_uppercase() {
                out.push(up);
            }
        }
    }
    out
}

fn format_column_ddl(col: &DdlColumn) -> String {
    let type_sql = format_pg_type_sql(&col.pg_type);
    format_column_def(&ColumnDdlSpec {
        name: &col.name,
        type_sql: &type_sql,
        nullable: col.nullable,
        inline_unique: false,
        identity: col.identity,
        default_sql: col.default_sql.as_deref(),
        generated_expr: col.generated_expr.as_deref(),
        generated_stored: col.generated_stored,
    })
}

fn alter_table(schema: &str, table: &str, action: Arguments<'_>) -> String {
    format!(
        "ALTER TABLE {} {action}",
        qualify_table(Some(schema), table)
    )
}

fn alter_col(schema: &str, table: &str, col: &str, action: Arguments<'_>) -> String {
    alter_table(
        schema,
        table,
        format_args!("ALTER COLUMN {} {action}", quote_ident(col)),
    )
}

/// Emit canonical PostgreSQL 18+ DDL SQL from a typed `DdlStmt`.
pub fn compile_ddl(stmt: &DdlStmt) -> String {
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
        } => {
            let ex = if *if_exists { "IF EXISTS " } else { "" };
            let cas = if *cascade { " CASCADE" } else { "" };
            format!("DROP SCHEMA {ex}{}{cas}", quote_ident(schema))
        }
        DdlStmt::CreateTable {
            schema,
            name,
            columns,
            pk_columns,
            uniques,
            temporals,
            fks,
            checks,
            partition_by,
        } => {
            let qtable = qualify_table(Some(schema), name);
            let mut defs: Vec<String> = columns.iter().map(format_column_ddl).collect();
            let has_temporal_pk = temporals.iter().any(|(_, _, _, is_pk)| *is_pk);
            if !pk_columns.is_empty() && !has_temporal_pk {
                defs.push(format!("PRIMARY KEY ({})", format_ident_list(pk_columns)));
            }
            for (uq_name, cols) in uniques {
                defs.push(format_unique_clause(Some(uq_name), cols));
            }
            for (tc_name, cols, range_col, is_pk) in temporals {
                defs.push(format_temporal_clause(
                    Some(tc_name),
                    cols,
                    range_col,
                    *is_pk,
                ));
            }
            for fk in fks {
                defs.push(format_fk_clause(
                    Some(&fk.name),
                    &fk.columns,
                    Some(fk.ref_schema.as_deref().unwrap_or(schema)),
                    &fk.ref_table,
                    &fk.ref_columns,
                    fk.on_delete.as_deref(),
                ));
            }
            for (chk_name, expr_sql) in checks {
                defs.push(format_check_clause(Some(chk_name), expr_sql));
            }
            let part_sql = match partition_by {
                Some((strat, pcols)) => {
                    format!(" PARTITION BY {strat} ({})", format_ident_list(pcols))
                }
                None => String::new(),
            };
            format!(
                "CREATE TABLE IF NOT EXISTS {qtable} ({}){part_sql}",
                defs.join(", ")
            )
        }
        DdlStmt::CreateTempScratch {
            name,
            columns,
            checks,
        } => {
            let mut defs: Vec<String> = columns.iter().map(format_column_ddl).collect();
            for (chk_name, expr_sql) in checks {
                defs.push(format_check_clause(Some(chk_name), expr_sql));
            }
            format!(
                "CREATE TEMP TABLE {} ({}) ON COMMIT DROP",
                quote_ident(name),
                defs.join(", ")
            )
        }
        DdlStmt::CreatePartition {
            schema,
            parent,
            name,
            for_values,
            is_default,
        } => {
            let parent_ref = qualify_table(schema.as_deref(), parent);
            let part_ref = qualify_table(schema.as_deref(), name);
            let clause = if *is_default {
                "DEFAULT".to_string()
            } else {
                format!("FOR VALUES {}", for_values.as_deref().unwrap_or_default())
            };
            format!("CREATE TABLE IF NOT EXISTS {part_ref} PARTITION OF {parent_ref} {clause}")
        }
        DdlStmt::DropTable {
            schema,
            table,
            cascade,
        } => {
            let cas = if *cascade { " CASCADE" } else { "" };
            format!(
                "DROP TABLE IF EXISTS {}{cas}",
                qualify_table(Some(schema), table)
            )
        }
        DdlStmt::RenameTable {
            schema,
            old_name,
            new_name,
        } => alter_table(
            schema,
            old_name,
            format_args!("RENAME TO {}", quote_ident(new_name)),
        ),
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
            let using = match using_sql {
                Some(u) => format!(" USING {u}"),
                None => String::new(),
            };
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
        DdlStmt::AddColumnIdentity {
            schema,
            table,
            column,
        } => alter_col(
            schema,
            table,
            column,
            format_args!("ADD GENERATED BY DEFAULT AS IDENTITY"),
        ),
        DdlStmt::DropColumnIdentity {
            schema,
            table,
            column,
        } => alter_col(
            schema,
            table,
            column,
            format_args!("DROP IDENTITY IF EXISTS"),
        ),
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
        } => alter_col(schema, table, column, format_args!("DROP DEFAULT")),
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
        } => alter_col(schema, table, column, format_args!("SET NOT NULL")),
        DdlStmt::DropNotNull {
            schema,
            table,
            column,
        } => alter_col(schema, table, column, format_args!("DROP NOT NULL")),
        DdlStmt::AddForeignKey {
            schema,
            table,
            fk,
            not_valid,
        } => {
            let clause = format_fk_clause(
                Some(&fk.name),
                &fk.columns,
                Some(fk.ref_schema.as_deref().unwrap_or(schema)),
                &fk.ref_table,
                &fk.ref_columns,
                fk.on_delete.as_deref(),
            );
            let nv = if *not_valid { " NOT VALID" } else { "" };
            alter_table(schema, table, format_args!("ADD {clause}{nv}"))
        }
        DdlStmt::AddCheck {
            schema,
            table,
            name,
            expr_sql,
            not_valid,
        } => {
            let nv = if *not_valid { " NOT VALID" } else { "" };
            alter_table(
                schema,
                table,
                format_args!("ADD {}{nv}", format_check_clause(Some(name), expr_sql)),
            )
        }
        DdlStmt::AddUnique {
            schema,
            table,
            name,
            columns,
        } => alter_table(
            schema,
            table,
            format_args!("ADD {}", format_unique_clause(Some(name), columns)),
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
        DdlStmt::RestartIdentity {
            schema,
            table,
            column,
            start_with,
        } => alter_col(
            schema,
            table,
            column,
            format_args!("RESTART WITH {start_with}"),
        ),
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
            concurrently,
            where_sql,
        } => format_create_index_sql(
            *unique,
            *concurrently,
            name,
            &qualify_table(Some(schema), table),
            columns,
            where_sql.as_deref(),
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
        DdlStmt::AnalyzeTable { schema, table } => {
            format!("ANALYZE {}", qualify_table(Some(schema), table))
        }
        DdlStmt::EnableRls {
            schema,
            table,
            force,
        } => {
            let verb = if *force { "FORCE" } else { "ENABLE" };
            alter_table(schema, table, format_args!("{verb} ROW LEVEL SECURITY"))
        }
        DdlStmt::CreatePolicy {
            schema,
            table,
            name,
            using_sql,
            with_check_sql,
        } => {
            let wc = match with_check_sql {
                Some(c) => format!(" WITH CHECK ({c})"),
                None => String::new(),
            };
            format!(
                "CREATE POLICY {} ON {} USING ({using_sql}){wc}",
                quote_ident(name),
                qualify_table(Some(schema), table)
            )
        }
        DdlStmt::GrantSchema {
            schema,
            role,
            scope,
        } => {
            let qschema = quote_ident(schema);
            let qrole = quote_ident(role);
            match scope {
                GrantScope::SchemaUsage => format!("GRANT USAGE ON SCHEMA {qschema} TO {qrole}"),
                GrantScope::AllTables => {
                    format!("GRANT ALL ON ALL TABLES IN SCHEMA {qschema} TO {qrole}")
                }
                GrantScope::AllSequences => {
                    format!("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {qschema} TO {qrole}")
                }
            }
        }
        DdlStmt::DeallocateAll => "DEALLOCATE ALL".to_string(),
    }
}
