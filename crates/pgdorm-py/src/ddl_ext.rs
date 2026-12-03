//! `CREATE EXTENSION` handle: extensions a schema needs (e.g. `btree_gist` for temporal keys).

use pgdorm_compiler::compile_create_extension;
use pyo3::prelude::*;

use crate::ddl::PyCompiledDdl;

#[pyfunction]
pub fn create_extension_ddl(name: &str, schema: &str) -> PyCompiledDdl {
    PyCompiledDdl {
        sql: compile_create_extension(name, schema),
    }
}
