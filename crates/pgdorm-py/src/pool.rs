//! PyO3 async connection pool (`RustPool`), pinned transaction (`RustTx`), and row hydration.

use std::sync::Arc;
use std::time::Duration;

use pgdorm_compiler::{compile_create_table, CompiledQuery};
use pgdorm_wire::{
    query_result_to_json_array, query_result_to_json_object, query_result_to_record_batch,
    AfterConnectHook, FlushHooks, IsolationLevel, PgConfig, PgConn, PgPool, PgRowStream, PgTx,
    PoolMode, TelemetrySink, TxOptions, WireError,
};
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use tokio::sync::Mutex as AsyncMutex;

use crate::arrow::{extract_arrow_batches, PyArrowStream};
use crate::convert::parse_pg_type;
use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::{hydrate_pipeline_results, hydrate_query_result};
use crate::listen::PyListener;
use crate::query::{flush_event_to_py, PyCompiledQuery, PyTraceRecorder};
use crate::schema::parse_table_def;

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

#[pymethods]
impl PyPool {
    #[staticmethod]
    #[pyo3(signature = (dsn, max_size=8, search_path=None, pool_mode="direct", prepared_statements=true, acquire_timeout=Some(30.0), max_lifetime=None, idle_timeout=None, test_before_acquire=false, application_name=None, after_connect=None))]
    #[allow(clippy::too_many_arguments)]
    fn connect<'py>(
        py: Python<'py>,
        dsn: String,
        max_size: usize,
        search_path: Option<String>,
        pool_mode: &str,
        prepared_statements: bool,
        acquire_timeout: Option<f64>,
        max_lifetime: Option<f64>,
        idle_timeout: Option<f64>,
        test_before_acquire: bool,
        application_name: Option<String>,
        after_connect: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mode = match pool_mode {
            "direct" => PoolMode::Direct,
            "transaction" => PoolMode::Transaction,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown pool_mode {other:?}: expected 'direct' or 'transaction'"
                )));
            }
        };
        let timeout_dur = parse_opt_duration("acquire_timeout", acquire_timeout)?;
        let max_lt_dur = parse_opt_duration("max_lifetime", max_lifetime)?;
        let idle_dur = parse_opt_duration("idle_timeout", idle_timeout)?;
        let hook: Option<AfterConnectHook> = match after_connect {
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
            let cfg = PgConfig::from_dsn(&dsn, search_path)
                .map_err(wire_err_to_py)?
                .with_pool_mode(mode)
                .with_prepared_statements(prepared_statements)
                .with_acquire_timeout(timeout_dur)
                .with_max_lifetime(max_lt_dur)
                .with_idle_timeout(idle_dur)
                .with_test_before_acquire(test_before_acquire)
                .with_application_name(application_name);
            let pool = PgPool::connect_with_hook(cfg, max_size, hook)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyPool { inner: pool })
        })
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
    fn pool_mode(&self) -> &'static str {
        self.inner.pool_mode().as_str()
    }

    #[getter]
    fn prepared_statements(&self) -> bool {
        self.inner.prepared_statements()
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

    #[pyo3(signature = (table_spec, schema_override=None))]
    fn create_table<'py>(
        &self,
        py: Python<'py>,
        table_spec: &Bound<'py, PyAny>,
        schema_override: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let table = parse_table_def(table_spec)?;
        let stmts = compile_create_table(&table, schema_override.as_deref());
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            for sql in &stmts {
                pool.execute_simple(sql).await.map_err(wire_err_to_py)?;
            }
            Ok(stmts)
        })
    }

    fn execute_ddl<'py>(&self, py: Python<'py>, ddl: PyCompiledDdl) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.execute_simple(&ddl.sql)
                .await
                .map_err(wire_err_to_py)?;
            Ok(())
        })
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
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res, hydrate_cls)
        })
    }

    #[pyo3(signature = (query, batch_size=1000, hydrate_cls=None))]
    fn open_stream<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        batch_size: usize,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if batch_size == 0 {
            return Err(PyValueError::new_err("batch_size must be >= 1"));
        }
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let stream = pool
                .open_stream(&query.inner, batch_size)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyRowStream {
                inner: Arc::new(AsyncMutex::new(RowStreamBackend::Pool(Box::new(stream)))),
                hydrate_cls,
            })
        })
    }

    #[pyo3(signature = (query, single_object=false))]
    fn execute_json<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            encode_json_bytes(res, single_object)
        })
    }

    fn execute_arrow<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            let batch = query_result_to_record_batch(&res).map_err(wire_err_to_py)?;
            Ok(PyArrowStream::from_single_batch(batch))
        })
    }

    #[pyo3(signature = (copy_sql, columns, batch_size=65536))]
    fn copy_to_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        columns: Vec<(String, String)>,
        batch_size: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut parsed_cols = Vec::with_capacity(columns.len());
        for (name, ty_str) in columns {
            parsed_cols.push((name, parse_pg_type(&ty_str)?));
        }
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let (schema, batches) = pool
                .copy_to_arrow(&copy_sql, &parsed_cols, batch_size)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyArrowStream::from_batches(schema, batches))
        })
    }

    #[pyo3(signature = (copy_sql, col_types, source, text_format=false, requires_pg19=false))]
    fn copy_from_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        col_types: Vec<String>,
        source: &Bound<'py, PyAny>,
        text_format: bool,
        requires_pg19: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut parsed_types = Vec::with_capacity(col_types.len());
        for ty_str in col_types {
            parsed_types.push(parse_pg_type(&ty_str)?);
        }
        let batches = extract_arrow_batches(source)?;
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.copy_from_arrow(
                &copy_sql,
                &parsed_types,
                &batches,
                text_format,
                requires_pg19,
            )
            .await
            .map_err(wire_err_to_py)
        })
    }

    #[pyo3(signature = (queries, hydrate_classes=None))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let compiled: Vec<CompiledQuery> = queries.into_iter().map(|q| q.inner).collect();
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let results = pool
                .query_pipeline(&compiled)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_pipeline_results(results, hydrate_classes)
        })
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

