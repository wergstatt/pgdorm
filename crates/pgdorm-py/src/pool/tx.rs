//! Pinned transaction (`RustTx`) and incremental row stream (`RustRowStream`) PyO3 bindings.

use std::sync::Arc;

use pgdorm_wire::{ExplainOptions, PgRowStream, PgTx, TraceRecorder};
use pyo3::prelude::*;
use pyo3::types::PyList;
use tokio::sync::Mutex as AsyncMutex;

use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::hydrate_query_rows;
use crate::pool::exec::ExecTarget;
use crate::query::PyCompiledQuery;
use crate::telemetry::active_traces;

#[pyclass(name = "RustTx")]
pub struct PyTx {
    pub(super) inner: Arc<AsyncMutex<PgTx>>,
    pub(super) pool_id: usize,
    pub(super) owner_pid: u32,
}

impl PyTx {
    fn ensure_pid(&self) -> PyResult<()> {
        crate::ensure_same_process_pid(self.owner_pid, "RustTx")
    }

    fn target(&self, py: Python<'_>) -> PyResult<ExecTarget> {
        self.ensure_pid()?;
        let traces = active_traces(py, Some(self.pool_id))?;
        Ok(ExecTarget::tx(Arc::clone(&self.inner), traces))
    }

    fn spawn_tx<'py, T, F, Fut>(&self, py: Python<'py>, f: F) -> PyResult<Bound<'py, PyAny>>
    where
        T: for<'a> IntoPyObject<'a> + Send + 'static,
        F: FnOnce(Arc<AsyncMutex<PgTx>>, Vec<TraceRecorder>) -> Fut + Send + 'static,
        Fut: std::future::Future<Output = Result<T, pgdorm_wire::WireError>> + Send + 'static,
    {
        self.ensure_pid()?;
        let tx = Arc::clone(&self.inner);
        let traces = active_traces(py, Some(self.pool_id))?;
        crate::spawn_py_future(
            py,
            async move { f(tx, traces).await.map_err(wire_err_to_py) },
        )
    }
}

#[pymethods]
impl PyTx {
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
        self.ensure_pid()?;
        ExecTarget::tx(Arc::clone(&self.inner), Vec::new()).execute_compiled_silent(py, query)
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

    #[pyo3(signature = (query, single_object=false, server_mode=false, commit=false, hydrate_cls=None))]
    fn execute_json<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
        server_mode: bool,
        commit: bool,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?
            .execute_json(py, query, single_object, server_mode, commit, hydrate_cls)
    }

    #[pyo3(signature = (queries, commit=false, hydrate_classes=None))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        commit: bool,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?
            .execute_pipeline(py, queries, commit, hydrate_classes)
    }

    fn execute_ddl<'py>(&self, py: Python<'py>, ddl: PyCompiledDdl) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?.execute_ddl(py, ddl)
    }

    fn copy_in<'py>(
        &self,
        py: Python<'py>,
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        column_types: &Bound<'py, PyList>,
        column_arrays: &Bound<'py, PyList>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target(py)?
            .copy_in(py, schema, table, columns, column_types, column_arrays)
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
        self.spawn_tx(py, move |tx, traces| async move {
            let opts = ExplainOptions {
                disable_seqscan,
                analyze,
                buffers,
                generic_plan,
            };
            tx.lock()
                .await
                .explain_compiled_with_traces(&query.inner, opts, &traces)
                .await
        })
    }

    fn savepoint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx, traces| async move {
            tx.lock().await.savepoint_with_traces(&traces).await
        })
    }

    fn release_savepoint<'py>(&self, py: Python<'py>, name: String) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx, traces| async move {
            tx.lock()
                .await
                .release_savepoint_with_traces(&name, &traces)
                .await
        })
    }

    fn rollback_to_savepoint<'py>(
        &self,
        py: Python<'py>,
        name: String,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx, traces| async move {
            tx.lock()
                .await
                .rollback_to_savepoint_with_traces(&name, &traces)
                .await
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
        self.target(py)?
            .open_stream(py, query, batch_size, hydrate_cls)
    }

    fn commit<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx, traces| async move {
            tx.lock().await.commit_with_traces(&traces).await
        })
    }

    fn rollback<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx, traces| async move {
            tx.lock().await.rollback_with_traces(&traces).await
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
        crate::spawn_py_future(py, async move {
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
                Some(res) => hydrate_query_rows(res, hydrate_cls),
            }
        })
    }

    fn close<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let inner = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move {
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
