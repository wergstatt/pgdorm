//! PyO3 async connection pool (`RustPool`), pinned transaction (`RustTx`), and row hydration.

mod exec;
mod tx;
use exec::{parse_opt_duration, split_search_path, ExecTarget, PySearchPath};
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
pub use tx::{PyRowStream, PyTx};
type PyAnyFut = Pin<Box<dyn Future<Output = PyResult<Py<PyAny>>> + Send>>;

use pgdorm_wire::{
    AfterConnectHook, FlushHooks, IsolationLevel, PasswordProvider, PgConfig, PgConn, PgPool,
    PoolMode, TelemetrySink, TxOptions, WireError,
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;
use tokio::sync::Mutex as AsyncMutex;

use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::hydrate_query_result;
use crate::listen::PyListener;
use crate::query::PyCompiledQuery;
use crate::telemetry::{active_traces, PyPoolStats, PyWireFlush};

#[derive(FromPyObject)]
struct PyConnectSpec {
    dsn: String,
    #[pyo3(default = 8)]
    max_size: usize,
    #[pyo3(default)]
    search_path: Option<PySearchPath>,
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
    #[pyo3(default)]
    oauth_token: Option<Py<PyAny>>,
}

/// Single physical connection handle exposed transiently to `after_connect` callbacks.
#[pyclass(name = "RustSession")]
pub struct PySession {
    conn: Arc<AsyncMutex<Option<PgConn>>>,
    pool_id: usize,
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
                    let mut pairs = match conn
                        .query_pipeline_with_probes(
                            prefix,
                            &[item],
                            suffix,
                            &hooks,
                            rollback_on_err,
                        )
                        .await
                    {
                        Ok(pairs) => pairs,
                        Err(pe) => {
                            for completed in pe.completed_probes {
                                if completed.user_idx == 0 {
                                    attached
                                        .record_outcome(completed.outcome, completed.rows_affected);
                                }
                            }
                            return Err(wire_err_to_py(pe.error));
                        }
                    };
                    let (qr, outcome) = pairs.remove(0);
                    attached.record_outcome(outcome, qr.rows_affected);
                    qr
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

#[pyclass(name = "RustPool")]
pub struct PyPool {
    inner: PgPool,
}

impl PyPool {
    fn target(&self, py: Python<'_>) -> PyResult<ExecTarget> {
        let traces = active_traces(py, Some(self.inner.pool_id()))?;
        Ok(ExecTarget::pool(self.inner.clone(), traces))
    }
}

fn parse_secret_option(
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

fn wrap_after_connect(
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
                )))
            }
        };
        let timeout_dur = parse_opt_duration("acquire_timeout", opts.acquire_timeout)?;
        let max_lt_dur = parse_opt_duration("max_lifetime", opts.max_lifetime)?;
        let idle_dur = parse_opt_duration("idle_timeout", opts.idle_timeout)?;
        let (password_override, password_provider) =
            parse_secret_option(py, opts.password, "password")?;
        let (oauth_token_override, oauth_token_provider) =
            parse_secret_option(py, opts.oauth_token, "oauth_token")?;
        let hook = wrap_after_connect(py, opts.after_connect)?;

        let (sp_single, sp_multi) = split_search_path(opts.search_path);
        crate::spawn_py_future(py, async move {
            let mut cfg = PgConfig::from_dsn(&dsn, sp_single).map_err(wire_err_to_py)?;
            cfg.search_path_schemas = sp_multi;
            let mut cfg = cfg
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
                .with_password_provider(password_provider)
                .with_oauth_token(oauth_token_override)
                .with_oauth_token_provider(oauth_token_provider);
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

    #[pyo3(signature = (callback=None))]
    fn set_telemetry_callback(&self, callback: Option<Py<PyAny>>) {
        let sink: Option<TelemetrySink> = callback.map(|cb| {
            let cb = Arc::new(cb);
            Arc::new(move |ev: &pgdorm_wire::WireFlushEvent| {
                let py_ev = PyWireFlush::from_event(ev);
                Python::attach(|py| {
                    if let Err(err) = cb.bind(py).call1((py_ev,)) {
                        err.write_unraisable(py, Some(cb.bind(py)));
                    }
                });
            }) as TelemetrySink
        });
        self.inner.set_telemetry_sink(sink);
    }

    fn stats(&self) -> PyPoolStats {
        self.inner.stats().into()
    }

    #[getter]
    pub(crate) fn pool_id(&self) -> usize {
        self.inner.pool_id()
    }

    #[pyo3(signature = (query))]
    fn execute_compiled_silent<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        crate::spawn_py_future(py, async move {
            let res = pool
                .query_compiled_silent(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res, None)
        })
    }

    fn execute_ddl<'py>(&self, py: Python<'py>, ddl: PyCompiledDdl) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?.execute_ddl(py, ddl)
    }

    /// Whitebox test helper: leave a checked-out connection inside an unclosed tx (`tx_status='T'`)
    /// so `PooledConn::drop` hygiene can be verified without exposing raw SQL execution.
    fn _debug_leave_conn_in_tx<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        crate::spawn_py_future(py, async move {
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
        self.target(py)?.execute_compiled(py, query, hydrate_cls)
    }

    #[pyo3(signature = (query, batch_size=1000, hydrate_cls=None))]
    fn open_stream<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        batch_size: usize,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?
            .open_stream(py, query, batch_size, hydrate_cls)
    }

    #[pyo3(signature = (query, single_object=false, server_mode=false))]
    fn execute_json<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
        server_mode: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?
            .execute_json(py, query, single_object, server_mode, false)
    }

    #[pyo3(signature = (queries, hydrate_classes=None))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?
            .execute_pipeline(py, queries, false, hydrate_classes)
    }

    #[pyo3(signature = (query, disable_seqscan=true, analyze=false, buffers=false, generic_plan=false))]
    fn explain_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        crate::spawn_py_future(py, async move {
            pool.explain_compiled(
                &query.inner,
                disable_seqscan,
                analyze,
                buffers,
                generic_plan,
            )
            .await
            .map_err(wire_err_to_py)
        })
    }

    #[pyo3(signature = (channels, auto_reconnect=false))]
    fn listen<'py>(
        &self,
        py: Python<'py>,
        channels: Vec<String>,
        auto_reconnect: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        crate::spawn_py_future(py, async move {
            let listener = pool
                .listen(&channels, auto_reconnect)
                .await
                .map_err(wire_err_to_py)?;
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
        crate::spawn_py_future(py, async move {
            let tx = pool.begin(opts).await.map_err(wire_err_to_py)?;
            let pool_id = tx.pool_id();
            Ok(PyTx {
                inner: Arc::new(AsyncMutex::new(tx)),
                pool_id,
            })
        })
    }
}
