//! Sealed PyO3 DDL handle (`RustCompiledDdl`) — Python cannot pass raw SQL strings to `execute_ddl`.

mod objects;
pub(crate) mod specs;

use pgdorm_compiler::{
    compile_create_extension, compile_ddl,
    ddl_ops::{CommentTarget, SequenceDataType},
    CompileError, DdlStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::query::PyCompiledQuery;
use crate::schema::PyTableIrSpec;
use objects::*;
use specs::*;

#[pyclass(name = "RustCompiledDdl", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledDdl {
    pub(crate) sql: String,
    pub(crate) requires_pg19: bool,
}

impl PyCompiledDdl {
    pub(crate) fn from_stmt(stmt: &DdlStmt) -> Self {
        Self {
            sql: compile_ddl(stmt),
            requires_pg19: matches!(stmt, DdlStmt::RepackTable { .. }),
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
        let table = crate::schema::parse_table_def(table_spec)?;
        Ok(
            pgdorm_compiler::compile_create_table(&table, default_schema.as_deref())
                .into_iter()
                .map(|sql| Self {
                    sql,
                    requires_pg19: false,
                })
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
    #[pyo3(signature = (schema, table, column, seq_options=None))]
    fn add_column_identity(
        schema: String,
        table: String,
        column: String,
        seq_options: Option<PyIdentitySeqOptions>,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AddColumnIdentity {
            schema,
            table,
            column,
            options: seq_options.map(Into::into),
        })
    }

    #[staticmethod]
    fn drop_column_identity(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::DropColumnIdentity {
            schema,
            table,
            column,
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
        build_create_table(spec).map(|s| Self::from_stmt(&s))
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
        build_create_partition(schema, parent, name, for_values, is_default)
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
    fn add_column(schema: String, table: String, column: PyDdlColSpec) -> Self {
        Self::from_stmt(&DdlStmt::AddColumn {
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
        fk: PyDdlFkSpec,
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
    fn restart_identity(schema: String, table: String, column: String, start_with: i64) -> Self {
        Self::from_stmt(&DdlStmt::RestartIdentity {
            schema,
            table,
            column,
            start_with,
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
            requires_pg19: false,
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
    fn analyze_table(schema: String, table: String) -> Self {
        Self::from_stmt(&DdlStmt::AnalyzeTable { schema, table })
    }

    #[staticmethod]
    fn repack_table(spec: PyRepackTableSpec) -> Self {
        Self::from_stmt(&DdlStmt::RepackTable {
            schema: spec.schema,
            table: spec.table,
            using_index: spec.using_index,
            concurrently: spec.concurrently,
            analyze: spec.analyze,
        })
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
    fn grant_schema(schema: String, role: String, scope: &str) -> PyResult<Self> {
        Ok(Self::from_stmt(&DdlStmt::GrantSchema {
            schema,
            role,
            scope: parse_grant_scope(scope)?,
        }))
    }

    #[staticmethod]
    fn revoke_schema(schema: String, role: String, scope: &str) -> PyResult<Self> {
        Ok(Self::from_stmt(&DdlStmt::RevokeSchema {
            schema,
            role,
            scope: parse_grant_scope(scope)?,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, data_type="bigint", if_not_exists=true))]
    fn create_sequence(
        schema: String,
        name: String,
        data_type: &str,
        if_not_exists: bool,
    ) -> PyResult<Self> {
        let data_type: SequenceDataType = data_type
            .parse()
            .map_err(|e: CompileError| PyValueError::new_err(e.to_string()))?;
        Ok(Self::from_stmt(&DdlStmt::CreateSequence {
            schema,
            name,
            data_type,
            if_not_exists,
        }))
    }

    #[staticmethod]
    fn alter_sequence_owned_by(s: String, n: String, ts: String, t: String, c: String) -> Self {
        Self::from_stmt(&DdlStmt::AlterSequenceOwnedBy {
            schema: s,
            name: n,
            table_schema: ts,
            table: t,
            column: c,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true))]
    fn drop_sequence(schema: String, name: String, if_exists: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropSequence {
            schema,
            name,
            if_exists,
        })
    }

    #[staticmethod]
    fn set_table_persistence(s: String, t: String, unlogged: bool) -> Self {
        Self::from_stmt(&DdlStmt::SetTablePersistence {
            schema: s,
            table: t,
            unlogged,
        })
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
        ddl_set_comment(kind, s, t, col, comment)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, query_sql, or_replace=true))]
    fn create_view(schema: String, name: String, query_sql: String, or_replace: bool) -> Self {
        Self::from_stmt(&DdlStmt::CreateView {
            schema,
            name,
            query_sql,
            or_replace,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_view(schema: String, name: String, if_exists: bool, cascade: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropView {
            schema,
            name,
            if_exists,
            cascade,
        })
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
        Self::from_stmt(&DdlStmt::CreateMaterializedView {
            schema,
            name,
            query_sql,
            with_data,
            if_not_exists,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, concurrently=false, with_data=true))]
    fn refresh_materialized_view(
        schema: String,
        name: String,
        concurrently: bool,
        with_data: bool,
    ) -> Self {
        Self::from_stmt(&DdlStmt::RefreshMaterializedView {
            schema,
            name,
            concurrently,
            with_data,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_materialized_view(
        schema: String,
        name: String,
        if_exists: bool,
        cascade: bool,
    ) -> Self {
        Self::from_stmt(&DdlStmt::DropMaterializedView {
            schema,
            name,
            if_exists,
            cascade,
        })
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
        Self::from_stmt(&DdlStmt::DropFunction {
            schema,
            name,
            arg_types,
            if_exists,
            cascade,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, arg_types, comment=None))]
    fn set_function_comment(
        schema: String,
        name: String,
        arg_types: Vec<String>,
        comment: Option<String>,
    ) -> Self {
        Self::from_stmt(&DdlStmt::SetComment {
            target: CommentTarget::Function {
                schema,
                name,
                arg_types,
            },
            comment,
        })
    }

    #[staticmethod]
    fn legacy_routine(sql: String) -> PyResult<Self> {
        ddl_legacy_routine(sql)
    }

    #[staticmethod]
    fn backfill_enum_fk(spec: PyBackfillEnumFkSpec) -> Self {
        Self::from_stmt(&DdlStmt::BackfillEnumFk { spec: spec.into() })
    }

    #[staticmethod]
    fn deallocate_all() -> Self {
        Self::from_stmt(&DdlStmt::DeallocateAll)
    }

    #[staticmethod]
    fn create_trigger_function(spec: PyCreateTriggerFunctionSpec) -> PyResult<Self> {
        ddl_create_trigger_function(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (schema, name, if_exists=true, cascade=false))]
    fn drop_trigger_function(schema: String, name: String, if_exists: bool, cascade: bool) -> Self {
        Self::from_stmt(&DdlStmt::DropTriggerFunction {
            schema,
            name,
            if_exists,
            cascade,
        })
    }

    #[staticmethod]
    fn create_trigger(spec: PyCreateTriggerSpec) -> PyResult<Self> {
        ddl_create_trigger(spec)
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
        Self::from_stmt(&DdlStmt::DropTrigger {
            schema,
            table,
            name,
            if_exists,
            cascade,
        })
    }
}

#[pyfunction]
pub fn create_extension_ddl(name: &str, schema: &str) -> PyCompiledDdl {
    PyCompiledDdl {
        sql: compile_create_extension(name, schema),
        requires_pg19: false,
    }
}

/// Wrap DDL as an unprepared control query so a whole schema can share one pipeline (one RTT).
#[pyfunction]
pub fn ddl_as_query(ddl: PyCompiledDdl) -> PyCompiledQuery {
    let mut q = pgdorm_wire::tx::control_query(ddl.sql);
    q.requires_pg19 = ddl.requires_pg19;
    PyCompiledQuery::from_compiled(q)
}
