//! Pure algebraic PostgreSQL 18+ DDL statement AST and deterministic SQL emitter.

mod alter;
mod ast;
mod comment;
pub(crate) mod index;
pub mod plpgsql;
pub(crate) mod routine;
pub(crate) mod sequence;
pub(crate) mod table;
pub mod trigger;
mod view;

pub use ast::{
    CommentTarget, DdlColumn, DdlFk, DdlStmt, FunctionArg, FunctionBody, FunctionParallel,
    FunctionVolatility, GrantScope, IdentitySeqOptions,
};
pub use plpgsql::PlpgsqlStmt;
pub use table::compile_create_extension;
pub use trigger::{CreateTriggerSpec, TriggerEvent, TriggerLevel, TriggerTiming};

use std::fmt::Arguments;

use crate::ddl::{format_column_def, qualify_table, quote_ident, ColumnDdlSpec};
use crate::layout::indent_continuations;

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
        identity: col.identity,
        default_sql: col.default_sql.as_deref(),
        generated_expr: col.generated_expr.as_deref(),
        generated_stored: col.generated_stored,
    })
}

pub(super) fn alter_table(schema: &str, table: &str, action: Arguments<'_>) -> String {
    let t = qualify_table(Some(schema), table);
    let body = indent_continuations(&format!("{action}"), "  ");
    format!("ALTER TABLE {t}\n  {body}")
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
        | DdlStmt::RenameTable { .. }
        | DdlStmt::SetTablePersistence { .. } => table::compile_schema_and_table_ddl(stmt),
        DdlStmt::SetComment { .. } => comment::compile_comment_ddl(stmt),
        DdlStmt::CreateView { .. }
        | DdlStmt::DropView { .. }
        | DdlStmt::CreateMaterializedView { .. }
        | DdlStmt::RefreshMaterializedView { .. }
        | DdlStmt::DropMaterializedView { .. } => view::compile_view_ddl(stmt),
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
        DdlStmt::CreateSequence { .. }
        | DdlStmt::AlterSequenceOwnedBy { .. }
        | DdlStmt::DropSequence { .. } => sequence::compile_sequence_ddl(stmt),
        DdlStmt::CreateFunction { .. } | DdlStmt::DropFunction { .. } => {
            routine::compile_routine_ddl(stmt)
        }
        DdlStmt::RenameConstraint { .. } | DdlStmt::RenameIndex { .. } => {
            table::compile_rename_ddl(stmt)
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
        DdlStmt::CreateTriggerFunction {
            schema,
            name,
            stmts,
            or_replace,
            security_definer,
        } => plpgsql::compile_create_trigger_function(
            schema,
            name,
            stmts,
            *or_replace,
            *security_definer,
        ),
        DdlStmt::DropTriggerFunction {
            schema,
            name,
            if_exists,
            cascade,
        } => plpgsql::compile_drop_trigger_function(schema, name, *if_exists, *cascade),
        DdlStmt::CreateTrigger { spec } => trigger::compile_create_trigger(spec),
        DdlStmt::DropTrigger {
            schema,
            table,
            name,
            if_exists,
            cascade,
        } => trigger::compile_drop_trigger(schema, table, name, *if_exists, *cascade),
    }
}
