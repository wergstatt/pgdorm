//! `CREATE EXTENSION` handle: extensions a schema needs (e.g. `btree_gist` for temporal keys).

use pgdorm_compiler::{compile_create_extension, ddl_ops::SequenceDataType, CompileError, DdlStmt};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::ddl::PyCompiledDdl;
use crate::query::PyCompiledQuery;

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

pub(crate) fn ddl_create_table_from_ir(
    table_spec: crate::schema::PyTableIrSpec,
    default_schema: Option<String>,
) -> PyResult<Vec<PyCompiledDdl>> {
    let table = crate::schema::parse_table_def(table_spec)?;
    Ok(
        pgdorm_compiler::compile_create_table(&table, default_schema.as_deref())
            .into_iter()
            .map(|sql| PyCompiledDdl { sql })
            .collect(),
    )
}

pub(crate) fn ddl_create_sequence(
    schema: String,
    name: String,
    data_type: &str,
    if_not_exists: bool,
) -> PyResult<PyCompiledDdl> {
    let data_type: SequenceDataType = data_type
        .parse()
        .map_err(|e: CompileError| PyValueError::new_err(e.to_string()))?;
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::CreateSequence {
        schema,
        name,
        data_type,
        if_not_exists,
    }))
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
