//! Pure algebraic PostgreSQL 18+ DDL statement AST and deterministic SQL emitter.

mod alter;
mod ast;
pub(crate) mod objects;
pub mod plpgsql;
pub(crate) mod sequence;
pub(crate) mod table;

pub use alter::CommentTarget;
pub use ast::{
    BackfillEnumFkSpec, CreatePolicySpec, DdlColumn, DdlFk, DdlStmt, GrantScope, IdentitySeqOptions,
};
pub use objects::{CreateTriggerSpec, TriggerEvent, TriggerLevel, TriggerTiming};
pub use objects::{FunctionArg, FunctionBody, FunctionParallel, FunctionVolatility};
pub use plpgsql::PlpgsqlStmt;
pub use table::compile_create_extension;

/// Closed set of PostgreSQL `CREATE SEQUENCE ... AS <data_type>` integer types.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SequenceDataType {
    Smallint,
    Integer,
    Bigint,
}

impl SequenceDataType {
    pub const fn as_sql(self) -> &'static str {
        match self {
            Self::Smallint => "SMALLINT",
            Self::Integer => "INTEGER",
            Self::Bigint => "BIGINT",
        }
    }
}

impl std::str::FromStr for SequenceDataType {
    type Err = crate::error::CompileError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "smallint" | "int2" => Ok(Self::Smallint),
            "integer" | "int4" | "int" => Ok(Self::Integer),
            "bigint" | "int8" => Ok(Self::Bigint),
            _ => Err(crate::error::CompileError::InvalidSequenceDataType {
                raw: raw.to_owned(),
            }),
        }
    }
}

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

pub(super) fn drop_obj_sql(kind: &str, target: &str, if_exists: bool, cascade: bool) -> String {
    let ie = if if_exists { "IF EXISTS " } else { "" };
    let casc = if cascade { " CASCADE" } else { "" };
    format!("DROP {kind} {ie}{target}{casc}")
}

fn compile_create_database(name: &str, template: Option<&str>) -> String {
    let mut out = String::from("CREATE DATABASE ");
    pgdorm_ir::push_quoted_ident(&mut out, name);
    if let Some(tpl) = template {
        out.push_str(" TEMPLATE ");
        pgdorm_ir::push_quoted_ident(&mut out, tpl);
    }
    out
}

fn compile_drop_database(name: &str, if_exists: bool, force: bool) -> String {
    let mut out = String::from("DROP DATABASE ");
    if if_exists {
        out.push_str("IF EXISTS ");
    }
    pgdorm_ir::push_quoted_ident(&mut out, name);
    if force {
        out.push_str(" WITH (FORCE)");
    }
    out
}

/// Emit canonical PostgreSQL 18+ DDL SQL from a typed `DdlStmt`.
pub fn compile_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateDatabase { name, template } => {
            compile_create_database(name, template.as_deref())
        }
        DdlStmt::DropDatabase {
            name,
            if_exists,
            force,
        } => compile_drop_database(name, *if_exists, *force),
        DdlStmt::CreateSchema { .. }
        | DdlStmt::DropSchema { .. }
        | DdlStmt::CreateTable { .. }
        | DdlStmt::CreateTempScratch { .. }
        | DdlStmt::CreatePartition { .. }
        | DdlStmt::AttachPartition { .. }
        | DdlStmt::DetachPartition { .. }
        | DdlStmt::DropTable { .. }
        | DdlStmt::RenameTable { .. }
        | DdlStmt::SetTablePersistence { .. } => table::compile_schema_and_table_ddl(stmt),
        DdlStmt::SetComment { .. } => alter::compile_comment_ddl(stmt),
        DdlStmt::CreateView { .. }
        | DdlStmt::DropView { .. }
        | DdlStmt::CreateMaterializedView { .. }
        | DdlStmt::RefreshMaterializedView { .. }
        | DdlStmt::DropMaterializedView { .. } => objects::compile_view_ddl(stmt),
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
        | DdlStmt::AddPrimaryKey { .. }
        | DdlStmt::AlterConstraintEnforced { .. } => alter::compile_constraint_ddl(stmt),
        DdlStmt::CreateSequence { .. }
        | DdlStmt::AlterSequenceOwnedBy { .. }
        | DdlStmt::DropSequence { .. } => sequence::compile_sequence_ddl(stmt),
        DdlStmt::CreateFunction { .. } | DdlStmt::DropFunction { .. } => {
            objects::compile_routine_ddl(stmt)
        }
        DdlStmt::RenameConstraint { .. } | DdlStmt::RenameIndex { .. } => {
            table::compile_rename_ddl(stmt)
        }
        DdlStmt::DropConstraint { .. }
        | DdlStmt::ValidateConstraint { .. }
        | DdlStmt::CreateIndex { .. }
        | DdlStmt::DropIndex { .. }
        | DdlStmt::AnalyzeTable { .. }
        | DdlStmt::RepackTable { .. }
        | DdlStmt::DeallocateAll => table::compile_index_and_admin_ddl(stmt),
        DdlStmt::EnableRls { .. }
        | DdlStmt::DisableRls { .. }
        | DdlStmt::CreatePolicy { .. }
        | DdlStmt::DropPolicy { .. }
        | DdlStmt::GrantSchema { .. }
        | DdlStmt::RevokeSchema { .. } => table::compile_security_ddl(stmt),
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
        DdlStmt::CreateTrigger { spec } => objects::compile_create_trigger(spec),
        DdlStmt::DropTrigger {
            schema,
            table,
            name,
            if_exists,
            cascade,
        } => objects::compile_drop_trigger(schema, table, name, *if_exists, *cascade),
        DdlStmt::BackfillEnumFk { spec } => alter::compile_backfill_enum_fk(spec),
    }
}

#[cfg(test)]
mod tests {
    use super::{compile_ddl, DdlStmt};

    #[test]
    fn compiles_create_and_drop_database_ddl() {
        assert_eq!(
            compile_ddl(&DdlStmt::CreateDatabase {
                name: "dorm_test".into(),
                template: None,
            }),
            "CREATE DATABASE dorm_test"
        );
        assert_eq!(
            compile_ddl(&DdlStmt::CreateDatabase {
                name: "Dorm \"App\"".into(),
                template: Some("template0".into()),
            }),
            "CREATE DATABASE \"Dorm \"\"App\"\"\" TEMPLATE template0"
        );
        assert_eq!(
            compile_ddl(&DdlStmt::DropDatabase {
                name: "dorm_test".into(),
                if_exists: true,
                force: false,
            }),
            "DROP DATABASE IF EXISTS dorm_test"
        );
        assert_eq!(
            compile_ddl(&DdlStmt::DropDatabase {
                name: "order".into(),
                if_exists: false,
                force: true,
            }),
            "DROP DATABASE \"order\" WITH (FORCE)"
        );
    }
}
