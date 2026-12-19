//! RBAC role and privilege DDL validation and deterministic PostgreSQL SQL emission.

use pgdorm_ir::{quote_ident, IrError};

use crate::ddl::qualify_table;
use crate::ddl_expr::ddl_err;

use super::DdlStmt;

const SCHEMA_PRIVILEGES: &[&str] = &["USAGE", "CREATE"];
const TABLE_PRIVILEGES: &[&str] = &[
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
    "ALL",
];
const SEQUENCE_PRIVILEGES: &[&str] = &["USAGE", "SELECT", "UPDATE", "ALL"];

#[derive(Clone, Copy)]
enum PrivilegeTarget {
    Schema,
    Table,
    Sequences,
}

impl PrivilegeTarget {
    const fn allowlist(self) -> &'static [&'static str] {
        match self {
            Self::Schema => SCHEMA_PRIVILEGES,
            Self::Table => TABLE_PRIVILEGES,
            Self::Sequences => SEQUENCE_PRIVILEGES,
        }
    }

    const fn label(self) -> &'static str {
        match self {
            Self::Schema => "schema",
            Self::Table => "table",
            Self::Sequences => "sequences",
        }
    }
}

fn validate_ident(raw: &str, label: &str) -> Result<(), IrError> {
    if raw.trim().is_empty() || raw.contains('\0') {
        return Err(ddl_err(format!(
            "RBAC DDL requires a non-empty {label} identifier without NUL bytes"
        )));
    }
    Ok(())
}

fn validate_non_public_role(raw: &str, label: &str) -> Result<(), IrError> {
    validate_ident(raw, label)?;
    if raw.trim().eq_ignore_ascii_case("public") {
        return Err(ddl_err(format!(
            "RBAC DDL {label} cannot be the pseudo-role PUBLIC"
        )));
    }
    Ok(())
}

pub(super) fn format_role_target(role: &str) -> String {
    if role.trim().eq_ignore_ascii_case("public") {
        "PUBLIC".to_owned()
    } else {
        quote_ident(role)
    }
}

fn validate_privileges(privileges: &[String], target: PrivilegeTarget) -> Result<(), IrError> {
    if privileges.is_empty() {
        return Err(ddl_err(format!(
            "{} privilege list must not be empty",
            target.label()
        )));
    }
    let allowed = target.allowlist();
    for raw in privileges {
        let upper = raw.trim().to_ascii_uppercase();
        if !allowed.iter().any(|&p| p == upper) {
            return Err(ddl_err(format!(
                "invalid {} privilege {:?}; expected one of {}",
                target.label(),
                raw,
                allowed.join(", ")
            )));
        }
    }
    Ok(())
}

fn parse_default_object_kind(raw: &str) -> Result<PrivilegeTarget, IrError> {
    match raw.trim().to_ascii_uppercase().as_str() {
        "TABLES" => Ok(PrivilegeTarget::Table),
        "SEQUENCES" => Ok(PrivilegeTarget::Sequences),
        _ => Err(ddl_err(format!(
            "invalid ALTER DEFAULT PRIVILEGES object_kind {raw:?}; expected TABLES or SEQUENCES"
        ))),
    }
}

fn format_privs(privileges: &[String]) -> String {
    let mut out: Vec<String> = Vec::with_capacity(privileges.len());
    for raw in privileges {
        let up = raw.trim().to_ascii_uppercase();
        if !out.contains(&up) {
            out.push(up);
        }
    }
    out.join(", ")
}

fn grant_or_revoke(revoke: bool) -> (&'static str, &'static str) {
    if revoke {
        ("REVOKE", "FROM")
    } else {
        ("GRANT", "TO")
    }
}

