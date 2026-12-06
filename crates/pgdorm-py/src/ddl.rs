//! Sealed PyO3 DDL handle (`RustCompiledDdl`) — Python cannot pass raw SQL strings to `execute_ddl`.

use pgdorm_compiler::{compile_create_table, compile_ddl, DdlStmt};
use pyo3::prelude::*;

use crate::ddl_helpers::*;
use crate::ddl_objects::*;
use crate::schema::{parse_table_def, PyCreateTableSpec, PyDdlColSpec, PyDdlFkSpec, PyTableIrSpec};

#[pyclass(name = "RustCompiledDdl", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledDdl {
    pub(crate) sql: String,
}

impl PyCompiledDdl {
    pub(crate) fn from_stmt(stmt: &DdlStmt) -> Self {
        Self {
            sql: compile_ddl(stmt),
        }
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
        let table = parse_table_def(table_spec)?;
        Ok(compile_create_table(&table, default_schema.as_deref())
            .into_iter()
            .map(|sql| Self { sql })
            .collect())
    }

    #[staticmethod]
    fn create_temp_scratch(
        name: String,
        columns: Vec<PyDdlColSpec>,
        checks: Vec<(String, String)>,
    ) -> Self {
        Self::from_stmt(&build_temp_scratch(name, columns, checks))
    }

    #[staticmethod]
    fn alter_column_expression(s: String, t: String, c: String, expr_sql: String) -> Self {
        Self::from_stmt(&DdlStmt::AlterColumnExpression {
            schema: s,
            table: t,
            column: c,
            expr_sql,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, column, seq_options=None))]
    fn add_column_identity(
        schema: String,
        table: String,
        column: String,
        seq_options: Option<PyIdentitySeqOptionsTuple>,
    ) -> Self {
        Self::from_stmt(&build_col_identity(
            schema,
            table,
            column,
            true,
            seq_options,
        ))
    }

