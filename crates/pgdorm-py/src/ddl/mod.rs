//! Sealed PyO3 DDL handle (`RustCompiledDdl`) — Python cannot pass raw SQL strings to `execute_ddl`.

pub(crate) mod objects;
mod schema_ops;
pub(crate) mod specs;

use pgdorm_compiler::{compile_create_extension, compile_ddl_checked, DdlStmt};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type Res = PyResult<PyCompiledDdl>;

use crate::query::PyCompiledQuery;
use crate::schema::{PyForeignKeyIrSpec, PyTableIrSpec};
use specs::{
    PyAttachPartitionSpec, PyCreateCollationSpec, PyCreateIndexSpec, PyCreatePolicySpec,
    PyCreateTableSpec, PyDdlColSpec, PyDetachPartitionSpec,
};

#[pyclass(name = "RustCompiledDdl", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledDdl {
    pub(crate) sql: String,
}

impl PyCompiledDdl {
    pub(crate) fn from_checked_stmt(stmt: &DdlStmt) -> PyResult<Self> {
        let sql = compile_ddl_checked(stmt).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self { sql })
    }
}

#[pymethods]
impl PyCompiledDdl {
    #[getter]
    fn sql(&self) -> &str {
        &self.sql
    }

    #[staticmethod]
    #[pyo3(signature = (table_spec, default_schema=None))]
    fn create_table_from_ir(
        table_spec: PyTableIrSpec,
        default_schema: Option<String>,
    ) -> PyResult<Vec<Self>> {
        schema_ops::create_table_from_ir(table_spec, default_schema)
    }

    #[staticmethod]
    fn create_temp_scratch(
        name: String,
        columns: Vec<PyDdlColSpec>,
        checks: Vec<(String, String)>,
    ) -> PyResult<Self> {
        schema_ops::create_temp_scratch(name, columns, checks)
    }

    #[staticmethod]
    fn alter_column_expression(s: String, t: String, c: String, expr_sql: String) -> Res {
        schema_ops::alter_column_expression(s, t, c, expr_sql)
    }

