//! PyO3 async PostgreSQL `LISTEN` / `NOTIFY` listener handle (`RustListener`).

use std::sync::Arc;

use pgdorm_wire::PgListener;
use pyo3::prelude::*;
use tokio::sync::Mutex as AsyncMutex;

use crate::errors::wire_err_to_py;

#[pyclass(name = "RustListener")]
pub struct PyListener {
    inner: Arc<AsyncMutex<Option<PgListener>>>,
    owner_pid: u32,
}

impl PyListener {
    pub fn new(listener: PgListener) -> Self {
        Self {
            inner: Arc::new(AsyncMutex::new(Some(listener))),
            owner_pid: std::process::id(),
        }
    }

    fn ensure_pid(&self) -> PyResult<()> {
        crate::ensure_same_process_pid(self.owner_pid, "RustListener")
    }
}

#[pymethods]
impl PyListener {
    #[pyo3(signature = (timeout_ms=None))]
    fn recv<'py>(&self, py: Python<'py>, timeout_ms: Option<u64>) -> PyResult<Bound<'py, PyAny>> {
        self.ensure_pid()?;
        let inner = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move {
            let mut guard = inner.lock().await;
            let Some(listener) = guard.as_mut() else {
                return Ok(None::<(i32, String, String, bool)>);
            };
            let note = listener.recv(timeout_ms).await.map_err(wire_err_to_py)?;
            Ok(note.map(|n| (n.pid, n.channel, n.payload, n.reconnected)))
        })
    }

    fn listen<'py>(&self, py: Python<'py>, channel: String) -> PyResult<Bound<'py, PyAny>> {
        self.ensure_pid()?;
        let inner = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move {
            let mut guard = inner.lock().await;
            if let Some(listener) = guard.as_mut() {
                listener.listen(&channel).await.map_err(wire_err_to_py)?;
            }
            Ok(())
        })
    }

    fn unlisten<'py>(&self, py: Python<'py>, channel: String) -> PyResult<Bound<'py, PyAny>> {
        self.ensure_pid()?;
        let inner = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move {
            let mut guard = inner.lock().await;
            if let Some(listener) = guard.as_mut() {
                listener.unlisten(&channel).await.map_err(wire_err_to_py)?;
            }
            Ok(())
        })
    }

    fn unlisten_all<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.ensure_pid()?;
        let inner = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move {
            let mut guard = inner.lock().await;
            if let Some(listener) = guard.as_mut() {
                listener.unlisten_all().await.map_err(wire_err_to_py)?;
            }
            Ok(())
        })
    }

    fn close<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.ensure_pid()?;
        let inner = Arc::clone(&self.inner);
        crate::spawn_py_future(py, async move {
            let mut guard = inner.lock().await;
            if let Some(listener) = guard.take() {
                listener.close().await;
            }
            Ok(())
        })
    }
}
