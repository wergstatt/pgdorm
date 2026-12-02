//! Helper builders for `PyCompiledDdl` to keep `ddl.rs` concise.

use pgdorm_compiler::{DdlStmt, GrantScope};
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