    #[staticmethod]
    fn drop_column_identity(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&build_col_identity(schema, table, column, false, None))
    }

    #[staticmethod]
    fn add_temporal_constraint(
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
    ) -> Self {
        Self::from_stmt(&build_temporal_constraint(
            schema,
            table,
            name,
            columns,
            range_column,
            is_primary_key,
        ))
    }

    #[staticmethod]
    #[pyo3(signature = (name, template=None))]
    fn create_database(name: String, template: Option<String>) -> Self {
        Self::from_stmt(&build_create_database(name, template))
    }

    #[staticmethod]
    #[pyo3(signature = (name, if_exists=true, force=false))]
    fn drop_database(name: String, if_exists: bool, force: bool) -> Self {
        Self::from_stmt(&build_drop_database(name, if_exists, force))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, if_not_exists=true))]
    fn create_schema(schema: String, if_not_exists: bool) -> Self {
        ddl_create_schema(schema, if_not_exists)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, if_exists=true, cascade=false))]
    fn drop_schema(schema: String, if_exists: bool, cascade: bool) -> Self {
        ddl_drop_schema(schema, if_exists, cascade)
    }

    #[staticmethod]
    fn create_table(spec: PyCreateTableSpec) -> Self {
        Self::from_stmt(&build_create_table(spec))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, parent, name, for_values=None, is_default=false))]
    fn create_partition(
        schema: Option<String>,
        parent: String,
        name: String,
        for_values: Option<String>,
        is_default: bool,
    ) -> PyResult<Self> {
        Ok(Self::from_stmt(&build_create_partition(
            schema, parent, name, for_values, is_default,
        )?))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, cascade=false))]
    fn drop_table(schema: Option<String>, table: String, cascade: bool) -> Self {
        ddl_drop_table(schema, table, cascade)
    }

    #[staticmethod]
    fn rename_table(schema: String, old_name: String, new_name: String) -> Self {
        Self::from_stmt(&build_rename_table(schema, old_name, new_name))
    }

    #[staticmethod]
    fn add_column(schema: String, table: String, column: PyDdlColSpec) -> Self {
        Self::from_stmt(&build_add_column(schema, table, column))
    }

    #[staticmethod]
    fn drop_column(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&build_drop_column(schema, table, column))
    }

    #[staticmethod]
    fn rename_column(schema: String, table: String, old_name: String, new_name: String) -> Self {
        Self::from_stmt(&build_rename_column(schema, table, old_name, new_name))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, column, new_type, using_sql=None))]
    fn alter_column_type(
        schema: String,
        table: String,
        column: String,
        new_type: String,
        using_sql: Option<String>,
    ) -> Self {
        Self::from_stmt(&build_alter_column_type(
            schema, table, column, new_type, using_sql,
        ))
    }

    #[staticmethod]
    fn set_column_default(s: String, t: String, c: String, default_sql: String) -> Self {
        Self::from_stmt(&DdlStmt::SetColumnDefault {
            schema: s,
            table: t,
            column: c,
            default_sql,
        })
    }

    #[staticmethod]
    fn drop_column_default(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::DropColumnDefault {
            schema,
            table,
            column,
        })
    }

    #[staticmethod]
    fn add_not_null_not_valid(s: String, t: String, c: String, constraint_name: String) -> Self {
        Self::from_stmt(&DdlStmt::AddNotNullNotValid {
            schema: s,
            table: t,
            column: c,
            constraint_name,
        })
    }

    #[staticmethod]
    fn set_not_null(s: String, t: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::SetNotNull {
            schema: s,
            table: t,
            column,
        })
    }

    #[staticmethod]
    fn drop_not_null(s: String, t: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::DropNotNull {
            schema: s,
            table: t,
            column,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, fk, not_valid=false))]
    fn add_foreign_key(schema: String, table: String, fk: PyDdlFkSpec, not_valid: bool) -> Self {
        ddl_add_fk(schema, table, fk, not_valid)
    }

    #[staticmethod]
    #[pyo3(signature = (s, t, n, expr, not_valid=false))]
    fn add_check(s: String, t: String, n: String, expr: String, not_valid: bool) -> Self {
        ddl_add_check(s, t, n, expr, not_valid)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, columns, nulls_not_distinct=false))]
    fn add_unique(
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        nulls_not_distinct: bool,
    ) -> Self {
        ddl_add_unique(schema, table, name, columns, nulls_not_distinct)
    }

    #[staticmethod]
    fn add_unique_using_index(s: String, t: String, name: String, index_name: String) -> Self {
        ddl_add_unique_using_index(s, t, name, index_name)
    }

    #[staticmethod]
    fn add_primary_key(schema: String, table: String, name: String, columns: Vec<String>) -> Self {
        ddl_add_primary_key(schema, table, name, columns)
    }

    #[staticmethod]
    fn restart_identity(schema: String, table: String, column: String, start_with: i64) -> Self {
        ddl_restart_identity(schema, table, column, start_with)
    }

    #[staticmethod]
    fn drop_constraint(schema: String, table: String, name: String) -> Self {
        ddl_drop_constraint(schema, table, name)
    }

    #[staticmethod]
    fn rename_constraint(s: String, t: String, old_name: String, new_name: String) -> Self {
        crate::ddl_objects::ddl_rename_constraint(s, t, old_name, new_name)
    }

    #[staticmethod]
    fn rename_index(s: String, old_name: String, new_name: String) -> Self {
        crate::ddl_objects::ddl_rename_index(s, old_name, new_name)
    }

    #[staticmethod]
    fn validate_constraint(schema: String, table: String, name: String) -> Self {
        ddl_validate_constraint(schema, table, name)
    }

    #[staticmethod]
    fn create_index(spec: PyCreateIndexSpec) -> Self {
        Self {
            sql: compile_create_index_sql(spec),
        }
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false))]
    fn drop_index(schema: String, name: String, concurrently: bool) -> Self {
        ddl_drop_index(schema, name, concurrently)
    }

    #[staticmethod]
    fn analyze_table(schema: String, table: String) -> Self {
        Self::from_stmt(&DdlStmt::AnalyzeTable { schema, table })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, force=false))]
    fn enable_rls(schema: String, table: String, force: bool) -> Self {
        ddl_enable_rls(schema, table, force)
    }

    #[staticmethod]
    #[pyo3(signature = (s, t, n, using_sql, with_check_sql=None))]
    fn create_policy(
        s: String,
        t: String,
        n: String,
        using_sql: String,
        with_check_sql: Option<String>,
    ) -> Self {
        ddl_create_policy(s, t, n, using_sql, with_check_sql)
    }

    #[staticmethod]
    fn grant_schema(schema: String, role: String, scope: &str) -> PyResult<Self> {
        ddl_grant_schema(schema, role, scope)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, data_type="bigint", if_not_exists=true))]
    fn create_sequence(schema: String, name: String, data_type: &str, if_not_exists: bool) -> Self {
        ddl_create_sequence(schema, name, data_type, if_not_exists)
    }

    #[staticmethod]
    fn alter_sequence_owned_by(s: String, n: String, ts: String, t: String, c: String) -> Self {
        ddl_alter_sequence_owned_by(s, n, ts, t, c)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true))]
    fn drop_sequence(schema: String, name: String, if_exists: bool) -> Self {
        ddl_drop_sequence(schema, name, if_exists)
    }

    #[staticmethod]
    fn set_table_persistence(s: String, t: String, unlogged: bool) -> Self {
        crate::ddl_objects::ddl_set_table_persistence(s, t, unlogged)
    }

    #[staticmethod]
    #[pyo3(signature = (kind, s, t=None, col=None, comment=None))]
    fn set_comment(
        kind: &str,
        s: String,
        t: Option<String>,
        col: Option<String>,
        comment: Option<String>,
    ) -> PyResult<Self> {
        crate::ddl_objects::ddl_set_comment(kind, s, t, col, comment)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, query_sql, or_replace=true))]
    fn create_view(schema: String, name: String, query_sql: String, or_replace: bool) -> Self {
        crate::ddl_view::ddl_create_view(schema, name, query_sql, or_replace)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_view(schema: String, name: String, if_exists: bool, cascade: bool) -> Self {
        crate::ddl_view::ddl_drop_view(schema, name, if_exists, cascade)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, query_sql, with_data=true, if_not_exists=false))]
    fn create_materialized_view(
        schema: String,
        name: String,
        query_sql: String,
        with_data: bool,
        if_not_exists: bool,
    ) -> Self {
        crate::ddl_view::ddl_create_matview(schema, name, query_sql, with_data, if_not_exists)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false, with_data=true))]
    fn refresh_materialized_view(
        schema: String,
        name: String,
        concurrently: bool,
        with_data: bool,
    ) -> Self {
        crate::ddl_view::ddl_refresh_matview(schema, name, concurrently, with_data)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_materialized_view(
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    ) -> Self {
        crate::ddl_view::ddl_drop_matview(schema, name, if_exists, cascade)
    }

    #[staticmethod]
    fn create_function(spec: PyCreateFunctionSpec) -> PyResult<Self> {
        ddl_create_function(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, arg_types, if_exists=true, cascade=false))]
    fn drop_function(
        schema: String,
        name: String,
        arg_types: Vec<String>,
        if_exists: bool,
        cascade: bool,
    ) -> Self {
        ddl_drop_function(schema, name, arg_types, if_exists, cascade)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, arg_types, comment=None))]
    fn set_function_comment(
        schema: String,
        name: String,
        arg_types: Vec<String>,
        comment: Option<String>,
    ) -> Self {
        ddl_set_function_comment(schema, name, arg_types, comment)
    }

    #[staticmethod]
    fn legacy_routine(sql: String) -> PyResult<Self> {
        ddl_legacy_routine(sql)
    }

    #[staticmethod]
    fn deallocate_all() -> Self {
        Self::from_stmt(&DdlStmt::DeallocateAll)
    }

    #[staticmethod]
    fn create_trigger_function(
        spec: crate::ddl_trigger::PyCreateTriggerFunctionSpec,
    ) -> PyResult<Self> {
        crate::ddl_trigger::ddl_create_trigger_function(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_trigger_function(schema: String, name: String, if_exists: bool, cascade: bool) -> Self {
        crate::ddl_trigger::ddl_drop_trigger_function(schema, name, if_exists, cascade)
    }

    #[staticmethod]
    fn create_trigger(spec: crate::ddl_trigger::PyCreateTriggerSpec) -> PyResult<Self> {
        crate::ddl_trigger::ddl_create_trigger(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, if_exists=true, cascade=false))]
    fn drop_trigger(
        schema: String,
        table: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    ) -> Self {
        crate::ddl_trigger::ddl_drop_trigger(schema, table, name, if_exists, cascade)
    }
}
