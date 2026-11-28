//! PyO3 async connection pool (`RustPool`), pinned transaction (`RustTx`), and row hydration.

mod exec;
mod tx;
use exec::ExecTarget;
pub use tx::{PyRowStream, PyTx};

use std::sync::Arc;
use std::time::Duration;

use pgdorm_wire::{
    AfterConnectHook, FlushHooks, IsolationLevel, PasswordProvider, PgConfig, PgConn, PgPool,
    PoolMode, TelemetrySink, TxOptions, WireError,
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use tokio::sync::Mutex as AsyncMutex;

use crate::convert::PyPgTypeArg;
use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::hydrate_query_result;
use crate::listen::PyListener;
use crate::query::{flush_event_to_py, PyCompiledQuery, PyTraceRecorder};

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct PyConnectSpec {
    dsn: String,
    #[pyo3(default = 8)]
    max_size: usize,
    #[pyo3(default)]
    search_path: Option<String>,
    #[pyo3(default = "direct".to_string())]
    pool_mode: String,
    #[pyo3(default = true)]
    prepared_statements: bool,
    #[pyo3(default = 1)]
    prepare_threshold: u32,
    #[pyo3(default = Some(30.0))]
    acquire_timeout: Option<f64>,
    #[pyo3(default)]
    max_waiting: Option<usize>,
    #[pyo3(default)]
    max_queries: Option<u64>,
    #[pyo3(default)]
    max_lifetime: Option<f64>,
    #[pyo3(default)]
    idle_timeout: Option<f64>,
    #[pyo3(default)]
    test_before_acquire: bool,
    #[pyo3(default)]
    application_name: Option<String>,
    #[pyo3(default)]
    after_connect: Option<Py<PyAny>>,
    #[pyo3(default)]
    password: Option<Py<PyAny>>,
}

fn parse_opt_duration(name: &str, secs: Option<f64>) -> PyResult<Option<Duration>> {
    match secs {
        None => Ok(None),
        Some(s) if s.is_finite() && s > 0.0 => Ok(Some(Duration::from_secs_f64(s))),
        Some(bad) => Err(PyValueError::new_err(format!(
            "{name} must be a positive finite number or None, got {bad}"
        ))),
    }
}

/// Single physical connection handle exposed transiently to `after_connect` callbacks.
#[pyclass(name = "RustSession")]
pub struct PySession {
    conn: Arc<AsyncMutex<Option<PgConn>>>,
}

#[pymethods]
impl PySession {
    #[pyo3(signature = (query, hydrate_cls=None))]
    fn execute_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let slot = Arc::clone(&self.conn);
        let compiled = query.inner;
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = slot.lock().await;
            let conn = guard.as_mut().ok_or_else(|| {
                wire_err_to_py(WireError::Protocol("after_connect session closed".into()))
            })?;
            let res = conn
                .query_compiled(&compiled, &FlushHooks::default())
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res, hydrate_cls)
        })
    }
}

#[pyclass(name = "RustPool")]
pub struct PyPool {
    inner: PgPool,
}

impl PyPool {
    fn target(&self) -> ExecTarget {
        ExecTarget::Pool(self.inner.clone())
    }
}

