//! Sealed PyO3 DDL handle (`RustCompiledDdl`) — Python cannot pass raw SQL strings to `execute_ddl`.

use pgdorm_compiler::{compile_create_table, compile_ddl, DdlColumn, DdlFk, DdlStmt, GrantScope};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::schema::parse_table_def;

type PyDdlColSpec = (
    String,
    String,
    bool,
    bool,
    Option<String>,
    Option<String>,
    bool,
);
type PyDdlFkSpec = (
    String,
    Vec<String>,
    Option<String>,
    String,
    Vec<String>,
    Option<String>,
);
type PyTemporalSpec = (String, Vec<String>, String, bool);

fn parse_col(spec: PyDdlColSpec) -> DdlColumn {
    let (name, pg_type, nullable, identity, default_sql, generated_expr, generated_stored) = spec;
    DdlColumn {
        name,
        pg_type,
        nullable,
        identity,
        default_sql,
        generated_expr,
        generated_stored,
    }
}

fn parse_fk(spec: PyDdlFkSpec) -> DdlFk {
    let (name, columns, ref_schema, ref_table, ref_columns, on_delete) = spec;
    DdlFk {
        name,
        columns,
        ref_schema,
        ref_table,
        ref_columns,
        on_delete,
    }
}

#[pyclass(name = "RustCompiledDdl", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledDdl {
    pub(crate) sql: String,
}

impl PyCompiledDdl {
    fn from_stmt(stmt: &DdlStmt) -> Self {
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
        table_spec: &Bound<'_, PyAny>,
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
        Self::from_stmt(&DdlStmt::CreateTempScratch {
            name,
            columns: columns.into_iter().map(parse_col).collect(),
            checks,
        })
    }

    #[staticmethod]
    fn alter_column_expression(
        schema: String,
        table: String,
        column: String,
        expr_sql: String,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AlterColumnExpression {
            schema,
            table,
            column,
            expr_sql,
        })
    }

    #[staticmethod]
    fn add_column_identity(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::AddColumnIdentity {
            schema,
            table,
            column,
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
    #[allow(clippy::too_many_arguments)]
    fn create_table(
        schema: String,
        name: String,
        columns: Vec<PyDdlColSpec>,
        pk_columns: Vec<String>,
        uniques: Vec<(String, Vec<String>)>,
        temporals: Vec<PyTemporalSpec>,
        fks: Vec<PyDdlFkSpec>,
        checks: Vec<(String, String)>,
        partition_by: Option<(String, Vec<String>)>,
    ) -> Self {
        Self::from_stmt(&DdlStmt::CreateTable {
            schema,
            name,
            columns: columns.into_iter().map(parse_col).collect(),
            pk_columns,
            uniques,
            temporals,
            fks: fks.into_iter().map(parse_fk).collect(),
            checks,
            partition_by,
        })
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
        if !is_default && for_values.is_none() {
            return Err(PyValueError::new_err(
                "create_partition requires either `for_values=...` or `default=True`",
            ));
        }
        Ok(Self::from_stmt(&DdlStmt::CreatePartition {
            schema,
            parent,
            name,
            for_values,
            is_default,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, cascade=false))]
    fn drop_table(schema: String, table: String, cascade: bool) -> Self {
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
            column: parse_col(column),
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
    fn set_column_default(
        schema: String,
        table: String,
        column: String,
        default_sql: String,
    ) -> Self {
        Self::from_stmt(&DdlStmt::SetColumnDefault {
            schema,
            table,
            column,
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
    fn add_not_null_not_valid(
        schema: String,
        table: String,
        column: String,
        constraint_name: String,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AddNotNullNotValid {
            schema,
            table,
            column,
            constraint_name,
        })
    }

    #[staticmethod]
    fn set_not_null(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::SetNotNull {
            schema,
            table,
            column,
        })
    }

    #[staticmethod]
    fn drop_not_null(schema: String, table: String, column: String) -> Self {
        Self::from_stmt(&DdlStmt::DropNotNull {
            schema,
            table,
            column,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, fk, not_valid=false))]
    fn add_foreign_key(schema: String, table: String, fk: PyDdlFkSpec, not_valid: bool) -> Self {
        Self::from_stmt(&DdlStmt::AddForeignKey {
            schema,
            table,
            fk: parse_fk(fk),
            not_valid,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, expr_sql, not_valid=false))]
    fn add_check(
        schema: String,
        table: String,
        name: String,
        expr_sql: String,
        not_valid: bool,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AddCheck {
            schema,
            table,
            name,
            expr_sql,
            not_valid,
        })
    }

    #[staticmethod]
    fn add_unique(schema: String, table: String, name: String, columns: Vec<String>) -> Self {
        Self::from_stmt(&DdlStmt::AddUnique {
            schema,
            table,
            name,
            columns,
        })
    }

    #[staticmethod]
    fn add_unique_using_index(
        schema: String,
        table: String,
        name: String,
        index_name: String,
    ) -> Self {
        Self::from_stmt(&DdlStmt::AddUniqueUsingIndex {
            schema,
            table,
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
    fn validate_constraint(schema: String, table: String, name: String) -> Self {
        Self::from_stmt(&DdlStmt::ValidateConstraint {
            schema,
            table,
            name,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, columns, unique=false, concurrently=false, where_sql=None))]
    fn create_index(
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        unique: bool,
        concurrently: bool,
        where_sql: Option<String>,
    ) -> Self {
        Self::from_stmt(&DdlStmt::CreateIndex {
            schema,
            table,
            name,
            columns,
            unique,
            concurrently,
            where_sql,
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
    #[pyo3(signature = (schema, table, force=false))]
    fn enable_rls(schema: String, table: String, force: bool) -> Self {
        Self::from_stmt(&DdlStmt::EnableRls {
            schema,
            table,
            force,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, name, using_sql, with_check_sql=None))]
    fn create_policy(
        schema: String,
        table: String,
        name: String,
        using_sql: String,
        with_check_sql: Option<String>,
    ) -> Self {
        Self::from_stmt(&DdlStmt::CreatePolicy {
            schema,
            table,
            name,
            using_sql,
            with_check_sql,
        })
    }

    #[staticmethod]
    fn grant_schema(schema: String, role: String, scope: &str) -> PyResult<Self> {
        let parsed = match scope {
            "schema_usage" => GrantScope::SchemaUsage,
            "all_tables" => GrantScope::AllTables,
            "all_sequences" => GrantScope::AllSequences,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown grant scope: {other}"
                )));
            }
        };
        Ok(Self::from_stmt(&DdlStmt::GrantSchema {
            schema,
            role,
            scope: parsed,
        }))
    }

    #[staticmethod]
    fn deallocate_all() -> Self {
        Self::from_stmt(&DdlStmt::DeallocateAll)
    }
}