/// Validate an RBAC `DdlStmt` against closed PostgreSQL privilege allowlists and identifier rules.
pub fn validate_rbac_ddl(stmt: &DdlStmt) -> Result<(), IrError> {
    match stmt {
        DdlStmt::CreateRole { name } => validate_non_public_role(name, "role"),
        DdlStmt::GrantRole { role, grantee } | DdlStmt::RevokeRole { role, grantee } => {
            validate_non_public_role(role, "role")?;
            validate_non_public_role(grantee, "grantee")
        }
        DdlStmt::GrantSchema {
            schema,
            role,
            privileges,
        }
        | DdlStmt::RevokeSchema {
            schema,
            role,
            privileges,
        } => {
            validate_ident(schema, "schema")?;
            validate_ident(role, "role")?;
            validate_privileges(privileges, PrivilegeTarget::Schema)
        }
        DdlStmt::GrantTable {
            schema,
            table,
            role,
            privileges,
        }
        | DdlStmt::RevokeTable {
            schema,
            table,
            role,
            privileges,
        } => {
            validate_ident(schema, "schema")?;
            validate_ident(table, "table")?;
            validate_ident(role, "role")?;
            validate_privileges(privileges, PrivilegeTarget::Table)
        }
        DdlStmt::GrantSchemaSequences {
            schema,
            role,
            privileges,
        }
        | DdlStmt::RevokeSchemaSequences {
            schema,
            role,
            privileges,
        } => {
            validate_ident(schema, "schema")?;
            validate_ident(role, "role")?;
            validate_privileges(privileges, PrivilegeTarget::Sequences)
        }
        DdlStmt::AlterDefaultPrivileges {
            schema,
            role,
            object_kind,
            privileges,
            ..
        } => {
            validate_ident(schema, "schema")?;
            validate_ident(role, "role")?;
            let target = parse_default_object_kind(object_kind)?;
            validate_privileges(privileges, target)
        }
        _ => Err(ddl_err("statement is not an RBAC DDL variant")),
    }
}

/// Emit canonical PostgreSQL DDL SQL for an RBAC `DdlStmt`.
pub(super) fn format_rbac_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateRole { name } => {
            format!("CREATE ROLE {} NOLOGIN NOBYPASSRLS", quote_ident(name))
        }
        DdlStmt::GrantRole { role, grantee } => {
            format!("GRANT {} TO {}", quote_ident(role), quote_ident(grantee))
        }
        DdlStmt::RevokeRole { role, grantee } => {
            format!("REVOKE {} FROM {}", quote_ident(role), quote_ident(grantee))
        }
        DdlStmt::GrantSchema {
            schema,
            role,
            privileges,
        }
        | DdlStmt::RevokeSchema {
            schema,
            role,
            privileges,
        } => {
            let (verb, prep) = grant_or_revoke(matches!(stmt, DdlStmt::RevokeSchema { .. }));
            format!(
                "{verb} {} ON SCHEMA {} {prep} {}",
                format_privs(privileges),
                quote_ident(schema),
                format_role_target(role)
            )
        }
        DdlStmt::GrantTable {
            schema,
            table,
            role,
            privileges,
        }
        | DdlStmt::RevokeTable {
            schema,
            table,
            role,
            privileges,
        } => {
            let (verb, prep) = grant_or_revoke(matches!(stmt, DdlStmt::RevokeTable { .. }));
            format!(
                "{verb} {} ON TABLE {} {prep} {}",
                format_privs(privileges),
                qualify_table(Some(schema), table),
                format_role_target(role)
            )
        }
        DdlStmt::GrantSchemaSequences {
            schema,
            role,
            privileges,
        }
        | DdlStmt::RevokeSchemaSequences {
            schema,
            role,
            privileges,
        } => {
            let (verb, prep) =
                grant_or_revoke(matches!(stmt, DdlStmt::RevokeSchemaSequences { .. }));
            format!(
                "{verb} {} ON ALL SEQUENCES IN SCHEMA {} {prep} {}",
                format_privs(privileges),
                quote_ident(schema),
                format_role_target(role)
            )
        }
        DdlStmt::AlterDefaultPrivileges {
            schema,
            role,
            object_kind,
            privileges,
            revoke,
        } => {
            let (verb, prep) = grant_or_revoke(*revoke);
            format!(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA {} {verb} {} ON {} {prep} {}",
                quote_ident(schema),
                format_privs(privileges),
                object_kind.trim().to_ascii_uppercase(),
                format_role_target(role)
            )
        }
        _ => unreachable!("non-RBAC variant routed to format_rbac_ddl"),
    }
}

/// Validate and compile an RBAC `DdlStmt` variant into canonical PostgreSQL DDL SQL.
pub fn compile_rbac_ddl(stmt: &DdlStmt) -> Result<String, IrError> {
    validate_rbac_ddl(stmt)?;
    Ok(format_rbac_ddl(stmt))
}
