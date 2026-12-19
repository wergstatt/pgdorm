//! Sealed PyO3 DDL handle (`RustCompiledDdl`) — Python cannot pass raw SQL strings to `execute_ddl`.

pub(crate) mod specs;

use pgdorm_compiler::{
    compile_create_extension, compile_ddl, compile_ddl_checked, compile_rbac_ddl, DdlStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::query::PyCompiledQuery;
use crate::schema::{parse_exclude_constraint, PyExcludeIrSpec, PyForeignKeyIrSpec, PyTableIrSpec};
use specs::*;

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

    pub(crate) fn from_rbac_stmt(stmt: &DdlStmt) -> PyResult<Self> {
        let sql = compile_rbac_ddl(stmt).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self { sql })
    }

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
        let table = crate::schema::parse_table_def(table_spec)?;
        Ok(
            pgdorm_compiler::compile_create_table(&table, default_schema.as_deref())
                .into_iter()
                .map(|sql| Self { sql })
                .collect(),
        )
    }

    #[staticmethod]
    fn create_temp_scratch(
        name: String,
        columns: Vec<PyDdlColSpec>,
        checks: Vec<(String, String)>,
    ) -> Self {
        Self::from_stmt(&DdlStmt::CreateTempScratch {
            name,
            columns: columns.into_iter().map(Into::into).collect(),
            checks,
        })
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
    fn add_temporal_constraint(
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AddTemporalConstraint {
            schema,
            table,
            name,
            columns,
            range_column,
            is_primary_key,
        })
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
        let exclude = parse_exclude_constraint(PyExcludeIrSpec {
            name,
            using,
            elements,
            where_sql,
        })?;
        Ok(Self::from_stmt(&DdlStmt::AddExclude {
            schema,
            table,
            exclude,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (name, template=None))]
    fn create_database(name: String, template: Option<String>) -> Self {
        Self::from_stmt(&DdlStmt::CreateDatabase { name, template })
    }

    #[staticmethod]
    #[pyo3(signature = (name, if_exists=true, force=false))]
    fn drop_database(name: String, if_exists: bool, force: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropDatabase {
            name,
            if_exists,
            force,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, if_not_exists=true))]
    fn create_schema(schema: String, if_not_exists: bool) -> Self {
        Self::from_stmt(&DdlStmt::CreateSchema {
            schema,
            if_not_exists,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, if_exists=true, cascade=false))]
    fn drop_schema(schema: String, if_exists: bool, cascade: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropSchema {
            schema,
            if_exists,
            cascade,
        })
    }

    #[staticmethod]
    fn create_table(spec: PyCreateTableSpec) -> PyResult<Self> {
        Self::from_checked_stmt(&build_create_table(spec)?)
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
        build_create_partition(schema, parent, name, for_values, is_default, if_not_exists)
            .map(|s| Self::from_stmt(&s))
    }

    #[staticmethod]
    fn attach_partition(spec: PyAttachPartitionSpec) -> PyResult<Self> {
        build_attach_partition(spec).map(|s| Self::from_stmt(&s))
    }

    #[staticmethod]
    fn detach_partition(spec: PyDetachPartitionSpec) -> PyResult<Self> {
        build_detach_partition(spec).map(|s| Self::from_stmt(&s))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, cascade=false))]
    fn drop_table(schema: Option<String>, table: String, cascade: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropTable {
            schema,
            table,
            cascade,
        })
    }

    #[staticmethod]
    fn rename_table(schema: String, old_name: String, new_name: String) -> Self {
        Self::from_stmt(&DdlStmt::RenameTable {
            schema,
            old_name,
            new_name,
        })
    }

    #[staticmethod]
    fn add_column(schema: String, table: String, column: PyDdlColSpec) -> PyResult<Self> {
        Self::from_checked_stmt(&DdlStmt::AddColumn {
            schema,
            table,
            column: column.into(),
        })
    }

    #[staticmethod]
    fn drop_column(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::DropColumn {
            schema,
            table,
            column,
        })
    }

    #[staticmethod]
    fn rename_column(schema: String, table: String, old_name: String, new_name: String) -> Self {
        Self::from_stmt(&DdlStmt::RenameColumn {
            schema,
            table,
            old_name,
            new_name,
        })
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
        Self::from_stmt(&DdlStmt::AlterColumnType {
            schema,
            table,
            column,
            new_type,
            using_sql,
        })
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
    #[pyo3(signature = (schema, table, fk, not_valid=false, enforced=true))]
    fn add_foreign_key(
        schema: String,
        table: String,
        fk: PyForeignKeyIrSpec,
        not_valid: bool,
        enforced: bool,
    ) -> PyResult<Self> {
        Ok(Self::from_stmt(&DdlStmt::AddForeignKey {
            schema,
            table,
            fk: fk.try_into()?,
            not_valid,
            enforced,
        }))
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
    ) -> Self {
        Self::from_stmt(&DdlStmt::AddCheck {
            schema: s,
            table: t,
            name: n,
            expr_sql: expr,
            not_valid,
            enforced,
        })
    }

    #[staticmethod]
    fn alter_constraint_enforced(
        schema: String,
        table: String,
        name: String,
        enforced: bool,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AlterConstraintEnforced {
            schema,
            table,
            name,
            enforced,
        })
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
        Self::from_stmt(&DdlStmt::AddUnique {
            schema,
            table,
            name,
            columns,
            nulls_not_distinct,
        })
    }

    #[staticmethod]
    fn add_unique_using_index(s: String, t: String, name: String, index_name: String) -> Self {
        Self::from_stmt(&DdlStmt::AddUniqueUsingIndex {
            schema: s,
            table: t,
            name,
            index_name,
        })
    }

    #[staticmethod]
    fn add_primary_key(schema: String, table: String, name: String, columns: Vec<String>) -> Self {
        Self::from_stmt(&DdlStmt::AddPrimaryKey {
            schema,
            table,
            name,
            columns,
        })
    }

    #[staticmethod]
    fn drop_constraint(schema: String, table: String, name: String) -> Self {
        Self::from_stmt(&DdlStmt::DropConstraint {
            schema,
            table,
            name,
        })
    }

    #[staticmethod]
    fn rename_constraint(s: String, t: String, old_name: String, new_name: String) -> Self {
        Self::from_stmt(&DdlStmt::RenameConstraint {
            schema: s,
            table: t,
            old_name,
            new_name,
        })
    }

    #[staticmethod]
    fn rename_index(s: String, old_name: String, new_name: String) -> Self {
        Self::from_stmt(&DdlStmt::RenameIndex {
            schema: s,
            old_name,
            new_name,
        })
    }

    #[staticmethod]
    fn validate_constraint(schema: String, table: String, name: String) -> Self {
        Self::from_stmt(&DdlStmt::ValidateConstraint {
            schema,
            table,
            name,
        })
    }

    #[staticmethod]
    fn create_index(spec: PyCreateIndexSpec) -> PyResult<Self> {
        Ok(Self {
            sql: compile_create_index_sql(spec)?,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false))]
    fn drop_index(schema: String, name: String, concurrently: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropIndex {
            schema,
            name,
            concurrently,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false))]
    fn reindex_index(schema: String, name: String, concurrently: bool) -> Self {
        Self::from_stmt(&DdlStmt::ReindexIndex {
            schema,
            name,
            concurrently,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, using_index=None, concurrently=true, analyze=false))]
    fn repack_table(
        schema: String,
        table: String,
        using_index: Option<String>,
        concurrently: bool,
        analyze: bool,
    ) -> Self {
        Self::from_stmt(&DdlStmt::RepackTable {
            schema,
            table,
            using_index,
            concurrently,
            analyze,
        })
    }

    #[staticmethod]
    fn create_collation(spec: PyCreateCollationSpec) -> PyResult<Self> {
        Self::from_checked_stmt(&build_create_collation(spec))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_collation(
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    ) -> PyResult<Self> {
        Self::from_checked_stmt(&DdlStmt::DropCollation {
            schema,
            name,
            if_exists,
            cascade,
        })
    }

    #[staticmethod]
    fn analyze_table(schema: String, table: String) -> Self {
        Self::from_stmt(&DdlStmt::AnalyzeTable { schema, table })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, force=false))]
    fn enable_rls(schema: String, table: String, force: bool) -> Self {
        Self::from_stmt(&DdlStmt::EnableRls {
            schema,
            table,
            force,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, no_force=false))]
    fn disable_rls(schema: String, table: String, no_force: bool) -> Self {
        Self::from_stmt(&DdlStmt::DisableRls {
            schema,
            table,
            no_force,
        })
    }

    #[staticmethod]
    fn create_policy(spec: PyCreatePolicySpec) -> PyResult<Self> {
        Ok(Self::from_stmt(&build_create_policy(spec)?))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, if_exists=true))]
    fn drop_policy(schema: String, table: String, name: String, if_exists: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropPolicy {
            schema,
            table,
            name,
            if_exists,
        })
    }

    #[staticmethod]
    fn create_role(name: String) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::CreateRole { name })
    }

    #[staticmethod]
    fn grant_role(role: String, grantee: String) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::GrantRole { role, grantee })
    }

    #[staticmethod]
    fn revoke_role(role: String, grantee: String) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::RevokeRole { role, grantee })
    }

    #[staticmethod]
    fn grant_schema(schema: String, role: String, privileges: Vec<String>) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::GrantSchema {
            schema,
            role,
            privileges,
        })
    }

    #[staticmethod]
    fn revoke_schema(schema: String, role: String, privileges: Vec<String>) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::RevokeSchema {
            schema,
            role,
            privileges,
        })
    }

    #[staticmethod]
    fn grant_table(
        schema: String,
        table: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::GrantTable {
            schema,
            table,
            role,
            privileges,
        })
    }

    #[staticmethod]
    fn revoke_table(
        schema: String,
        table: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::RevokeTable {
            schema,
            table,
            role,
            privileges,
        })
    }

    #[staticmethod]
    fn grant_schema_sequences(
        schema: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::GrantSchemaSequences {
            schema,
            role,
            privileges,
        })
    }

    #[staticmethod]
    fn revoke_schema_sequences(
        schema: String,
        role: String,
        privileges: Vec<String>,
    ) -> PyResult<Self> {
        Self::from_rbac_stmt(&DdlStmt::RevokeSchemaSequences {
            schema,
            role,
            privileges,
        })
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
        Self::from_rbac_stmt(&DdlStmt::AlterDefaultPrivileges {
            schema,
            role,
            object_kind,
            privileges,
            revoke,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, comment=None))]
    fn comment_on_table(
        schema: Option<String>,
        table: String,
        comment: Option<String>,
    ) -> PyResult<Self> {
        Self::from_checked_stmt(&DdlStmt::CommentOnTable {
            schema,
            table,
            comment,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, column, comment=None))]
    fn comment_on_column(
        schema: Option<String>,
        table: String,
        column: String,
        comment: Option<String>,
    ) -> PyResult<Self> {
        Self::from_checked_stmt(&DdlStmt::CommentOnColumn {
            schema,
            table,
            column,
            comment,
        })
    }

    #[staticmethod]
    fn deallocate_all() -> Self {
        Self::from_stmt(&DdlStmt::DeallocateAll)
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
