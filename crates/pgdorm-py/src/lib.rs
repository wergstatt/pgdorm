//! PyO3 native extension module (`pgdorm._pgdorm`).

mod convert;
mod expr;
mod pool;
mod query;
mod schema;

use pyo3::prelude::*;

use crate::convert::new_uuidv7;
use crate::expr::PyExpr;
use crate::pool::{PyPool, PyTx, RetryablePgError, SubtransactionLimitError};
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

#[pymodule]
fn _pgdorm(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(engine_version, m)?)?;
    m.add_function(wrap_pyfunction!(min_postgres_version, m)?)?;
    m.add_function(wrap_pyfunction!(render_svg_erd, m)?)?;
    m.add_function(wrap_pyfunction!(new_uuidv7, m)?)?;
    m.add_class::<PyPool>()?;
    m.add_class::<PyTx>()?;
    m.add_class::<PyExpr>()?;
    m.add_class::<PyCompiledQuery>()?;
    m.add_class::<PyTraceRecorder>()?;
    m.add(
        "SubtransactionLimitError",
        m.py().get_type::<SubtransactionLimitError>(),
    )?;
    m.add("RetryablePgError", m.py().get_type::<RetryablePgError>())?;
    Ok(())
}
