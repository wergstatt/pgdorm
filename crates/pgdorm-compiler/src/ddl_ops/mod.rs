//! Pure algebraic PostgreSQL 18+ DDL statement AST and deterministic SQL emitter.

mod alter;
mod ast;
pub(crate) mod index_admin;
mod rbac;
mod security;
pub(crate) mod table;

pub use ast::{CreatePolicySpec, DdlColumn, DdlFk, DdlStmt};
pub use rbac::compile_rbac_ddl;
pub use table::compile_create_extension;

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
        collation: col.collation.as_deref(),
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
        | DdlStmt::RenameTable { .. } => table::compile_schema_and_table_ddl(stmt),
        DdlStmt::AddColumn { .. }
        | DdlStmt::DropColumn { .. }
        | DdlStmt::RenameColumn { .. }
        | DdlStmt::AlterColumnType { .. }
        | DdlStmt::AlterColumnExpression { .. } => alter::compile_column_structure_ddl(stmt),
        DdlStmt::SetColumnDefault { .. }
        | DdlStmt::DropColumnDefault { .. }
        | DdlStmt::AddNotNullNotValid { .. }
        | DdlStmt::SetNotNull { .. }
        | DdlStmt::DropNotNull { .. } => alter::compile_column_attr_ddl(stmt),
        DdlStmt::AddTemporalConstraint { .. }
        | DdlStmt::AddExclude { .. }
        | DdlStmt::AddForeignKey { .. }
        | DdlStmt::AddCheck { .. }
        | DdlStmt::AddUnique { .. }
        | DdlStmt::AddUniqueUsingIndex { .. }
        | DdlStmt::AddPrimaryKey { .. }
        | DdlStmt::AlterConstraintEnforced { .. } => alter::compile_constraint_ddl(stmt),
        DdlStmt::RenameConstraint { .. } | DdlStmt::RenameIndex { .. } => {
            index_admin::compile_rename_ddl(stmt)
        }
        DdlStmt::DropConstraint { .. }
        | DdlStmt::ValidateConstraint { .. }
        | DdlStmt::CreateIndex { .. }
        | DdlStmt::DropIndex { .. }
        | DdlStmt::AttachIndexPartition { .. }
        | DdlStmt::ReindexIndex { .. }
        | DdlStmt::RepackTable { .. }
        | DdlStmt::CreateCollation { .. }
        | DdlStmt::DropCollation { .. }
        | DdlStmt::AnalyzeTable { .. }
        | DdlStmt::CommentOnTable { .. }
        | DdlStmt::CommentOnColumn { .. }
        | DdlStmt::DeallocateAll => index_admin::compile_index_and_admin_ddl(stmt),
        DdlStmt::EnableRls { .. }
        | DdlStmt::DisableRls { .. }
        | DdlStmt::CreatePolicy { .. }
        | DdlStmt::DropPolicy { .. }
        | DdlStmt::CreateAppendOnlyTriggerFn { .. }
        | DdlStmt::CreateAppendOnlyTrigger { .. }
        | DdlStmt::DropTrigger { .. }
        | DdlStmt::DropFunction { .. } => security::compile_security_ddl(stmt),
        DdlStmt::CreateRole { .. }
        | DdlStmt::GrantRole { .. }
        | DdlStmt::RevokeRole { .. }
        | DdlStmt::GrantSchema { .. }
        | DdlStmt::RevokeSchema { .. }
        | DdlStmt::GrantTable { .. }
        | DdlStmt::RevokeTable { .. }
        | DdlStmt::GrantSchemaSequences { .. }
        | DdlStmt::RevokeSchemaSequences { .. }
        | DdlStmt::AlterDefaultPrivileges { .. } => rbac::format_rbac_ddl(stmt),
    }
}

