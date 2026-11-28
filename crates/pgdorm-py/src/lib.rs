//! PyO3 native extension module (`pgdorm._pgdorm`).
#![cfg_attr(
    test,
    allow(
        clippy::unwrap_used,
        clippy::cognitive_complexity,
        clippy::too_many_lines
    )
)]

mod arrow;
mod convert;
mod ddl;
mod errors;
mod expr;
mod hydrate;
mod listen;
mod pool;
mod query;
mod schema;

use pyo3::prelude::*;

use crate::arrow::PyArrowStream;
use crate::convert::{new_uuidv7, PyPgType};
use crate::ddl::PyCompiledDdl;
use crate::errors::register_exceptions;
use crate::expr::PyExpr;
use crate::listen::PyListener;
use crate::pool::{PyPool, PyRowStream, PySession, PyTx};
use crate::query::{PyCompiledQuery, PyTraceRecorder};
use crate::schema::render_svg_erd;

#[pyfunction]
fn engine_version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pyfunction]
fn min_postgres_version() -> u32 {
    pgdorm_ir::MIN_POSTGRES_VERSION
}

#[pyfunction]
fn clamp_pg_ident(name: &str) -> String {
    pgdorm_ir::clamp_pg_ident(name)
}

#[pyfunction]
#[pyo3(signature = (schema, table))]
fn qualify_table(schema: Option<&str>, table: &str) -> String {
    pgdorm_compiler::ddl::qualify_table(schema, table)
}

#[pymodule(gil_used = false)]
fn _pgdorm(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(engine_version, m)?)?;
    m.add_function(wrap_pyfunction!(min_postgres_version, m)?)?;
    m.add_function(wrap_pyfunction!(clamp_pg_ident, m)?)?;
    m.add_function(wrap_pyfunction!(qualify_table, m)?)?;
    m.add_function(wrap_pyfunction!(render_svg_erd, m)?)?;
    m.add_function(wrap_pyfunction!(new_uuidv7, m)?)?;
    m.add_class::<PyArrowStream>()?;
    m.add_class::<PyListener>()?;
    m.add_class::<PyPool>()?;
    m.add_class::<PyRowStream>()?;
    m.add_class::<PySession>()?;
    m.add_class::<PyTx>()?;
    m.add_class::<PyExpr>()?;
    m.add_class::<PyPgType>()?;
    m.add_class::<PyCompiledDdl>()?;
    m.add_class::<PyCompiledQuery>()?;
    m.add_class::<PyTraceRecorder>()?;
    register_exceptions(m)?;
    Ok(())
}
