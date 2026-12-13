//! Pinned transaction (`RustTx`) and incremental row stream (`RustRowStream`) PyO3 bindings.

use std::sync::Arc;

use pgdorm_wire::{PgRowStream, PgTx};
use pyo3::prelude::*;
use tokio::sync::Mutex as AsyncMutex;

use crate::convert::PyPgTypeArg;
use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::hydrate_query_result;
use crate::pool::exec::ExecTarget;
use crate::query::PyCompiledQuery;

#[pyclass(name = "RustTx")]
pub struct PyTx {
    pub(super) inner: Arc<AsyncMutex<PgTx>>,
}

impl PyTx {
    fn target(&self) -> ExecTarget {
        ExecTarget::Tx(Arc::clone(&self.inner))
    }

    fn spawn_tx<'py, T, F, Fut>(&self, py: Python<'py>, f: F) -> PyResult<Bound<'py, PyAny>>
    where
        T: for<'a> IntoPyObject<'a> + Send + 'static,
        F: FnOnce(Arc<AsyncMutex<PgTx>>) -> Fut + Send + 'static,
        Fut: std::future::Future<Output = Result<T, pgdorm_wire::WireError>> + Send + 'static,
    {
        let tx = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move { f(tx).await.map_err(wire_err_to_py) })
    }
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
        self.target().execute_compiled(py, query, hydrate_cls)
    }

    #[pyo3(signature = (query, single_object=false, server_mode=false))]
    fn execute_json<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
        server_mode: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .execute_json(py, query, single_object, server_mode)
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

    #[pyo3(signature = (copy_sql, columns, batch_size=65536))]
    fn open_copy_to_arrow<'py>(
        &self,
        py: Python<'py>,
        copy_sql: String,
        columns: Vec<(String, PyPgTypeArg)>,
        batch_size: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .open_copy_to_arrow(py, copy_sql, columns, batch_size)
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

    #[pyo3(signature = (parent, child, on, alias, omit_child_fk=true))]
    fn execute_nested_json<'py>(
        &self,
        py: Python<'py>,
        parent: PyCompiledQuery,
        child: PyCompiledQuery,
        on: (String, String),
        alias: String,
        omit_child_fk: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .execute_nested_json(py, parent, child, on, alias, omit_child_fk)
    }

    #[pyo3(signature = (queries, commit=false, hydrate_classes=None))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        commit: bool,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.target()
            .execute_pipeline(py, queries, commit, hydrate_classes)
    }

    fn execute_ddl<'py>(&self, py: Python<'py>, ddl: PyCompiledDdl) -> PyResult<Bound<'py, PyAny>> {
        self.target().execute_ddl(py, ddl)
    }

    fn savepoint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx| async move { tx.lock().await.savepoint().await })
    }

    fn release_savepoint<'py>(&self, py: Python<'py>, name: String) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx| async move {
            tx.lock().await.release_savepoint(&name).await
        })
    }

    fn rollback_to_savepoint<'py>(
        &self,
        py: Python<'py>,
        name: String,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx| async move {
            tx.lock().await.rollback_to_savepoint(&name).await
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
        self.target()
            .open_stream(py, query, batch_size, hydrate_cls)
    }

    fn commit<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx| async move { tx.lock().await.commit().await })
    }

    fn rollback<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.spawn_tx(py, |tx| async move { tx.lock().await.rollback().await })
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
