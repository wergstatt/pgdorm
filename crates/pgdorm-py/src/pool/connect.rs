//! Pool connection option adapters (`password`/`oauth_token` providers and `after_connect` session).

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use pgdorm_wire::{AfterConnectHook, FlushHooks, PasswordProvider, PgConn, WireError};
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use tokio::sync::Mutex as AsyncMutex;

use crate::errors::wire_err_to_py;
use crate::hydrate::hydrate_query_result;
use crate::pool::exec::finish_single_probe;
use crate::query::PyCompiledQuery;
use crate::telemetry::active_traces;

type PyAnyFut = Pin<Box<dyn Future<Output = PyResult<Py<PyAny>>> + Send>>;

/// Single physical connection handle exposed transiently to `after_connect` callbacks.
#[pyclass(name = "RustSession")]
pub struct PySession {
    pub(super) conn: Arc<AsyncMutex<Option<PgConn>>>,
    pub(super) pool_id: usize,
}

#[pymethods]
impl PySession {
    #[getter]
    fn pool_id(&self) -> usize {
        self.pool_id
    }

    #[pyo3(signature = (query))]
    fn execute_compiled_silent<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        let slot = Arc::clone(&self.conn);
        crate::spawn_py_future(py, async move {
            let mut guard = slot.lock().await;
            let conn = guard.as_mut().ok_or_else(|| {
                wire_err_to_py(WireError::Protocol("after_connect session closed".into()))
            })?;
            let res = conn
                .query_compiled(&query.inner, &FlushHooks::default())
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res, None)
        })
    }

    #[pyo3(signature = (query, hydrate_cls=None))]
    fn execute_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let slot = Arc::clone(&self.conn);
        let hooks = FlushHooks::with_traces(active_traces(py, Some(self.pool_id))?);
        crate::spawn_py_future(py, async move {
            let mut guard = slot.lock().await;
            let conn = guard.as_mut().ok_or_else(|| {
                wire_err_to_py(WireError::Protocol("after_connect session closed".into()))
            })?;
            let res = if let Some(attached) = &query.probe {
                if let Some(wp) = attached.to_wire_probe() {
                    let item = pgdorm_wire::ProbedQuery {
                        query: query.inner,
                        probe: Some(wp),
                    };
                    let (prefix, suffix, rollback_on_err) = if conn.is_idle() {
                        (
                            vec![(
                                pgdorm_wire::tx::control_query("BEGIN".to_owned()),
                                pgdorm_wire::conn::probe::SlotKind::WrapperControl,
                            )],
                            vec![(
                                pgdorm_wire::tx::control_query("COMMIT".to_owned()),
                                pgdorm_wire::conn::probe::SlotKind::WrapperControl,
                            )],
                            true,
                        )
                    } else {
                        (Vec::new(), Vec::new(), false)
                    };
                    let res = conn
                        .query_pipeline_with_probes(
                            prefix,
                            &[item],
                            suffix,
                            &hooks,
                            rollback_on_err,
                        )
                        .await;
                    finish_single_probe(attached, res)?
                } else {
                    let qr = conn
                        .query_compiled(&query.inner, &hooks)
                        .await
                        .map_err(wire_err_to_py)?;
                    attached
                        .record_outcome(pgdorm_wire::WireProbeOutcome::Skipped, qr.rows_affected);
                    qr
                }
            } else {
                conn.query_compiled(&query.inner, &hooks)
                    .await
                    .map_err(wire_err_to_py)?
            };
            hydrate_query_result(res, hydrate_cls)
        })
    }
}

pub(super) fn parse_secret_option(
    py: Python<'_>,
    secret: Option<Py<PyAny>>,
    name: &'static str,
) -> PyResult<(Option<String>, Option<PasswordProvider>)> {
    let Some(secret_obj) = secret else {
        return Ok((None, None));
    };
    let bound = secret_obj.bind(py);
    if bound.is_instance_of::<PyString>() {
        return Ok((Some(bound.extract::<String>()?), None));
    }
    if !bound.is_callable() {
        return Err(PyTypeError::new_err(format!(
            "{name} must be a str, a callable returning str or Awaitable[str], or None"
        )));
    }
    let locals = pyo3_async_runtimes::tokio::get_current_locals(py)?;
    let provider: PasswordProvider = Arc::new(move || {
        let cb = Python::attach(|py| secret_obj.clone_ref(py));
        let locals = locals.clone();
        Box::pin(async move {
            let step: Result<String, PyAnyFut> = Python::attach(|py| {
                let res = cb.bind(py).call0()?;
                if res.is_instance_of::<PyString>() {
                    return Ok(Ok(res.extract::<String>()?));
                }
                let fut = pyo3_async_runtimes::into_future_with_locals(&locals, res)?;
                Ok(Err(Box::pin(fut) as PyAnyFut))
            })
            .map_err(|e: PyErr| WireError::Protocol(format!("{name} provider failed: {e}")))?;
            match step {
                Ok(s) => Ok(s),
                Err(fut) => {
                    let awaited = fut
                        .await
                        .map_err(|e| WireError::Protocol(format!("{name} provider failed: {e}")))?;
                    Python::attach(|py| awaited.extract::<String>(py)).map_err(|e| {
                        WireError::Protocol(format!("{name} provider must return str: {e}"))
                    })
                }
            }
        })
    });
    Ok((None, Some(provider)))
}

pub(super) fn wrap_after_connect(
    py: Python<'_>,
    after_connect: Option<Py<PyAny>>,
) -> PyResult<Option<AfterConnectHook>> {
    let Some(cb) = after_connect else {
        return Ok(None);
    };
    let locals = pyo3_async_runtimes::tokio::get_current_locals(py)?;
    Ok(Some(Arc::new(move |conn: PgConn| {
        let cb = Python::attach(|py| cb.clone_ref(py));
        let locals = locals.clone();
        Box::pin(async move {
            let pool_id = conn.pool_id();
            let slot = Arc::new(AsyncMutex::new(Some(conn)));
            let fut = Python::attach(|py| -> PyResult<_> {
                let py_sess = Py::new(
                    py,
                    PySession {
                        conn: Arc::clone(&slot),
                        pool_id,
                    },
                )?;
                let coro = cb.bind(py).call1((py_sess,))?;
                pyo3_async_runtimes::into_future_with_locals(&locals, coro)
            })
            .map_err(|e| WireError::Protocol(format!("after_connect failed: {e}")))?;
            fut.await
                .map_err(|e| WireError::Protocol(format!("after_connect failed: {e}")))?;
            let conn =
                slot.lock().await.take().ok_or_else(|| {
                    WireError::Protocol("after_connect dropped connection".into())
                })?;
            Ok(conn)
        })
    })))
}
