//! Structured PostgreSQL exception hierarchy exposed to Python.

use std::ffi::CStr;

use pgdorm_ir::IrError;
use pgdorm_wire::WireError;
use pyo3::exceptions::{PyException, PyRuntimeError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyTuple, PyType};

fn new_multi_base_exception(
    py: Python<'_>,
    name: &CStr,
    bases: &[Bound<'_, PyType>],
) -> PyResult<Py<PyType>> {
    let base_tuple = PyTuple::new(py, bases)?;
    // SAFETY: `name` is a valid NUL-terminated C string and `base_tuple` is a valid Python tuple
    // of exception classes; `PyErr_NewExceptionWithDoc` returns a new owned reference to the
    // created exception type or NULL with a Python exception set.
    let raw = unsafe {
        pyo3::ffi::PyErr_NewExceptionWithDoc(
            name.as_ptr(),
            std::ptr::null(),
            base_tuple.as_ptr(),
            std::ptr::null_mut(),
        )
    };
    // SAFETY: `raw` is either NULL (with a Python error set) or a freshly owned `PyObject*`
    // returned by `PyErr_NewExceptionWithDoc`.
    let obj = unsafe { Bound::from_owned_ptr_or_err(py, raw)? };
    Ok(obj.cast_into::<PyType>()?.unbind())
}

macro_rules! create_exception {
    ($module:expr, $name:ident, ($($base:ty),+ $(,)?)) => {
        #[repr(transparent)]
        pub struct $name(pyo3::PyAny);

        pyo3::impl_exception_boilerplate!($name);
        pyo3::pyobject_native_type_named!($name);

        // SAFETY: `new_multi_base_exception` creates a Python exception subclass whose object
        // layout matches `PyBaseExceptionObject`, and `PyOnceLock` caches the type for the
        // interpreter lifetime.
        unsafe impl pyo3::type_object::PyTypeInfo for $name {
            #[inline]
            fn type_object_raw(py: pyo3::Python<'_>) -> *mut pyo3::ffi::PyTypeObject {
                use pyo3::sync::PyOnceLock;
                static TYPE_OBJECT: PyOnceLock<pyo3::Py<pyo3::types::PyType>> =
                    PyOnceLock::new();

                TYPE_OBJECT
                    .get_or_init(py, || {
                        let bases = [$(py.get_type::<$base>()),+];
                        match new_multi_base_exception(
                            py,
                            pyo3::ffi::c_str!(concat!(
                                stringify!($module),
                                ".",
                                stringify!($name)
                            )),
                            &bases,
                        ) {
                            Ok(ty) => ty,
                            Err(err) => panic!(
                                "Failed to initialize exception type {}: {err}",
                                stringify!($name)
                            ),
                        }
                    })
                    .as_ptr()
                    .cast()
            }
        }
    };
}

pyo3::create_exception!(pgdorm._pgdorm, PgdormError, PyException);
create_exception!(
    pgdorm._pgdorm,
    PoolTimeoutError,
    (PgdormError, PyTimeoutError)
);
create_exception!(
    pgdorm._pgdorm,
    WireTransportError,
    (PgdormError, PyRuntimeError)
);
create_exception!(
    pgdorm._pgdorm,
    WireTimeoutError,
    (WireTransportError, PyTimeoutError)
);
pyo3::create_exception!(pgdorm._pgdorm, OutcomeUnknownError, WireTransportError);
create_exception!(
    pgdorm._pgdorm,
    SubtransactionLimitError,
    (PgdormError, PyRuntimeError)
);
create_exception!(
    pgdorm._pgdorm,
    TooManyRequestsError,
    (PgdormError, PyRuntimeError)
);
create_exception!(pgdorm._pgdorm, PostgresError, (PgdormError, PyRuntimeError));
pyo3::create_exception!(pgdorm._pgdorm, IntegrityError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, RestrictViolationError, IntegrityError);
pyo3::create_exception!(pgdorm._pgdorm, NotNullViolationError, IntegrityError);
pyo3::create_exception!(pgdorm._pgdorm, ForeignKeyViolationError, IntegrityError);
pyo3::create_exception!(pgdorm._pgdorm, UniqueViolationError, IntegrityError);
pyo3::create_exception!(pgdorm._pgdorm, CheckViolationError, IntegrityError);
pyo3::create_exception!(pgdorm._pgdorm, ExclusionViolationError, IntegrityError);
pyo3::create_exception!(pgdorm._pgdorm, RetryablePgError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, LockNotAvailableError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, QueryCanceledError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, InsufficientPrivilegeError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, ReadOnlyTransactionError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, AdminShutdownError, PostgresError);
pyo3::create_exception!(pgdorm._pgdorm, DatumVersionMismatchError, RetryablePgError);
pyo3::create_exception!(pgdorm._pgdorm, InFailedSqlTransactionError, PostgresError);

pub fn register_exceptions(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    macro_rules! reg {
        ($($ty:ident),* $(,)?) => { $(m.add(stringify!($ty), py.get_type::<$ty>())?;)* };
    }
    reg!(
        PgdormError,
        PoolTimeoutError,
        WireTransportError,
        WireTimeoutError,
        OutcomeUnknownError,
        SubtransactionLimitError,
        TooManyRequestsError,
        PostgresError,
        IntegrityError,
        RestrictViolationError,
        NotNullViolationError,
        ForeignKeyViolationError,
        UniqueViolationError,
        CheckViolationError,
        ExclusionViolationError,
        RetryablePgError,
        LockNotAvailableError,
        QueryCanceledError,
        InsufficientPrivilegeError,
        ReadOnlyTransactionError,
        AdminShutdownError,
        DatumVersionMismatchError,
        InFailedSqlTransactionError,
    );
    Ok(())
}

struct PgErrorAttrs<'a> {
    sqlstate: &'a str,
    message: &'a str,
    detail: Option<&'a str>,
    hint: Option<&'a str>,
    schema_name: Option<&'a str>,
    table_name: Option<&'a str>,
    column_name: Option<&'a str>,
    constraint_name: Option<&'a str>,
    context: Option<&'a str>,
    op_tag: Option<&'a str>,
    sql: Option<&'a str>,
    position: Option<u32>,
    stmt_index: Option<usize>,
}

