//! PyO3 async connection pool (`RustPool`), pinned transaction (`RustTx`), and row hydration.

use std::sync::Arc;

use pgdorm_compiler::{compile_create_table, CompiledQuery};
use pgdorm_wire::{IsolationLevel, PgConfig, PgPool, PgTx, PoolMode, TxOptions, WireError};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use tokio::sync::Mutex as AsyncMutex;

use crate::convert::value_to_py;
use crate::query::{PyCompiledQuery, PyTraceRecorder};
use crate::schema::parse_table_def;

pyo3::create_exception!(_pgdorm, SubtransactionLimitError, PyRuntimeError);
pyo3::create_exception!(_pgdorm, RetryablePgError, PyRuntimeError);

pub fn wire_err_to_py(err: WireError) -> PyErr {
    match &err {
        WireError::SubtransactionLimit { .. } => SubtransactionLimitError::new_err(err.to_string()),
        _ if err.is_retryable() => RetryablePgError::new_err(err.to_string()),
        _ => PyRuntimeError::new_err(err.to_string()),
    }
}

#[pyclass(name = "RustPool")]
pub struct PyPool {
    inner: PgPool,
}

#[pymethods]
impl PyPool {
    #[staticmethod]
    #[pyo3(signature = (dsn, max_size=8, search_path=None, pool_mode="direct", prepared_statements=true))]
    fn connect<'py>(
        py: Python<'py>,
        dsn: String,
        max_size: usize,
        search_path: Option<String>,
        pool_mode: &str,
        prepared_statements: bool,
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
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let cfg = PgConfig::from_dsn(&dsn, search_path)
                .map_err(wire_err_to_py)?
                .with_pool_mode(mode)
                .with_prepared_statements(prepared_statements);
            let pool = PgPool::connect(cfg, max_size)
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

    #[pyo3(signature = (table_spec, schema_override=None))]
    fn create_table<'py>(
        &self,
        py: Python<'py>,
        table_spec: &Bound<'py, PyDict>,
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

    fn execute_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.execute_simple(&sql).await.map_err(wire_err_to_py)?;
            Ok(())
        })
    }

    fn execute_compiled<'py>(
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
            hydrate_query_result(res)
        })
    }

    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let compiled: Vec<CompiledQuery> = queries.into_iter().map(|q| q.inner).collect();
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let results = pool
                .query_pipeline(&compiled)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_pipeline_results(results)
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

    fn query_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool.query_raw(&sql).await.map_err(wire_err_to_py)?;
            hydrate_query_result(res)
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
    fn execute_compiled<'py>(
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
            hydrate_query_result(res)
        })
    }

    #[pyo3(signature = (queries, commit=false))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        commit: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let compiled: Vec<CompiledQuery> = queries.into_iter().map(|q| q.inner).collect();
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let results = guard
                .query_pipeline(&compiled, commit)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_pipeline_results(results)
        })
    }

    fn query_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let res = guard.query_raw(&sql).await.map_err(wire_err_to_py)?;
            hydrate_query_result(res)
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

fn hydrate_pipeline_results(results: Vec<pgdorm_wire::QueryResult>) -> PyResult<Py<PyAny>> {
    Python::attach(|py| {
        let out = PyList::empty(py);
        for res in results {
            out.append(hydrate_query_result_with_py(py, res)?)?;
        }
        Ok(out.into_any().unbind())
    })
}

fn hydrate_query_result(res: pgdorm_wire::QueryResult) -> PyResult<Py<PyAny>> {
    Python::attach(|py| hydrate_query_result_with_py(py, res))
}

fn hydrate_query_result_with_py(
    py: Python<'_>,
    res: pgdorm_wire::QueryResult,
) -> PyResult<Py<PyAny>> {
    let mut py_rows = Vec::with_capacity(res.rows.len());
    let ncols = res.columns.len();
    for row in &res.rows {
        let mut cols = Vec::with_capacity(ncols);
        for i in 0..ncols {
            let val = row.decode_col(i).map_err(wire_err_to_py)?;
            cols.push(value_to_py(py, val)?);
        }
        py_rows.push(PyTuple::new(py, cols)?.into_any().unbind());
    }
    let rows_list = PyList::new(py, py_rows)?;
    Ok(PyTuple::new(
        py,
        [
            rows_list.into_any().unbind(),
            res.rows_affected.into_pyobject(py)?.into_any().unbind(),
        ],
    )?
    .into_any()
    .unbind())
}