#[pymethods]
impl PyPool {
    #[staticmethod]
    fn connect<'py>(py: Python<'py>, opts: PyConnectSpec) -> PyResult<Bound<'py, PyAny>> {
        let dsn = opts.dsn;
        let mode = match opts.pool_mode.as_str() {
            "direct" => PoolMode::Direct,
            "transaction" => PoolMode::Transaction,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown pool_mode {other:?}: expected 'direct' or 'transaction'"
                )));
            }
        };
        let timeout_dur = parse_opt_duration("acquire_timeout", opts.acquire_timeout)?;
        let max_lt_dur = parse_opt_duration("max_lifetime", opts.max_lifetime)?;
        let idle_dur = parse_opt_duration("idle_timeout", opts.idle_timeout)?;

        let mut password_override: Option<String> = None;
        let mut password_provider: Option<PasswordProvider> = None;
        if let Some(pw_obj) = opts.password {
            let bound = pw_obj.bind(py);
            if bound.is_instance_of::<PyString>() {
                password_override = Some(bound.extract::<String>()?);
            } else if bound.is_callable() {
                let locals = pyo3_async_runtimes::tokio::get_current_locals(py)?;
                password_provider = Some(Arc::new(move || {
                    let cb = Python::attach(|py| pw_obj.clone_ref(py));
                    let locals = locals.clone();
                    Box::pin(async move {
                        enum PwStep {
                            Ready(String),
                            Await(
                                std::pin::Pin<
                                    Box<
                                        dyn std::future::Future<Output = PyResult<Py<PyAny>>>
                                            + Send,
                                    >,
                                >,
                            ),
                        }
                        let step = Python::attach(|py| -> PyResult<PwStep> {
                            let res = cb.bind(py).call0()?;
                            if res.is_instance_of::<PyString>() {
                                return Ok(PwStep::Ready(res.extract::<String>()?));
                            }
                            let fut = pyo3_async_runtimes::into_future_with_locals(&locals, res)?;
                            Ok(PwStep::Await(Box::pin(fut)))
                        })
                        .map_err(|e| {
                            WireError::Protocol(format!("password provider failed: {e}"))
                        })?;
                        match step {
                            PwStep::Ready(s) => Ok(s),
                            PwStep::Await(fut) => {
                                let awaited = fut.await.map_err(|e| {
                                    WireError::Protocol(format!("password provider failed: {e}"))
                                })?;
                                Python::attach(|py| awaited.extract::<String>(py)).map_err(|e| {
                                    WireError::Protocol(format!(
                                        "password provider must return str: {e}"
                                    ))
                                })
                            }
                        }
                    })
                }));
            } else {
                return Err(PyTypeError::new_err(
                    "password must be a str, a callable returning str or Awaitable[str], or None",
                ));
            }
        }

        let hook: Option<AfterConnectHook> = match opts.after_connect {
            None => None,
            Some(cb) => {
                let locals = pyo3_async_runtimes::tokio::get_current_locals(py)?;
                Some(Arc::new(move |conn: PgConn| {
                    let cb = Python::attach(|py| cb.clone_ref(py));
                    let locals = locals.clone();
                    Box::pin(async move {
                        let slot = Arc::new(AsyncMutex::new(Some(conn)));
                        let fut = Python::attach(|py| -> PyResult<_> {
                            let py_sess = Py::new(
                                py,
                                PySession {
                                    conn: Arc::clone(&slot),
                                },
                            )?;
                            let coro = cb.bind(py).call1((py_sess,))?;
                            pyo3_async_runtimes::into_future_with_locals(&locals, coro)
                        })
                        .map_err(|e| WireError::Protocol(format!("after_connect failed: {e}")))?;
                        fut.await.map_err(|e| {
                            WireError::Protocol(format!("after_connect failed: {e}"))
                        })?;
                        let conn = slot.lock().await.take().ok_or_else(|| {
                            WireError::Protocol("after_connect dropped connection".into())
                        })?;
                        Ok(conn)
                    })
                }))
            }
        };
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut cfg = PgConfig::from_dsn(&dsn, opts.search_path)
                .map_err(wire_err_to_py)?
                .with_pool_mode(mode)
                .with_prepared_statements(opts.prepared_statements)
                .with_prepare_threshold(opts.prepare_threshold)
                .with_acquire_timeout(timeout_dur)
                .with_max_waiting(opts.max_waiting)
                .with_max_queries(opts.max_queries)
                .with_max_lifetime(max_lt_dur)
                .with_idle_timeout(idle_dur)
                .with_test_before_acquire(opts.test_before_acquire)
                .with_application_name(opts.application_name)
                .with_password_provider(password_provider);
            if let Some(pw) = password_override {
                cfg = cfg.with_password(pw);
            }
            let pool = PgPool::connect_with_hook(cfg, opts.max_size, hook)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyPool { inner: pool })
        })
    }

    #[getter]
    fn server_version(&self) -> &str {
        self.inner.server_version()
    }

    #[getter]
    fn server_version_num(&self) -> u32 {
        self.inner.capabilities().server_version_num()
    }

    #[getter]
    fn is_pg19(&self) -> bool {
        self.inner.capabilities().is_pg19_or_newer()
    }

    #[getter]
    fn tls_active(&self) -> bool {
        self.inner.tls_active()
    }

    #[getter]
    fn channel_binding(&self) -> bool {
        self.inner.channel_binding_used()
    }

    #[getter]
    fn pool_mode(&self) -> &'static str {
        self.inner.pool_mode().as_str()
    }

    #[getter]
    fn prepared_statements(&self) -> bool {
        self.inner.prepared_statements()
    }

    fn drain(&self) {
        self.inner.drain();
    }

    fn close(&self) {
        self.inner.close();
    }

    #[pyo3(signature = (recorder=None))]
    fn set_observer(&self, recorder: Option<PyTraceRecorder>) -> Option<PyTraceRecorder> {
        self.inner
            .set_observer(recorder.map(|r| r.inner))
            .map(|inner| PyTraceRecorder { inner })
    }

    #[pyo3(signature = (callback=None))]
    fn set_telemetry_callback(&self, callback: Option<Py<PyAny>>) {
        let sink: Option<TelemetrySink> = callback.map(|cb| {
            let cb = Arc::new(cb);
            Arc::new(move |ev: &pgdorm_wire::WireFlushEvent| {
                Python::attach(|py| match flush_event_to_py(py, ev) {
                    Ok(dict) => {
                        if let Err(err) = cb.bind(py).call1((dict,)) {
                            err.write_unraisable(py, Some(cb.bind(py)));
                        }
                    }
                    Err(err) => err.write_unraisable(py, None),
                });
            }) as TelemetrySink
        });
        self.inner.set_telemetry_sink(sink);
    }

    fn stats(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        let s = self.inner.stats();
        let d = PyDict::new(py);
        d.set_item("max_size", s.max_size)?;
        d.set_item("connections_idle", s.connections_idle)?;
        d.set_item("connections_in_use", s.connections_in_use)?;
        d.set_item("connections_opened", s.connections_opened)?;
        d.set_item("connections_closed", s.connections_closed)?;
        d.set_item("queries_executed", s.queries_executed)?;
        d.set_item("rtts_total", s.rtts_total)?;
        d.set_item("prepared_hits", s.prepared_hits)?;
        d.set_item("prepared_misses", s.prepared_misses)?;
        d.set_item("errors_total", s.errors_total)?;
        d.set_item("acquire_wait_us_total", s.acquire_wait_us_total)?;
        Ok(d.into_any().unbind())
    }

    fn execute_ddl<'py>(&self, py: Python<'py>, ddl: PyCompiledDdl) -> PyResult<Bound<'py, PyAny>> {
        self.target().execute_ddl(py, ddl)
    }

    /// Whitebox test helper: leave a checked-out connection inside an unclosed tx (`tx_status='T'`)
    /// so `PooledConn::drop` hygiene can be verified without exposing raw SQL execution.
    fn _debug_leave_conn_in_tx<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.execute_simple("BEGIN").await.map_err(wire_err_to_py)?;
            Ok(())
        })
    }

    #[pyo3(signature = (query, hydrate_cls=None))]
    fn execute_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target().execute_compiled(py, query, hydrate_cls)
    }

    #[pyo3(signature = (query, batch_size=1000, hydrate_cls=None))]
    fn open_stream<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        batch_size: usize,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .open_stream(py, query, batch_size, hydrate_cls)
    }

    #[pyo3(signature = (query, single_object=false))]
    fn execute_json<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target().execute_json(py, query, single_object)
    }

    fn execute_arrow<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target().execute_arrow(py, query)
    }

    #[pyo3(signature = (copy_sql, columns, batch_size=65536))]
    fn copy_to_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        columns: Vec<(String, PyPgTypeArg)>,
        batch_size: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .copy_to_arrow(py, copy_sql, columns, batch_size)
    }

    #[pyo3(signature = (copy_sql, col_types, source, text_format=false, requires_pg19=false))]
    fn copy_from_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        col_types: Vec<PyPgTypeArg>,
        source: &Bound<'py, PyAny>,
        text_format: bool,
        requires_pg19: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .copy_from_arrow(py, copy_sql, col_types, source, text_format, requires_pg19)
    }

    #[pyo3(signature = (queries, hydrate_classes=None))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .execute_pipeline(py, queries, false, hydrate_classes)
    }

    #[pyo3(signature = (query, disable_seqscan=true, analyze=false, buffers=false))]
    fn explain_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.explain_compiled(&query.inner, disable_seqscan, analyze, buffers)
                .await
                .map_err(wire_err_to_py)
        })
    }

    fn listen<'py>(&self, py: Python<'py>, channels: Vec<String>) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let listener = pool.listen(&channels).await.map_err(wire_err_to_py)?;
            Ok(PyListener::new(listener))
        })
    }

    #[pyo3(signature = (isolation=None, read_only=false, deferrable=false, local_settings=None, max_savepoints=64))]
    fn begin<'py>(
        &self,
        py: Python<'py>,
        isolation: Option<String>,
        read_only: bool,
        deferrable: bool,
        local_settings: Option<Vec<(String, String)>>,
        max_savepoints: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let iso = match isolation.as_deref() {
            None => None,
            Some("read_committed") => Some(IsolationLevel::ReadCommitted),
            Some("repeatable_read") => Some(IsolationLevel::RepeatableRead),
            Some("serializable") => Some(IsolationLevel::Serializable),
            Some(other) => {
                return Err(PyValueError::new_err(format!(
                    "unknown isolation level: {other}"
                )))
            }
        };
        let opts = TxOptions {
            isolation: iso,
            read_only,
            deferrable,
            local_settings: local_settings.unwrap_or_default(),
            max_savepoints,
        };
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let tx = pool.begin(opts).await.map_err(wire_err_to_py)?;
            Ok(PyTx {
                inner: Arc::new(AsyncMutex::new(tx)),
            })
        })
    }
}
