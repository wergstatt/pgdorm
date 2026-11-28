//! Pinned transaction (`RustTx`) and incremental row stream (`RustRowStream`) PyO3 bindings.

use std::sync::Arc;

use pgdorm_compiler::CompiledQuery;
use pgdorm_wire::{
    query_result_to_json_array, query_result_to_json_object, query_result_to_record_batch,
    PgRowStream, PgTx,
};
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use tokio::sync::Mutex as AsyncMutex;

use crate::arrow::{extract_arrow_batches, PyArrowStream};
use crate::convert::parse_pg_type;
use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::{hydrate_pipeline_results, hydrate_query_result};
use crate::query::PyCompiledQuery;

#[pyclass(name = "RustTx")]
pub struct PyTx {
    pub(super) inner: Arc<AsyncMutex<PgTx>>,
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

pub(super) enum RowStreamBackend {
    Pool(Box<PgRowStream>),
    Tx {
        tx: Arc<AsyncMutex<PgTx>>,
        batch_size: usize,
    },
    Closed,
}

#[pyclass(name = "RustRowStream")]
pub struct PyRowStream {
    pub(super) inner: Arc<AsyncMutex<RowStreamBackend>>,
    pub(super) hydrate_cls: Option<Py<PyAny>>,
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

pub(super) fn encode_json_bytes(
    res: pgdorm_wire::QueryResult,
    single_object: bool,
) -> PyResult<Py<PyAny>> {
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