#[pyclass(name = "RustTx")]
pub struct PyTx {
    inner: Arc<AsyncMutex<PgTx>>,
}

#[pymethods]
impl PyTx {
    #[pyo3(signature = (query, hydrate_cls=None))]
    fn execute_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let res = guard
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res, hydrate_cls)
        })
    }

    #[pyo3(signature = (query, single_object=false))]
    fn execute_json<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let res = guard
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            encode_json_bytes(res, single_object)
        })
    }

    fn execute_arrow<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let res = guard
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            let batch = query_result_to_record_batch(&res).map_err(wire_err_to_py)?;
            Ok(PyArrowStream::from_single_batch(batch))
        })
    }

    #[pyo3(signature = (copy_sql, columns, batch_size=65536))]
    fn copy_to_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        columns: Vec<(String, String)>,
        batch_size: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut parsed_cols = Vec::with_capacity(columns.len());
        for (name, ty_str) in columns {
            parsed_cols.push((name, parse_pg_type(&ty_str)?));
        }
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let (schema, batches) = guard
                .copy_to_arrow(&copy_sql, &parsed_cols, batch_size)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyArrowStream::from_batches(schema, batches))
        })
    }

    #[pyo3(signature = (copy_sql, col_types, source, text_format=false, requires_pg19=false))]
    fn copy_from_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        col_types: Vec<String>,
        source: &Bound<'py, PyAny>,
        text_format: bool,
        requires_pg19: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut parsed_types = Vec::with_capacity(col_types.len());
        for ty_str in col_types {
            parsed_types.push(parse_pg_type(&ty_str)?);
        }
        let batches = extract_arrow_batches(source)?;
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard
                .copy_from_arrow(
                    &copy_sql,
                    &parsed_types,
                    &batches,
                    text_format,
                    requires_pg19,
                )
                .await
                .map_err(wire_err_to_py)
        })
    }

    #[pyo3(signature = (queries, commit=false, hydrate_classes=None))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        commit: bool,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let compiled: Vec<CompiledQuery> = queries.into_iter().map(|q| q.inner).collect();
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let results = guard
                .query_pipeline(&compiled, commit)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_pipeline_results(results, hydrate_classes)
        })
    }

    fn execute_ddl<'py>(&self, py: Python<'py>, ddl: PyCompiledDdl) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.execute_ddl(&ddl.sql).await.map_err(wire_err_to_py)
        })
    }

    fn savepoint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.savepoint().await.map_err(wire_err_to_py)
        })
    }

    fn release_savepoint<'py>(&self, py: Python<'py>, name: String) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.release_savepoint(&name).await.map_err(wire_err_to_py)
        })
    }

    fn rollback_to_savepoint<'py>(
        &self,
        py: Python<'py>,
        name: String,
    ) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard
                .rollback_to_savepoint(&name)
                .await
                .map_err(wire_err_to_py)
        })
    }

    #[pyo3(signature = (query, batch_size=1000, hydrate_cls=None))]
    fn open_stream<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        batch_size: usize,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if batch_size == 0 {
            return Err(PyValueError::new_err("batch_size must be >= 1"));
        }
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            {
                let mut guard = tx.lock().await;
                guard
                    .start_stream(&query.inner)
                    .await
                    .map_err(wire_err_to_py)?;
            }
            Ok(PyRowStream {
                inner: Arc::new(AsyncMutex::new(RowStreamBackend::Tx { tx, batch_size })),
                hydrate_cls,
            })
        })
    }

    fn commit<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.commit().await.map_err(wire_err_to_py)
        })
    }

    fn rollback<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.rollback().await.map_err(wire_err_to_py)
        })
    }
}

