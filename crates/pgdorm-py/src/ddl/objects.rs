//! DDL builders for indexes, collations, RLS/policies, RBAC grants, maintenance, and comments.

use pgdorm_compiler::DdlStmt;
use pyo3::prelude::*;

use crate::ddl::specs::{
    build_create_collation, build_create_policy, compile_create_index_sql, PyCreateCollationSpec,
    PyCreateIndexSpec, PyCreatePolicySpec,
};
use crate::ddl::PyCompiledDdl;

pub(super) fn create_index(spec: PyCreateIndexSpec) -> PyResult<PyCompiledDdl> {
    Ok(PyCompiledDdl {
        sql: compile_create_index_sql(spec)?,
    })
}

pub(super) fn drop_index(schema: String, name: String, concurrently: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropIndex {
        schema,
        name,
        concurrently,
    })
}

pub(super) fn reindex_index(schema: String, name: String, concurrently: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::ReindexIndex {
        schema,
        name,
        concurrently,
    })
}

pub(super) fn repack_table(
    schema: String,
    table: String,
    using_index: Option<String>,
    concurrently: bool,
    analyze: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RepackTable {
        schema,
        table,
        using_index,
        concurrently,
        analyze,
    })
}

pub(super) fn create_collation(spec: PyCreateCollationSpec) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&build_create_collation(spec))
}

pub(super) fn drop_collation(
    schema: String,
    name: String,
    if_exists: bool,
    cascade: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropCollation {
        schema,
        name,
        if_exists,
        cascade,
    })
}

pub(super) fn analyze_table(schema: String, table: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AnalyzeTable { schema, table })
}

pub(super) fn enable_rls(schema: String, table: String, force: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::EnableRls {
        schema,
        table,
        force,
    })
}

pub(super) fn disable_rls(schema: String, table: String, no_force: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DisableRls {
        schema,
        table,
        no_force,
    })
}

pub(super) fn create_policy(spec: PyCreatePolicySpec) -> PyResult<PyCompiledDdl> {
    Ok(PyCompiledDdl::from_stmt(&build_create_policy(spec)?))
}

pub(super) fn drop_policy(
    schema: String,
    table: String,
    name: String,
    if_exists: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropPolicy {
        schema,
        table,
        name,
        if_exists,
    })
}

pub(super) fn create_append_only_trigger(
    schema: String,
    table: String,
    name: String,
    function_name: String,
    message: String,
) -> PyResult<Vec<PyCompiledDdl>> {
    let fn_ddl = PyCompiledDdl::from_checked_stmt(&DdlStmt::CreateAppendOnlyTriggerFn {
        schema: schema.clone(),
        function_name: function_name.clone(),
        message,
    })?;
    let trig_ddl = PyCompiledDdl::from_checked_stmt(&DdlStmt::CreateAppendOnlyTrigger {
        schema,
        table,
        name,
        function_name,
    })?;
    Ok(vec![fn_ddl, trig_ddl])
}

pub(super) fn drop_append_only_trigger(
    schema: String,
    table: String,
    name: String,
    function_name: String,
    if_exists: bool,
) -> PyResult<Vec<PyCompiledDdl>> {
    let trig_ddl = PyCompiledDdl::from_checked_stmt(&DdlStmt::DropTrigger {
        schema: schema.clone(),
        table,
        name,
        if_exists,
    })?;
    let fn_ddl = PyCompiledDdl::from_checked_stmt(&DdlStmt::DropFunction {
        schema,
        function_name,
        if_exists,
    })?;
    Ok(vec![trig_ddl, fn_ddl])
}

pub(super) fn create_role(name: String) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::CreateRole { name })
}

pub(super) fn grant_role(role: String, grantee: String) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::GrantRole { role, grantee })
}

pub(super) fn revoke_role(role: String, grantee: String) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::RevokeRole { role, grantee })
}

pub(super) fn grant_schema(
    schema: String,
    role: String,
    privileges: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::GrantSchema {
        schema,
        role,
        privileges,
    })
}

pub(super) fn revoke_schema(
    schema: String,
    role: String,
    privileges: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::RevokeSchema {
        schema,
        role,
        privileges,
    })
}

pub(super) fn grant_table(
    schema: String,
    table: String,
    role: String,
    privileges: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::GrantTable {
        schema,
        table,
        role,
        privileges,
    })
}

pub(super) fn revoke_table(
    schema: String,
    table: String,
    role: String,
    privileges: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::RevokeTable {
        schema,
        table,
        role,
        privileges,
    })
}

pub(super) fn grant_schema_sequences(
    schema: String,
    role: String,
    privileges: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::GrantSchemaSequences {
        schema,
        role,
        privileges,
    })
}

pub(super) fn revoke_schema_sequences(
    schema: String,
    role: String,
    privileges: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::RevokeSchemaSequences {
        schema,
        role,
        privileges,
    })
}

pub(super) fn alter_default_privileges(
    schema: String,
    role: String,
    object_kind: String,
    privileges: Vec<String>,
    revoke: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_rbac_stmt(&DdlStmt::AlterDefaultPrivileges {
        schema,
        role,
        object_kind,
        privileges,
        revoke,
    })
}

pub(super) fn comment_on_table(
    schema: Option<String>,
    table: String,
    comment: Option<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::CommentOnTable {
        schema,
        table,
        comment,
    })
}

pub(super) fn comment_on_column(
    schema: Option<String>,
    table: String,
    column: String,
    comment: Option<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::CommentOnColumn {
        schema,
        table,
        column,
        comment,
    })
}
