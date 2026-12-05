//! Helper constructors for `PyCompiledDdl` constraint, policy, sequence, and admin statements.

use pgdorm_compiler::DdlStmt;
use pyo3::PyResult;

use crate::ddl::PyCompiledDdl;
use crate::ddl_helpers::parse_grant_scope;
use crate::schema::PyDdlFkSpec;

pub(crate) fn ddl_add_fk(
    schema: String,
    table: String,
    fk: PyDdlFkSpec,
    not_valid: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddForeignKey {
        schema,
        table,
        fk: fk.into(),
        not_valid,
    })
}

pub(crate) fn ddl_add_check(
    schema: String,
    table: String,
    name: String,
    expr_sql: String,
    not_valid: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddCheck {
        schema,
        table,
        name,
        expr_sql,
        not_valid,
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