fn attach_pg_error_attrs(py_err: &PyErr, attrs: PgErrorAttrs<'_>) {
    Python::attach(|py| {
        let val = py_err.value(py);
        for (name, v) in [
            ("sqlstate", Some(attrs.sqlstate)),
            ("message", Some(attrs.message)),
            ("detail", attrs.detail),
            ("hint", attrs.hint),
            ("schema_name", attrs.schema_name),
            ("table_name", attrs.table_name),
            ("column_name", attrs.column_name),
            ("constraint_name", attrs.constraint_name),
            ("context", attrs.context),
            ("op_tag", attrs.op_tag),
            ("sql", attrs.sql),
        ] {
            let _ = val.setattr(name, v);
        }
        let _ = val.setattr("position", attrs.position);
        let _ = val.setattr("stmt_index", attrs.stmt_index);
    });
}

fn pg_err_to_py(pg: &pgdorm_wire::error::PgError, mut display: String) -> PyErr {
    let mut hint_override: Option<String> = None;
    if pg.sqlstate == "21000"
        && pg
            .message
            .contains("ON CONFLICT DO UPDATE command cannot affect row a second time")
    {
        let hint = "Duplicate conflict key in the same upsert batch: deduplicate input rows by the conflict target columns before passing them to insert_many().".to_owned();
        display.push_str("\nHint: ");
        display.push_str(&hint);
        hint_override = Some(hint);
    }
    let py_err = match pg.sqlstate.as_str() {
        "23001" => RestrictViolationError::new_err(display),
        "23502" => NotNullViolationError::new_err(display),
        "23503" => ForeignKeyViolationError::new_err(display),
        "23505" => UniqueViolationError::new_err(display),
        "23514" => CheckViolationError::new_err(display),
        "23P01" => ExclusionViolationError::new_err(display),
        "40001" | "40P01" | "26000" => RetryablePgError::new_err(display),
        "0A000" if pg.routine.as_deref() == Some("RevalidateCachedQuery") => {
            RetryablePgError::new_err(display)
        }
        "25P02" => InFailedSqlTransactionError::new_err(display),
        "55P03" => LockNotAvailableError::new_err(display),
        "57014" => QueryCanceledError::new_err(display),
        "42501" => InsufficientPrivilegeError::new_err(display),
        "25006" => ReadOnlyTransactionError::new_err(display),
        "22P07" => DatumVersionMismatchError::new_err(display),
        "57P01" | "57P02" | "57P03" => AdminShutdownError::new_err(display),
        s if s.starts_with("23") => IntegrityError::new_err(display),
        _ => PostgresError::new_err(display),
    };
    attach_pg_error_attrs(
        &py_err,
        PgErrorAttrs {
            sqlstate: pg.sqlstate.as_str(),
            message: pg.message.as_str(),
            detail: pg.detail.as_deref(),
            hint: hint_override.as_deref().or(pg.hint.as_deref()),
            schema_name: pg.schema.as_deref(),
            table_name: pg.table.as_deref(),
            column_name: pg.column.as_deref(),
            constraint_name: pg.constraint.as_deref(),
            context: pg.context.as_deref(),
            op_tag: pg.op_tag.as_deref(),
            sql: pg.sql.as_deref(),
            position: pg.position,
            stmt_index: pg.stmt_index,
        },
    );
    py_err
}

