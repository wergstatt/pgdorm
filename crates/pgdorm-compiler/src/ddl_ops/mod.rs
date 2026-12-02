//! Pure algebraic PostgreSQL 18+ DDL statement AST and deterministic SQL emitter.

mod alter;
pub(crate) mod sequence;
mod table;

use std::fmt::Arguments;

use crate::ddl::{format_column_def, qualify_table, quote_ident, ColumnDdlSpec};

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
    CreateSequence {
        schema: String,
        name: String,
        data_type: String,
        if_not_exists: bool,
    },
    AlterSequenceOwnedBy {
        schema: String,
        name: String,
        table_schema: String,
        table: String,
        column: String,
    },
    DeallocateAll,
}

/// Uppercase SQL type keywords while preserving case inside double-quoted identifiers (e.g. `"Role"`).
pub(super) fn format_pg_type_sql(raw: &str) -> String {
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

pub(super) fn format_column_ddl(col: &DdlColumn) -> String {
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

pub(super) fn alter_table(schema: &str, table: &str, action: Arguments<'_>) -> String {
    format!(
        "ALTER TABLE {} {action}",
        qualify_table(Some(schema), table)
    )
}

pub(super) fn alter_col(schema: &str, table: &str, col: &str, action: Arguments<'_>) -> String {
    alter_table(
        schema,
        table,
        format_args!("ALTER COLUMN {} {action}", quote_ident(col)),
    )
}

/// Emit canonical PostgreSQL 18+ DDL SQL from a typed `DdlStmt`.
pub fn compile_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateSchema { .. }
        | DdlStmt::DropSchema { .. }
        | DdlStmt::CreateTable { .. }
        | DdlStmt::CreateTempScratch { .. }
        | DdlStmt::CreatePartition { .. }
        | DdlStmt::DropTable { .. }
        | DdlStmt::RenameTable { .. } => table::compile_schema_and_table_ddl(stmt),
        DdlStmt::AddColumn { .. }
        | DdlStmt::DropColumn { .. }
        | DdlStmt::RenameColumn { .. }
        | DdlStmt::AlterColumnType { .. }
        | DdlStmt::AlterColumnExpression { .. } => alter::compile_column_structure_ddl(stmt),
        DdlStmt::AddColumnIdentity { .. }
        | DdlStmt::DropColumnIdentity { .. }
        | DdlStmt::SetColumnDefault { .. }
        | DdlStmt::DropColumnDefault { .. }
        | DdlStmt::AddNotNullNotValid { .. }
        | DdlStmt::SetNotNull { .. }
        | DdlStmt::DropNotNull { .. }
        | DdlStmt::RestartIdentity { .. } => alter::compile_column_attr_ddl(stmt),
        DdlStmt::AddTemporalConstraint { .. }
        | DdlStmt::AddForeignKey { .. }
        | DdlStmt::AddCheck { .. }
        | DdlStmt::AddUnique { .. }
        | DdlStmt::AddUniqueUsingIndex { .. }
        | DdlStmt::AddPrimaryKey { .. } => alter::compile_constraint_ddl(stmt),
        DdlStmt::CreateSequence { .. } | DdlStmt::AlterSequenceOwnedBy { .. } => {
            sequence::compile_sequence_ddl(stmt)
        }
        DdlStmt::DropConstraint { .. }
        | DdlStmt::ValidateConstraint { .. }
        | DdlStmt::CreateIndex { .. }
        | DdlStmt::DropIndex { .. }
        | DdlStmt::AnalyzeTable { .. }
        | DdlStmt::EnableRls { .. }
        | DdlStmt::CreatePolicy { .. }
        | DdlStmt::GrantSchema { .. }
        | DdlStmt::DeallocateAll => table::compile_index_and_admin_ddl(stmt),
    }
}
