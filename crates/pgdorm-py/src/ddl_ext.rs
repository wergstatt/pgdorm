//! `CREATE EXTENSION` handle: extensions a schema needs (e.g. `btree_gist` for temporal keys).

use pgdorm_compiler::compile_create_extension;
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
