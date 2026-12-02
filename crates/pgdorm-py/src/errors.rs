//! Structured PostgreSQL exception hierarchy exposed to Python.

use pgdorm_wire::WireError;
use pyo3::exceptions::{PyRuntimeError, PyTimeoutError};
use pyo3::prelude::*;

pyo3::create_exception!(_pgdorm, SubtransactionLimitError, PyRuntimeError);
pyo3::create_exception!(_pgdorm, TooManyRequestsError, PyRuntimeError);
pyo3::create_exception!(_pgdorm, PostgresError, PyRuntimeError);
pyo3::create_exception!(_pgdorm, IntegrityError, PostgresError);
pyo3::create_exception!(_pgdorm, RestrictViolationError, IntegrityError);
pyo3::create_exception!(_pgdorm, NotNullViolationError, IntegrityError);
pyo3::create_exception!(_pgdorm, ForeignKeyViolationError, IntegrityError);
pyo3::create_exception!(_pgdorm, UniqueViolationError, IntegrityError);
pyo3::create_exception!(_pgdorm, CheckViolationError, IntegrityError);
pyo3::create_exception!(_pgdorm, ExclusionViolationError, IntegrityError);
pyo3::create_exception!(_pgdorm, RetryablePgError, PostgresError);
pyo3::create_exception!(_pgdorm, LockNotAvailableError, PostgresError);
pyo3::create_exception!(_pgdorm, QueryCanceledError, PostgresError);
pyo3::create_exception!(_pgdorm, InsufficientPrivilegeError, PostgresError);
pyo3::create_exception!(_pgdorm, ReadOnlyTransactionError, PostgresError);
pyo3::create_exception!(_pgdorm, AdminShutdownError, PostgresError);

pub fn register_exceptions(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add(
        "SubtransactionLimitError",
        py.get_type::<SubtransactionLimitError>(),
    )?;
    m.add(
        "TooManyRequestsError",
        py.get_type::<TooManyRequestsError>(),
    )?;
    m.add("PostgresError", py.get_type::<PostgresError>())?;
    m.add("IntegrityError", py.get_type::<IntegrityError>())?;
    m.add(
        "RestrictViolationError",
        py.get_type::<RestrictViolationError>(),
    )?;
    m.add(
        "NotNullViolationError",
        py.get_type::<NotNullViolationError>(),
    )?;
    m.add(
        "ForeignKeyViolationError",
        py.get_type::<ForeignKeyViolationError>(),
    )?;
    m.add(
        "UniqueViolationError",
        py.get_type::<UniqueViolationError>(),
    )?;
    m.add("CheckViolationError", py.get_type::<CheckViolationError>())?;
    m.add(
        "ExclusionViolationError",
        py.get_type::<ExclusionViolationError>(),
    )?;
    m.add("RetryablePgError", py.get_type::<RetryablePgError>())?;
    m.add(
        "LockNotAvailableError",
        py.get_type::<LockNotAvailableError>(),
    )?;
    m.add("QueryCanceledError", py.get_type::<QueryCanceledError>())?;
    m.add(
        "InsufficientPrivilegeError",
        py.get_type::<InsufficientPrivilegeError>(),
    )?;
    m.add(
        "ReadOnlyTransactionError",
        py.get_type::<ReadOnlyTransactionError>(),
    )?;
    m.add("AdminShutdownError", py.get_type::<AdminShutdownError>())?;
    Ok(())
}

pub fn wire_err_to_py(err: WireError) -> PyErr {
    match &err {
        WireError::AcquireTimeout(_) | WireError::ConnectTimeout(_) => {
            PyTimeoutError::new_err(err.to_string())
        }
        WireError::TooManyWaiters(_) => TooManyRequestsError::new_err(err.to_string()),
        WireError::SubtransactionLimit { .. } => SubtransactionLimitError::new_err(err.to_string()),
        WireError::Postgres(pg) => {
            let display = err.to_string();
            let py_err = match pg.sqlstate.as_str() {
                "23001" => RestrictViolationError::new_err(display),
                "23502" => NotNullViolationError::new_err(display),
                "23503" => ForeignKeyViolationError::new_err(display),
                "23505" => UniqueViolationError::new_err(display),
                "23514" => CheckViolationError::new_err(display),
                "23P01" => ExclusionViolationError::new_err(display),
                "40001" | "40P01" => RetryablePgError::new_err(display),
                "55P03" => LockNotAvailableError::new_err(display),
                "57014" => QueryCanceledError::new_err(display),
                "42501" => InsufficientPrivilegeError::new_err(display),
                "25006" => ReadOnlyTransactionError::new_err(display),
                "57P01" => AdminShutdownError::new_err(display),
                s if s.starts_with("23") => IntegrityError::new_err(display),
                _ => PostgresError::new_err(display),
            };
            Python::attach(|py| {
                let val = py_err.value(py);
                let _ = val.setattr("sqlstate", pg.sqlstate.as_str());
                let _ = val.setattr("message", pg.message.as_str());
                let _ = val.setattr("detail", pg.detail.as_deref());
                let _ = val.setattr("hint", pg.hint.as_deref());
                let _ = val.setattr("schema", pg.schema.as_deref());
                let _ = val.setattr("schema_name", pg.schema.as_deref());
                let _ = val.setattr("table", pg.table.as_deref());
                let _ = val.setattr("table_name", pg.table.as_deref());
                let _ = val.setattr("column", pg.column.as_deref());
                let _ = val.setattr("column_name", pg.column.as_deref());
                let _ = val.setattr("constraint", pg.constraint.as_deref());
                let _ = val.setattr("constraint_name", pg.constraint.as_deref());
                let _ = val.setattr("position", pg.position);
                let _ = val.setattr("context", pg.context.as_deref());
                let _ = val.setattr("stmt_index", pg.stmt_index);
                let _ = val.setattr("op_tag", pg.op_tag.as_deref());
                let _ = val.setattr("sql", pg.sql.as_deref());
            });
            py_err
        }
        _ => PyRuntimeError::new_err(err.to_string()),
    }
}