fn validate_ddl_stmt(stmt: &DdlStmt) -> Result<(), pgdorm_ir::IrError> {
    match stmt {
        DdlStmt::CommentOnTable { comment, .. } | DdlStmt::CommentOnColumn { comment, .. } => {
            pgdorm_ir::validate_opt_comment(comment.as_deref())
        }
        DdlStmt::CreatePartition { name, .. } => {
            if name.len() > pgdorm_ir::PG_MAX_IDENT_BYTES {
                return Err(pgdorm_ir::IrError::IdentifierTooLong {
                    kind: "partition",
                    name: name.clone(),
                    bytes: name.len(),
                    max: pgdorm_ir::PG_MAX_IDENT_BYTES,
                });
            }
            Ok(())
        }
        DdlStmt::CreateIndex { opclasses, .. } => pgdorm_ir::validate_opclasses(opclasses),
        DdlStmt::CreateTable { columns, .. } | DdlStmt::CreateTempScratch { columns, .. } => {
            for col in columns {
                if let Some(coll) = col.collation.as_deref() {
                    pgdorm_ir::parse_collation_name(coll)?;
                }
            }
            Ok(())
        }
        DdlStmt::AddColumn { column, .. } => {
            if let Some(coll) = column.collation.as_deref() {
                pgdorm_ir::parse_collation_name(coll)?;
            }
            Ok(())
        }
        DdlStmt::CreateCollation {
            schema,
            name,
            provider,
            locale,
            ..
        } => pgdorm_ir::validate_collation_def(schema, name, provider, locale),
        DdlStmt::DropCollation { schema, name, .. } => {
            if schema.trim().is_empty() || schema.contains('\0') {
                return Err(pgdorm_ir::IrError::InvalidCollation {
                    raw: schema.clone(),
                });
            }
            if name.trim().is_empty() || name.contains('\0') {
                return Err(pgdorm_ir::IrError::InvalidCollation { raw: name.clone() });
            }
            Ok(())
        }
        DdlStmt::CreateAppendOnlyTriggerFn {
            schema,
            function_name,
            message,
        } => {
            security::validate_trigger_ident("schema", schema)?;
            security::validate_trigger_ident("function_name", function_name)?;
            security::validate_trigger_message(message)
        }
        DdlStmt::CreateAppendOnlyTrigger {
            schema,
            table,
            name,
            function_name,
        } => {
            security::validate_trigger_ident("schema", schema)?;
            security::validate_trigger_ident("table", table)?;
            security::validate_trigger_ident("trigger name", name)?;
            security::validate_trigger_ident("function_name", function_name)
        }
        DdlStmt::DropTrigger {
            schema,
            table,
            name,
            ..
        } => {
            security::validate_trigger_ident("schema", schema)?;
            security::validate_trigger_ident("table", table)?;
            security::validate_trigger_ident("trigger name", name)
        }
        DdlStmt::DropFunction {
            schema,
            function_name,
            ..
        } => {
            security::validate_trigger_ident("schema", schema)?;
            security::validate_trigger_ident("function_name", function_name)
        }
        _ => Ok(()),
    }
}

/// Validate and compile any `DdlStmt`, returning `IrError` for invalid RBAC privileges or targets.
pub fn compile_ddl_checked(stmt: &DdlStmt) -> Result<String, pgdorm_ir::IrError> {
    match stmt {
        DdlStmt::CreateRole { .. }
        | DdlStmt::GrantRole { .. }
        | DdlStmt::RevokeRole { .. }
        | DdlStmt::GrantSchema { .. }
        | DdlStmt::RevokeSchema { .. }
        | DdlStmt::GrantTable { .. }
        | DdlStmt::RevokeTable { .. }
        | DdlStmt::GrantSchemaSequences { .. }
        | DdlStmt::RevokeSchemaSequences { .. }
        | DdlStmt::AlterDefaultPrivileges { .. } => compile_rbac_ddl(stmt),
        _ => {
            validate_ddl_stmt(stmt)?;
            Ok(compile_ddl(stmt))
        }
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
