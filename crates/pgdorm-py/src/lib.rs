//! PyO3 native extension module (`pgdorm._pgdorm`).

use pyo3::prelude::*;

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
    Ok(())
}
