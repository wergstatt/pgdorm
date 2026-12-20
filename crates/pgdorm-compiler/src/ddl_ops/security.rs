//! Row-level security (`ENABLE`/`DISABLE ROW LEVEL SECURITY` and `POLICY`) DDL emitters.

use std::fmt::Write as _;

use crate::ddl::{qualify_table, quote_ident};

use super::{alter_table, CreatePolicySpec, DdlStmt};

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
        DdlStmt::CreateAppendOnlyTriggerFn {
            schema,
            function_name,
            message,
        } => format_create_append_only_trigger_fn(schema, function_name, message),
        DdlStmt::CreateAppendOnlyTrigger {
            schema,
            table,
            name,
            function_name,
        } => format_create_append_only_trigger(schema, table, name, function_name),
        DdlStmt::DropTrigger {
            schema,
            table,
            name,
            if_exists,
        } => format_drop_trigger_sql(schema, table, name, *if_exists),
        DdlStmt::DropFunction {
            schema,
            function_name,
            if_exists,
        } => format_drop_function_sql(schema, function_name, *if_exists),
        _ => unreachable!("non-security variant routed to compile_security_ddl"),
    }
}

pub(super) fn validate_trigger_ident(label: &str, raw: &str) -> Result<(), pgdorm_ir::IrError> {
    if raw.trim().is_empty() || raw.contains('\0') {
        return Err(pgdorm_ir::IrError::InvalidDdlExpression {
            reason: format!("{label} must be a non-empty PostgreSQL identifier without NUL bytes"),
        });
    }
    Ok(())
}

pub(super) fn validate_trigger_message(message: &str) -> Result<(), pgdorm_ir::IrError> {
    if message.contains('\0') {
        return Err(pgdorm_ir::IrError::InvalidDdlExpression {
            reason: "trigger error message must not contain NUL bytes".to_owned(),
        });
    }
    Ok(())
}

fn choose_dollar_tag(body: &str) -> String {
    if !body.contains("$pgdorm$") {
        return "$pgdorm$".to_owned();
    }
    let mut n = 1u64;
    loop {
        let candidate = format!("$pgdorm_{n}$");
        if !body.contains(&candidate) {
            return candidate;
        }
        n += 1;
    }
}

fn format_create_append_only_trigger_fn(
    schema: &str,
    function_name: &str,
    message: &str,
) -> String {
    let escaped = message.replace('\'', "''");
    let body = format!("\nBEGIN\n  RAISE EXCEPTION '%', '{escaped}';\nEND;\n");
    let tag = choose_dollar_tag(&body);
    format!(
        "CREATE OR REPLACE FUNCTION {}()\nRETURNS trigger\nLANGUAGE plpgsql\nSET search_path = ''\nAS {tag}{body}{tag}",
        qualify_table(Some(schema), function_name)
    )
}

fn format_create_append_only_trigger(
    schema: &str,
    table: &str,
    name: &str,
    function_name: &str,
) -> String {
    format!(
        "CREATE OR REPLACE TRIGGER {}\n  BEFORE UPDATE OR DELETE ON {}\n  FOR EACH ROW EXECUTE FUNCTION {}()",
        quote_ident(name),
        qualify_table(Some(schema), table),
        qualify_table(Some(schema), function_name)
    )
}

fn format_drop_trigger_sql(schema: &str, table: &str, name: &str, if_exists: bool) -> String {
    let ie = if if_exists { "IF EXISTS " } else { "" };
    format!(
        "DROP TRIGGER {ie}{} ON {}",
        quote_ident(name),
        qualify_table(Some(schema), table)
    )
}

fn format_drop_function_sql(schema: &str, function_name: &str, if_exists: bool) -> String {
    let ie = if if_exists { "IF EXISTS " } else { "" };
    format!(
        "DROP FUNCTION {ie}{}()",
        qualify_table(Some(schema), function_name)
    )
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