    #[staticmethod]
    fn add_temporal_constraint(
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
    ) -> PyResult<Self> {
        schema_ops::add_temporal_constraint(
            schema,
            table,
            name,
            columns,
            range_column,
            is_primary_key,
        )
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, using, elements, where_sql=None))]
    fn add_exclude(
        schema: String,
        table: String,
        name: String,
        using: String,
        elements: Vec<(String, String)>,
        where_sql: Option<String>,
    ) -> PyResult<Self> {
        schema_ops::add_exclude(schema, table, name, using, elements, where_sql)
    }

    #[staticmethod]
    #[pyo3(signature = (name, template=None))]
    fn create_database(name: String, template: Option<String>) -> PyResult<Self> {
        schema_ops::create_database(name, template)
    }

    #[staticmethod]
    #[pyo3(signature = (name, if_exists=true, force=false))]
    fn drop_database(name: String, if_exists: bool, force: bool) -> PyResult<Self> {
        schema_ops::drop_database(name, if_exists, force)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, if_not_exists=true))]
    fn create_schema(schema: String, if_not_exists: bool) -> PyResult<Self> {
        schema_ops::create_schema(schema, if_not_exists)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, if_exists=true, cascade=false))]
    fn drop_schema(schema: String, if_exists: bool, cascade: bool) -> PyResult<Self> {
        schema_ops::drop_schema(schema, if_exists, cascade)
    }

    #[staticmethod]
    fn create_table(spec: PyCreateTableSpec) -> PyResult<Self> {
        schema_ops::create_table(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, parent, name, for_values=None, is_default=false, if_not_exists=true))]
    fn create_partition(
        schema: Option<String>,
        parent: String,
        name: String,
        for_values: Option<String>,
        is_default: bool,
        if_not_exists: bool,
    ) -> PyResult<Self> {
        schema_ops::create_partition(schema, parent, name, for_values, is_default, if_not_exists)
    }

    #[staticmethod]
    fn attach_partition(spec: PyAttachPartitionSpec) -> PyResult<Self> {
        schema_ops::attach_partition(spec)
    }

    #[staticmethod]
    fn detach_partition(spec: PyDetachPartitionSpec) -> PyResult<Self> {
        schema_ops::detach_partition(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, cascade=false))]
    fn drop_table(schema: Option<String>, table: String, cascade: bool) -> PyResult<Self> {
        schema_ops::drop_table(schema, table, cascade)
    }

    #[staticmethod]
    fn rename_table(schema: String, old_name: String, new_name: String) -> PyResult<Self> {
        schema_ops::rename_table(schema, old_name, new_name)
    }

    #[staticmethod]
    fn add_column(schema: String, table: String, column: PyDdlColSpec) -> PyResult<Self> {
        schema_ops::add_column(schema, table, column)
    }

    #[staticmethod]
    fn drop_column(schema: String, table: String, column: String) -> PyResult<Self> {
        schema_ops::drop_column(schema, table, column)
    }

    #[staticmethod]
    fn rename_column(schema: String, table: String, old_name: String, new_name: String) -> Res {
        schema_ops::rename_column(schema, table, old_name, new_name)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, column, new_type, using_sql=None))]
    fn alter_column_type(
        schema: String,
        table: String,
        column: String,
        new_type: String,
        using_sql: Option<String>,
    ) -> PyResult<Self> {
        schema_ops::alter_column_type(schema, table, column, new_type, using_sql)
    }

    #[staticmethod]
    fn set_column_default(s: String, t: String, c: String, default_sql: String) -> PyResult<Self> {
        schema_ops::set_column_default(s, t, c, default_sql)
    }

    #[staticmethod]
    fn drop_column_default(schema: String, table: String, column: String) -> PyResult<Self> {
        schema_ops::drop_column_default(schema, table, column)
    }

    #[staticmethod]
    fn add_not_null_not_valid(s: String, t: String, c: String, constraint_name: String) -> Res {
        schema_ops::add_not_null_not_valid(s, t, c, constraint_name)
    }

    #[staticmethod]
    fn set_not_null(s: String, t: String, column: String) -> PyResult<Self> {
        schema_ops::set_not_null(s, t, column)
    }

    #[staticmethod]
    fn drop_not_null(s: String, t: String, column: String) -> PyResult<Self> {
        schema_ops::drop_not_null(s, t, column)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, fk, not_valid=false, enforced=true))]
    fn add_foreign_key(
        schema: String,
        table: String,
        fk: PyForeignKeyIrSpec,
        not_valid: bool,
        enforced: bool,
    ) -> PyResult<Self> {
        schema_ops::add_foreign_key(schema, table, fk, not_valid, enforced)
    }

    #[staticmethod]
    #[pyo3(signature = (s, t, n, expr, not_valid=false, enforced=true))]
    fn add_check(
        s: String,
        t: String,
        n: String,
        expr: String,
        not_valid: bool,
        enforced: bool,
    ) -> PyResult<Self> {
        schema_ops::add_check(s, t, n, expr, not_valid, enforced)
    }

    #[staticmethod]
    fn alter_constraint_enforced(
        schema: String,
        table: String,
        name: String,
        enforced: bool,
    ) -> PyResult<Self> {
        schema_ops::alter_constraint_enforced(schema, table, name, enforced)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, columns, nulls_not_distinct=false))]
    fn add_unique(
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        nulls_not_distinct: bool,
    ) -> PyResult<Self> {
        schema_ops::add_unique(schema, table, name, columns, nulls_not_distinct)
    }

    #[staticmethod]
    fn add_unique_using_index(s: String, t: String, name: String, index_name: String) -> Res {
        schema_ops::add_unique_using_index(s, t, name, index_name)
    }

    #[staticmethod]
    fn add_primary_key(schema: String, table: String, name: String, columns: Vec<String>) -> Res {
        schema_ops::add_primary_key(schema, table, name, columns)
    }

    #[staticmethod]
    fn drop_constraint(schema: String, table: String, name: String) -> Res {
        schema_ops::drop_constraint(schema, table, name)
    }

    #[staticmethod]
    fn rename_constraint(s: String, t: String, old_name: String, new_name: String) -> Res {
        schema_ops::rename_constraint(s, t, old_name, new_name)
    }

    #[staticmethod]
    fn rename_index(s: String, old_name: String, new_name: String) -> PyResult<Self> {
        schema_ops::rename_index(s, old_name, new_name)
    }

    #[staticmethod]
    fn validate_constraint(schema: String, table: String, name: String) -> PyResult<Self> {
        schema_ops::validate_constraint(schema, table, name)
    }

    #[staticmethod]
    fn create_index(spec: PyCreateIndexSpec) -> PyResult<Self> {
        objects::create_index(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false))]
    fn drop_index(schema: String, name: String, concurrently: bool) -> PyResult<Self> {
        objects::drop_index(schema, name, concurrently)
    }

    #[staticmethod]
    fn attach_index_partition(
        schema: String,
        parent_index: String,
        child_schema: String,
        child_index: String,
    ) -> PyResult<Self> {
        objects::attach_index_partition(schema, parent_index, child_schema, child_index)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false))]
    fn reindex_index(schema: String, name: String, concurrently: bool) -> PyResult<Self> {
        objects::reindex_index(schema, name, concurrently)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, using_index=None, concurrently=true, analyze=false))]
    fn repack_table(
        schema: String,
        table: String,
        using_index: Option<String>,
        concurrently: bool,
        analyze: bool,
    ) -> PyResult<Self> {
        objects::repack_table(schema, table, using_index, concurrently, analyze)
    }

    #[staticmethod]
    fn create_collation(spec: PyCreateCollationSpec) -> PyResult<Self> {
        objects::create_collation(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_collation(
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    ) -> PyResult<Self> {
        objects::drop_collation(schema, name, if_exists, cascade)
    }

    #[staticmethod]
    fn analyze_table(schema: String, table: String) -> PyResult<Self> {
        objects::analyze_table(schema, table)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, force=false))]
    fn enable_rls(schema: String, table: String, force: bool) -> PyResult<Self> {
        objects::enable_rls(schema, table, force)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, no_force=false))]
    fn disable_rls(schema: String, table: String, no_force: bool) -> PyResult<Self> {
        objects::disable_rls(schema, table, no_force)
    }

    #[staticmethod]
    fn create_policy(spec: PyCreatePolicySpec) -> PyResult<Self> {
        objects::create_policy(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, if_exists=true))]
    fn drop_policy(schema: String, table: String, name: String, if_exists: bool) -> PyResult<Self> {
        objects::drop_policy(schema, table, name, if_exists)
    }

    #[staticmethod]
    fn create_append_only_trigger(
        schema: String,
        table: String,
        name: String,
        function_name: String,
        message: String,
    ) -> PyResult<Vec<Self>> {
        objects::create_append_only_trigger(schema, table, name, function_name, message)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, function_name, if_exists=true))]
    fn drop_append_only_trigger(
        schema: String,
        table: String,
        name: String,
        function_name: String,
        if_exists: bool,
    ) -> PyResult<Vec<Self>> {
        objects::drop_append_only_trigger(schema, table, name, function_name, if_exists)
    }

    #[staticmethod]
    fn create_role(name: String) -> PyResult<Self> {
        objects::create_role(name)
    }

    #[staticmethod]
    fn grant_role(role: String, grantee: String) -> PyResult<Self> {
        objects::grant_role(role, grantee)
    }

    #[staticmethod]
    fn revoke_role(role: String, grantee: String) -> PyResult<Self> {
        objects::revoke_role(role, grantee)
    }

    #[staticmethod]
    fn grant_schema(schema: String, role: String, privileges: Vec<String>) -> PyResult<Self> {
        objects::grant_schema(schema, role, privileges)
    }

    #[staticmethod]
    fn revoke_schema(schema: String, role: String, privileges: Vec<String>) -> PyResult<Self> {
        objects::revoke_schema(schema, role, privileges)
    }

    #[staticmethod]
    fn grant_table(
        schema: String,
        table: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        objects::grant_table(schema, table, role, privileges)
    }

    #[staticmethod]
    fn revoke_table(
        schema: String,
        table: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        objects::revoke_table(schema, table, role, privileges)
    }

    #[staticmethod]
    fn grant_schema_sequences(
        schema: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        objects::grant_schema_sequences(schema, role, privileges)
    }

    #[staticmethod]
    fn revoke_schema_sequences(
        schema: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        objects::revoke_schema_sequences(schema, role, privileges)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, role, object_kind, privileges, revoke=false))]
    fn alter_default_privileges(
        schema: String,
        role: String,
        object_kind: String,
        privileges: Vec<String>,
        revoke: bool,
    ) -> PyResult<Self> {
        objects::alter_default_privileges(schema, role, object_kind, privileges, revoke)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, comment=None))]
    fn comment_on_table(
        schema: Option<String>,
        table: String,
        comment: Option<String>,
    ) -> PyResult<Self> {
        objects::comment_on_table(schema, table, comment)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, column, comment=None))]
    fn comment_on_column(
        schema: Option<String>,
        table: String,
        column: String,
        comment: Option<String>,
    ) -> PyResult<Self> {
        objects::comment_on_column(schema, table, column, comment)
    }

    #[staticmethod]
    fn deallocate_all() -> PyResult<Self> {
        Self::from_checked_stmt(&DdlStmt::DeallocateAll)
    }
}

#[pyfunction]
pub fn create_extension_ddl(name: &str, schema: &str) -> PyCompiledDdl {
    PyCompiledDdl {
        sql: compile_create_extension(name, schema),
    }
}

/// Wrap DDL as an unprepared control query so a whole schema can share one pipeline (one RTT).
#[pyfunction]
pub fn ddl_as_query(ddl: PyCompiledDdl) -> PyCompiledQuery {
    PyCompiledQuery::from_compiled(pgdorm_wire::tx::control_query(ddl.sql))
}