pub fn wire_err_to_py(err: WireError) -> PyErr {
    match &err {
        WireError::AcquireTimeout(_) | WireError::ConnectTimeout(_) => {
            PoolTimeoutError::new_err(err.to_string())
        }
        WireError::ClientTimeout(_) => WireTimeoutError::new_err(err.to_string()),
        WireError::OutcomeUnknown(_) => OutcomeUnknownError::new_err(err.to_string()),
        WireError::TransactionAborted(_) => {
            let display = err.to_string();
            let py_err = InFailedSqlTransactionError::new_err(display.clone());
            attach_pg_error_attrs(
                &py_err,
                PgErrorAttrs {
                    sqlstate: "25P02",
                    message: &display,
                    detail: None,
                    hint: Some("Use tx.savepoint() around recoverable errors inside a transaction"),
                    schema_name: None,
                    table_name: None,
                    column_name: None,
                    constraint_name: None,
                    context: None,
                    op_tag: None,
                    sql: None,
                    position: None,
                    stmt_index: None,
                },
            );
            py_err
        }
        WireError::TooManyWaiters(_) => TooManyRequestsError::new_err(err.to_string()),
        WireError::SubtransactionLimit { .. } => SubtransactionLimitError::new_err(err.to_string()),
        WireError::Ir(IrError::UnsupportedServerVersion { .. })
        | WireError::UnsupportedFeature { .. } => {
            let display = err.to_string();
            let py_err = PostgresError::new_err(display.clone());
            attach_pg_error_attrs(
                &py_err,
                PgErrorAttrs {
                    sqlstate: "0A000",
                    message: &display,
                    detail: None,
                    hint: None,
                    schema_name: None,
                    table_name: None,
                    column_name: None,
                    constraint_name: None,
                    context: None,
                    op_tag: None,
                    sql: None,
                    position: None,
                    stmt_index: None,
                },
            );
            py_err
        }
        WireError::Postgres(pg) => pg_err_to_py(pg, err.to_string()),
        WireError::Io(_)
        | WireError::Protocol(_)
        | WireError::Codec(_)
        | WireError::InvalidDsn(_)
        | WireError::PoolerDetected(_) => WireTransportError::new_err(err.to_string()),
        WireError::Ir(_) => PyRuntimeError::new_err(err.to_string()),
    }
}
