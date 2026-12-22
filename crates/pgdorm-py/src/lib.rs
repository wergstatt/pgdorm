//! PyO3 native extension module (`pgdorm._pgdorm`).

mod builtins;
mod convert;
mod ddl;
mod decode_py;
mod errors;
mod expr;
mod expr_window;
mod hydrate;
mod listen;
mod pool;
mod query;
mod schema;
mod telemetry;

use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::{AtomicU32, Ordering};

use pyo3::prelude::*;
use pyo3::IntoPyObjectExt;

use crate::builtins::{
    builtin_functions, deceptive_stable_builtins, is_session_mutating_builtin, lookup_builtin_func,
    session_mutating_builtins, PyBuiltinFunc,
};
use crate::convert::PyPgType;
use crate::ddl::{create_extension_ddl, ddl_as_query, PyCompiledDdl};
use crate::errors::register_exceptions;
use crate::expr::PyExpr;
use crate::listen::PyListener;
use crate::pool::{PyPool, PyRowStream, PySession, PyTx};
use crate::query::{PyBranchSpec, PyCompiledQuery, PyCoverageProbe};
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

static RUNTIME_OWNER_PID: AtomicU32 = AtomicU32::new(0);

pub(crate) fn ensure_same_process_pid(owner_pid: u32, kind: &str) -> PyResult<()> {
    let cur = std::process::id();
    if owner_pid != 0 && cur != owner_pid {
        return Err(errors::PgdormError::new_err(format!(
            "{kind} was initialized in parent process PID {owner_pid} before fork() \
             (current PID {cur}). Do not open or use any pgdorm Pool before forking — \
             run startup queries or migrations in a separate step/subprocess before preforking, \
             or use multiprocessing 'spawn'."
        )));
    }
    Ok(())
}

#[inline(never)]
fn spawn_boxed_py_future<'py>(
    py: Python<'py>,
    fut: Pin<Box<dyn Future<Output = PyResult<Py<PyAny>>> + Send + 'static>>,
) -> PyResult<Bound<'py, PyAny>> {
    let cur = std::process::id();
    let owner = RUNTIME_OWNER_PID.load(Ordering::Acquire);
    if owner == 0 {
        let _ = RUNTIME_OWNER_PID.compare_exchange(0, cur, Ordering::AcqRel, Ordering::Acquire);
        ensure_same_process_pid(
            RUNTIME_OWNER_PID.load(Ordering::Acquire),
            "pgdorm's Tokio runtime",
        )?;
    } else {
        ensure_same_process_pid(owner, "pgdorm's Tokio runtime")?;
    }
    pyo3_async_runtimes::tokio::future_into_py(py, fut)
}

#[pyfunction]
fn engine_version() -> String {
    pgdorm_ir::cargo_to_pep440(env!("CARGO_PKG_VERSION"))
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

#[pyfunction]
fn validate_pg_operator(op: &str) -> PyResult<()> {
    pgdorm_ir::validate_pg_operator(op)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))
}

#[pyfunction]
fn validate_storage_param(key: &str, value: &str) -> PyResult<String> {
    pgdorm_ir::validate_storage_param(key, value)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))
}

#[pyfunction]
fn validate_custom_pg_type(raw: &str) -> PyResult<()> {
    pgdorm_ir::validate_custom_pg_type(raw)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))
}

#[pymodule(gil_used = false)]
fn _pgdorm(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(engine_version, m)?)?;
    m.add_function(wrap_pyfunction!(is_debug_build, m)?)?;
    m.add_function(wrap_pyfunction!(min_postgres_version, m)?)?;
    m.add_function(wrap_pyfunction!(clamp_pg_ident, m)?)?;
    m.add_function(wrap_pyfunction!(auto_pg_ident, m)?)?;
    m.add_function(wrap_pyfunction!(quote_ident, m)?)?;
    m.add_function(wrap_pyfunction!(is_pg_keyword, m)?)?;
    m.add_function(wrap_pyfunction!(is_valid_pgdorm_ident, m)?)?;
    m.add_function(wrap_pyfunction!(validate_pg_operator, m)?)?;
    m.add_function(wrap_pyfunction!(validate_storage_param, m)?)?;
    m.add_function(wrap_pyfunction!(validate_custom_pg_type, m)?)?;
    m.add_function(wrap_pyfunction!(render_svg_erd, m)?)?;
    m.add_function(wrap_pyfunction!(auto_fk_indexes, m)?)?;
    m.add_function(wrap_pyfunction!(create_extension_ddl, m)?)?;
    m.add_function(wrap_pyfunction!(ddl_as_query, m)?)?;
    m.add_function(wrap_pyfunction!(builtin_functions, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_builtin_func, m)?)?;
    m.add_function(wrap_pyfunction!(is_session_mutating_builtin, m)?)?;
    m.add_function(wrap_pyfunction!(deceptive_stable_builtins, m)?)?;
    m.add_function(wrap_pyfunction!(session_mutating_builtins, m)?)?;
    m.add_class::<PyBuiltinFunc>()?;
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
    m.add_class::<PyBranchSpec>()?;
    m.add_class::<PyCoverageProbe>()?;
    m.add_class::<PyExecutedStmt>()?;
    m.add_class::<PyWireFlush>()?;
    m.add_class::<PyTraceRecorder>()?;
    register_exceptions(m)?;
    Ok(())
}
