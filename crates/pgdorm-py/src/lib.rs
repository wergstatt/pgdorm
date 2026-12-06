//! PyO3 native extension module (`pgdorm._pgdorm`).

mod arrow;
mod convert;
mod ddl;
mod ddl_ext;
mod ddl_helpers;
mod ddl_objects;
mod ddl_routine;
mod ddl_specs;
mod ddl_trigger;
mod ddl_view;
mod decode_py;
mod decode_uuid;
mod errors;
mod expr;
mod expr_window;
mod hydrate;
mod listen;
mod pg_type;
mod pool;
mod query;
mod schema;
mod telemetry;

use std::future::Future;
use std::pin::Pin;

use pyo3::prelude::*;
use pyo3::IntoPyObjectExt;

use crate::arrow::PyArrowStream;
use crate::convert::{new_uuidv7, PyPgType};
use crate::ddl::PyCompiledDdl;
use crate::ddl_ext::{create_extension_ddl, ddl_as_query};
use crate::errors::register_exceptions;
use crate::expr::PyExpr;
use crate::listen::PyListener;
use crate::pool::{PyPool, PyRowStream, PySession, PyTx};
use crate::query::PyCompiledQuery;
use crate::schema::{auto_fk_indexes, render_svg_erd};
use crate::telemetry::{PyExecutedStmt, PyPoolStats, PyTraceRecorder, PyWireFlush};

/// Single non-generic Tokio→Python future bridge.
///
/// Boxing the inner future collapses all 25 async `#[pymethods]` wrappers onto a single
/// monomorphization of `pyo3_async_runtimes::tokio::future_into_py` (and its Tokio task
/// harness + `drop_glue`), saving hundreds of KiB in the compiled wheel.
pub(crate) fn spawn_py_future<'py, F, T>(py: Python<'py>, fut: F) -> PyResult<Bound<'py, PyAny>>
where
    F: Future<Output = PyResult<T>> + Send + 'static,
    T: for<'a> IntoPyObject<'a> + Send + 'static,
{
    let boxed: Pin<Box<dyn Future<Output = PyResult<Py<PyAny>>> + Send + 'static>> =
        Box::pin(async move {
            let val = fut.await?;
            Python::attach(|py| val.into_py_any(py))
        });
    spawn_boxed_py_future(py, boxed)
}

#[inline(never)]
fn spawn_boxed_py_future<'py>(
    py: Python<'py>,
    fut: Pin<Box<dyn Future<Output = PyResult<Py<PyAny>>> + Send + 'static>>,
) -> PyResult<Bound<'py, PyAny>> {
    pyo3_async_runtimes::tokio::future_into_py(py, fut)
}

fn cargo_to_pep440(version: &str) -> String {
    for (cargo_pre, pep_pre) in [("-alpha.", "a"), ("-beta.", "b"), ("-rc.", "rc")] {
        if let Some((base, num)) = version.split_once(cargo_pre) {
            return format!("{base}{pep_pre}{num}");
        }
    }
    version.to_string()
}

#[pyfunction]
fn engine_version() -> String {
    cargo_to_pep440(env!("CARGO_PKG_VERSION"))
}

#[pyfunction]
const fn is_debug_build() -> bool {
    cfg!(debug_assertions)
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
fn auto_pg_ident(kind: &str, table: &str, parts: Vec<String>) -> PyResult<String> {
    let kind: pgdorm_ir::ConstraintKind = kind
        .parse()
        .map_err(|e: pgdorm_ir::IrError| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    let refs: Vec<&str> = parts.iter().map(String::as_str).collect();
    Ok(pgdorm_ir::auto_pg_ident(kind, table, &refs))
}

#[pyfunction]
#[pyo3(signature = (schema, table))]
fn qualify_table(schema: Option<&str>, table: &str) -> String {
    pgdorm_compiler::ddl::qualify_table(schema, table)
}

#[pyfunction]
fn quote_ident(name: &str) -> String {
    pgdorm_ir::quote_ident(name)
}

#[pyfunction]
fn is_pg_keyword(name: &str) -> bool {
    pgdorm_ir::is_pg_keyword(name)
}

#[pyfunction]
fn is_valid_pgdorm_ident(name: &str) -> bool {
    pgdorm_ir::is_valid_pgdorm_ident(name)
}

#[pymodule(gil_used = false)]
fn _pgdorm(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(engine_version, m)?)?;
    m.add_function(wrap_pyfunction!(is_debug_build, m)?)?;
    m.add_function(wrap_pyfunction!(min_postgres_version, m)?)?;
    m.add_function(wrap_pyfunction!(clamp_pg_ident, m)?)?;
    m.add_function(wrap_pyfunction!(auto_pg_ident, m)?)?;
    m.add_function(wrap_pyfunction!(qualify_table, m)?)?;
    m.add_function(wrap_pyfunction!(quote_ident, m)?)?;
    m.add_function(wrap_pyfunction!(is_pg_keyword, m)?)?;
    m.add_function(wrap_pyfunction!(is_valid_pgdorm_ident, m)?)?;
    m.add_function(wrap_pyfunction!(render_svg_erd, m)?)?;
    m.add_function(wrap_pyfunction!(auto_fk_indexes, m)?)?;
    m.add_function(wrap_pyfunction!(create_extension_ddl, m)?)?;
    m.add_function(wrap_pyfunction!(ddl_as_query, m)?)?;
    m.add_function(wrap_pyfunction!(new_uuidv7, m)?)?;
    m.add_class::<PyArrowStream>()?;
    m.add_class::<PyListener>()?;
    m.add_class::<PyPool>()?;
    m.add_class::<PyPoolStats>()?;
    m.add_class::<PyRowStream>()?;
    m.add_class::<PySession>()?;
    m.add_class::<PyTx>()?;
    m.add_class::<PyExpr>()?;
    m.add_class::<PyPgType>()?;
    m.add_class::<PyCompiledDdl>()?;
    m.add_class::<PyCompiledQuery>()?;
    m.add_class::<PyExecutedStmt>()?;
    m.add_class::<PyWireFlush>()?;
    m.add_class::<PyTraceRecorder>()?;
    register_exceptions(m)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::cargo_to_pep440;

    #[test]
    fn converts_cargo_prerelease_to_pep440() {
        assert_eq!(cargo_to_pep440("0.3.0"), "0.3.0");
        assert_eq!(cargo_to_pep440("0.4.0-alpha.1"), "0.4.0a1");
        assert_eq!(cargo_to_pep440("0.4.0-beta.2"), "0.4.0b2");
        assert_eq!(cargo_to_pep440("1.2.3-rc.10"), "1.2.3rc10");
    }
}
