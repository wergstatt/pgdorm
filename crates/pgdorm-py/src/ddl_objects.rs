//! Helper constructors for `PyCompiledDdl` constraint, policy, sequence, and admin statements.

use pgdorm_compiler::ddl_ops::CommentTarget;
use pgdorm_compiler::DdlStmt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub(crate) fn ddl_create_schema(schema: String, if_not_exists: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreateSchema {
        schema,
        if_not_exists,
    })
}

pub(crate) fn ddl_drop_table(
    schema: Option<String>,
    table: String,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropTable {
        schema,
        table,
        cascade,
    })
}

pub(crate) fn ddl_set_table_persistence(
    schema: String,
    table: String,
    unlogged: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetTablePersistence {
        schema,
        table,
        unlogged,
    })
}

pub(crate) fn ddl_set_comment(
    kind: &str,
    schema: String,
    table: Option<String>,
    column: Option<String>,
    comment: Option<String>,
) -> PyResult<PyCompiledDdl> {
    let target = match kind {
        "schema" => CommentTarget::Schema { schema },
        "table" => CommentTarget::Table {
            schema,
            table: table.ok_or_else(|| PyValueError::new_err("table name required"))?,
        },
        "column" => CommentTarget::Column {
            schema,
            table: table.ok_or_else(|| PyValueError::new_err("table name required"))?,
            column: column.ok_or_else(|| PyValueError::new_err("column name required"))?,
        },
        "view" => CommentTarget::View {
            schema,
            view: table.ok_or_else(|| PyValueError::new_err("view name required"))?,
        },
        "materialized_view" => CommentTarget::MaterializedView {
            schema,
            view: table.ok_or_else(|| PyValueError::new_err("materialized view name required"))?,
        },
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown comment target: {other}"
            )))
        }
    };
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::SetComment {
        target,
        comment,
    }))
}

use crate::ddl::PyCompiledDdl;
use crate::ddl_helpers::{parse_grant_scope, PyDdlFkSpec};

pub(crate) fn ddl_add_fk(
    schema: String,
    table: String,
    fk: PyDdlFkSpec,
    not_valid: bool,
    enforced: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddForeignKey {
        schema,
        table,
        fk: fk.into(),
        not_valid,
        enforced,
    })
}

pub(crate) fn ddl_add_check(
    schema: String,
    table: String,
    name: String,
    expr_sql: String,
    not_valid: bool,
    enforced: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddCheck {
        schema,
        table,
        name,
        expr_sql,
        not_valid,
        enforced,
    })
}

pub(crate) fn ddl_alter_constraint_enforced(
    schema: String,
    table: String,
    name: String,
    enforced: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AlterConstraintEnforced {
        schema,
        table,
        name,
        enforced,
    })
}

pub(crate) fn ddl_add_unique(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    nulls_not_distinct: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddUnique {
        schema,
        table,
        name,
        columns,
        nulls_not_distinct,
    })
}

pub(crate) fn ddl_add_unique_using_index(
    schema: String,
    table: String,
    name: String,
    index_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddUniqueUsingIndex {
        schema,
        table,
        name,
        index_name,
    })
}

pub(crate) fn ddl_add_primary_key(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddPrimaryKey {
        schema,
        table,
        name,
        columns,
    })
}

pub(crate) fn ddl_rename_constraint(
    schema: String,
    table: String,
    old_name: String,
    new_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RenameConstraint {
        schema,
        table,
        old_name,
        new_name,
    })
}

pub(crate) fn ddl_rename_index(
    schema: String,
    old_name: String,
    new_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RenameIndex {
        schema,
        old_name,
        new_name,
    })
}

pub(crate) fn ddl_restart_identity(
    schema: String,
    table: String,
    column: String,
    start_with: i64,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RestartIdentity {
        schema,
        table,
        column,
        start_with,
    })
}

pub(crate) fn ddl_create_policy(
    schema: String,
    table: String,
    name: String,
    using_sql: String,
    with_check_sql: Option<String>,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreatePolicy {
        schema,
        table,
        name,
        using_sql,
        with_check_sql,
    })
}

pub(crate) fn ddl_grant_schema(
    schema: String,
    role: String,
    scope: &str,
) -> PyResult<PyCompiledDdl> {
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::GrantSchema {
        schema,
        role,
        scope: parse_grant_scope(scope)?,
    }))
}

pub(crate) fn ddl_create_sequence(
    schema: String,
    name: String,
    data_type: &str,
    if_not_exists: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreateSequence {
        schema,
        name,
        data_type: data_type.to_owned(),
        if_not_exists,
    })
}

pub(crate) fn ddl_alter_sequence_owned_by(
    schema: String,
    name: String,
    table_schema: String,
    table: String,
    column: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AlterSequenceOwnedBy {
        schema,
        name,
        table_schema,
        table,
        column,
    })
}

pub(crate) fn ddl_drop_sequence(schema: String, name: String, if_exists: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropSequence {
        schema,
        name,
        if_exists,
    })
}

pub(crate) fn ddl_drop_constraint(schema: String, table: String, name: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropConstraint {
        schema,
        table,
        name,
    })
}

pub(crate) fn ddl_validate_constraint(
    schema: String,
    table: String,
    name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::ValidateConstraint {
        schema,
        table,
        name,
    })
}

pub(crate) fn ddl_drop_index(schema: String, name: String, concurrently: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropIndex {
        schema,
        name,
        concurrently,
    })
}

pub(crate) fn ddl_enable_rls(schema: String, table: String, force: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::EnableRls {
        schema,
        table,
        force,
    })
}

pub(crate) fn ddl_drop_schema(schema: String, if_exists: bool, cascade: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropSchema {
        schema,
        if_exists,
        cascade,
    })
}

pub(crate) fn ddl_alter_column_expr(
    schema: String,
    table: String,
    column: String,
    expr_sql: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AlterColumnExpression {
        schema,
        table,
        column,
        expr_sql,
    })
}

pub(crate) fn ddl_set_col_default(
    schema: String,
    table: String,
    column: String,
    default_sql: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetColumnDefault {
        schema,
        table,
        column,
        default_sql,
    })
}

pub(crate) fn ddl_drop_col_default(schema: String, table: String, column: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropColumnDefault {
        schema,
        table,
        column,
    })
}

pub(crate) fn ddl_add_not_null_nv(
    schema: String,
    table: String,
    column: String,
    constraint_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddNotNullNotValid {
        schema,
        table,
        column,
        constraint_name,
    })
}

pub(crate) fn ddl_set_not_null(schema: String, table: String, column: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetNotNull {
        schema,
        table,
        column,
    })
}

pub(crate) fn ddl_drop_not_null(schema: String, table: String, column: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropNotNull {
        schema,
        table,
        column,
    })
}