enum RowStreamBackend {
    Pool(Box<PgRowStream>),
    Tx {
        tx: Arc<AsyncMutex<PgTx>>,
        batch_size: usize,
    },
    Closed,
}

#[pyclass(name = "RustRowStream")]
pub struct PyRowStream {
    inner: Arc<AsyncMutex<RowStreamBackend>>,
    hydrate_cls: Option<Py<PyAny>>,
}

impl Drop for PyRowStream {
    fn drop(&mut self) {
        if let Ok(mut guard) = self.inner.try_lock() {
            if let RowStreamBackend::Pool(ref mut s) = *guard {
                s.close();
            }
            *guard = RowStreamBackend::Closed;
        }
    }
}

#[pymethods]
impl PyRowStream {
    fn next_batch<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let inner = Arc::clone(&self.inner);
        let hydrate_cls = self.hydrate_cls.as_ref().map(|c| c.clone_ref(py));
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut backend = inner.lock().await;
            let batch_opt = match &mut *backend {
                RowStreamBackend::Pool(s) => s.next_batch().await.map_err(wire_err_to_py)?,
                RowStreamBackend::Tx { tx, batch_size } => {
                    let mut guard = tx.lock().await;
                    guard
                        .next_stream_batch(*batch_size)
                        .await
                        .map_err(wire_err_to_py)?
                }
                RowStreamBackend::Closed => None,
            };
            match batch_opt {
                None => Ok(Python::attach(|py| py.None())),
                Some(res) => {
                    let pair = hydrate_query_result(res, hydrate_cls)?;
                    Python::attach(|py| {
                        let rows = pair.bind(py).get_item(0)?.unbind();
                        Ok(rows)
                    })
                }
            }
        })
    }

    fn close<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let inner = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut backend = inner.lock().await;
            match std::mem::replace(&mut *backend, RowStreamBackend::Closed) {
                RowStreamBackend::Pool(mut s) => s.close(),
                RowStreamBackend::Tx { tx, .. } => {
                    let mut guard = tx.lock().await;
                    let _ = guard.drain_active_stream().await;
                }
                RowStreamBackend::Closed => {}
            }
            Ok(())
        })
    }
}

fn encode_json_bytes(res: pgdorm_wire::QueryResult, single_object: bool) -> PyResult<Py<PyAny>> {
    if single_object && res.rows.len() != 1 {
        return Err(PyLookupError::new_err(format!(
            "Expected exactly 1 row, got {}",
            res.rows.len()
        )));
    }
    let bytes = if single_object {
        query_result_to_json_object(&res).map_err(wire_err_to_py)?
    } else {
        query_result_to_json_array(&res).map_err(wire_err_to_py)?
    };
    Python::attach(|py| Ok(PyBytes::new(py, &bytes).into_any().unbind()))
}
