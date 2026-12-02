//! Helper builders for `PyCompiledDdl` to keep `ddl.rs` concise.

use pgdorm_compiler::{
    compile_ddl, ddl::format_create_index_sql, ddl::qualify_table, DdlStmt, GrantScope,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::schema::PyCreateTableSpec;

pub(crate) fn build_create_table(spec: PyCreateTableSpec) -> DdlStmt {
    DdlStmt::CreateTable {
        schema: spec.schema,
        name: spec.name,
        columns: spec.columns.into_iter().map(Into::into).collect(),
        pk_columns: spec.pk_columns,
        uniques: spec.uniques,
        temporals: spec.temporals,
        fks: spec.fks.into_iter().map(Into::into).collect(),
        checks: spec.checks,
        partition_by: spec.partition_by,
    }
}

pub(crate) fn build_create_partition(
    schema: Option<String>,
    parent: String,
    name: String,
    for_values: Option<String>,
    is_default: bool,
) -> PyResult<DdlStmt> {
    if !is_default && for_values.is_none() {
        return Err(PyValueError::new_err(
            "create_partition requires either `for_values=...` or `default=True`",
        ));
    }
    Ok(DdlStmt::CreatePartition {
        schema,
        parent,
        name,
        for_values,
        is_default,
    })
}

pub(crate) fn parse_grant_scope(scope: &str) -> PyResult<GrantScope> {
    match scope {
        "schema_usage" => Ok(GrantScope::SchemaUsage),
        "all_tables" => Ok(GrantScope::AllTables),
        "all_sequences" => Ok(GrantScope::AllSequences),
        other => Err(PyValueError::new_err(format!(
            "unknown grant scope: {other}"
        ))),
    }
}

#[allow(clippy::too_many_arguments)]
pub fn compile_create_index_sql(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    unique: bool,
    concurrently: bool,
    where_sql: Option<String>,
    column_orders: Option<Vec<String>>,
) -> String {
    let orders = column_orders.unwrap_or_default();
    if orders.iter().all(|s| s.trim().is_empty()) {
        compile_ddl(&DdlStmt::CreateIndex {
            schema,
            table,
            name,
            columns,
            unique,
            concurrently,
            where_sql,
        })
    } else {
        let target = qualify_table(Some(&schema), &table);
        format_create_index_sql(
            unique,
            concurrently,
            &name,
            &target,
            &columns,
            &orders,
            where_sql.as_deref(),
        )
    }
}

pub fn build_temporal_constraint(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    range_column: String,
    is_primary_key: bool,
) -> DdlStmt {
    DdlStmt::AddTemporalConstraint {
        schema,
        table,
        name,
        columns,
        range_column,
        is_primary_key,
    }
}

pub fn build_alter_column_type(
    schema: String,
    table: String,
    column: String,
    new_type: String,
    using_sql: Option<String>,
) -> DdlStmt {
    DdlStmt::AlterColumnType {
        schema,
        table,
        column,
        new_type,
        using_sql,
    }
}

pub fn build_temp_scratch(
    name: String,
    columns: Vec<crate::schema::PyDdlColSpec>,
    checks: Vec<(String, String)>,
) -> DdlStmt {
    DdlStmt::CreateTempScratch {
        name,
        columns: columns.into_iter().map(Into::into).collect(),
        checks,
    }
}

pub fn build_col_identity(schema: String, table: String, column: String, add: bool) -> DdlStmt {
    if add {
        DdlStmt::AddColumnIdentity {
            schema,
            table,
            column,
        }
    } else {
        DdlStmt::DropColumnIdentity {
            schema,
            table,
            column,
        }
    }
}
