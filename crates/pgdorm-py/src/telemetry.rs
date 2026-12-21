//! Frozen PyO3 telemetry & wire-trace structs (`RustPoolStats`, `RustExecutedStmt`,
//! `RustWireFlush`, `RustTraceRecorder`).

use pgdorm_wire::{PoolStatsSnapshot, TraceRecorder, WireFlushEvent};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::PyTuple;

use crate::pool::PyPool;

#[pyclass(name = "RustPoolStats", frozen, get_all)]
pub struct PyPoolStats {
    pub max_size: usize,
    pub connections_idle: usize,
    pub connections_in_use: usize,
    pub connections_opened: u64,
    pub connections_closed: u64,
    pub queries_executed: u64,
    pub rtts_total: u64,
    pub prepared_hits: u64,
    pub prepared_misses: u64,
    pub errors_total: u64,
    pub acquire_wait_us_total: u64,
}

impl From<PoolStatsSnapshot> for PyPoolStats {
    fn from(s: PoolStatsSnapshot) -> Self {
        Self {
            max_size: s.max_size,
            connections_idle: s.connections_idle,
            connections_in_use: s.connections_in_use,
            connections_opened: s.connections_opened,
            connections_closed: s.connections_closed,
            queries_executed: s.queries_executed,
            rtts_total: s.rtts_total,
            prepared_hits: s.prepared_hits,
            prepared_misses: s.prepared_misses,
            errors_total: s.errors_total,
            acquire_wait_us_total: s.acquire_wait_us_total,
        }
    }
}

#[pyclass(name = "RustExecutedStmt", frozen, get_all)]
#[derive(Clone)]
pub struct PyExecutedStmt {
    pub sql: String,
    pub op_tag: Option<String>,
    pub shape_hash: u64,
    pub prepared_hit: bool,
    pub rows: usize,
    pub rows_affected: u64,
}

#[pyclass(name = "RustWireFlush", frozen, get_all)]
#[derive(Clone)]
pub struct PyWireFlush {
    pub wave_index: usize,
    pub statements: Vec<PyExecutedStmt>,
    pub sync_count: usize,
    pub bytes_sent: usize,
    pub bytes_recv: usize,
    pub wall_us: u64,
    pub pool_wait_us: u64,
    pub error_sqlstate: Option<String>,
    pub error_message: Option<String>,
}

impl PyWireFlush {
    pub(crate) fn from_event(ev: &WireFlushEvent) -> Self {
        Self {
            wave_index: ev.wave_index,
            statements: ev
                .statements
                .iter()
                .map(|st| PyExecutedStmt {
                    sql: st.sql.clone(),
                    op_tag: st.op_tag.clone(),
                    shape_hash: st.shape_hash,
                    prepared_hit: st.prepared_hit,
                    rows: st.rows,
                    rows_affected: st.rows_affected,
                })
                .collect(),
            sync_count: ev.sync_count,
            bytes_sent: ev.bytes_sent,
            bytes_recv: ev.bytes_recv,
            wall_us: ev.wall_us,
            pool_wait_us: ev.pool_wait_us,
            error_sqlstate: ev.error_sqlstate.clone(),
            error_message: ev.error_message.clone(),
        }
    }
}

#[derive(FromPyObject)]
enum PyTracePoolTarget {
    Single(Py<PyPool>),
    Many(Vec<Py<PyPool>>),
}

#[pyclass(name = "RustTraceRecorder", from_py_object)]
#[derive(Clone)]
pub struct PyTraceRecorder {
    pub inner: TraceRecorder,
    pub pool_ids: Option<Vec<usize>>,
}

#[pymethods]
impl PyTraceRecorder {
    #[new]
    #[pyo3(signature = (pool=None))]
    fn new(py: Python<'_>, pool: Option<PyTracePoolTarget>) -> Self {
        let pool_ids = pool.map(|target| match target {
            PyTracePoolTarget::Single(p) => vec![p.borrow(py).pool_id()],
            PyTracePoolTarget::Many(ps) => ps.into_iter().map(|p| p.borrow(py).pool_id()).collect(),
        });
        Self {
            inner: TraceRecorder::new(),
            pool_ids,
        }
    }

    fn snapshot(&self) -> Vec<PyWireFlush> {
        self.inner
            .snapshot()
            .iter()
            .map(PyWireFlush::from_event)
            .collect()
    }

    fn clear(&self) {
        self.inner.clear();
    }
}

static ACTIVE_TRACES_CVAR: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

pub(crate) fn active_traces(
    py: Python<'_>,
    pool_id: Option<usize>,
) -> PyResult<Vec<TraceRecorder>> {
    let cvar = match ACTIVE_TRACES_CVAR.get(py) {
        Some(cv) => cv,
        None => {
            let modules = py
                .import(pyo3::intern!(py, "sys"))?
                .getattr(pyo3::intern!(py, "modules"))?;
            let trace_mod = modules.call_method1(
                pyo3::intern!(py, "get"),
                ("pgdorm.runtime._primitives._trace",),
            )?;
            if trace_mod.is_none() {
                return Ok(Vec::new());
            }
            ACTIVE_TRACES_CVAR.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
                Ok(trace_mod.getattr("_ACTIVE_TRACES")?.unbind())
            })?
        }
    };
    let val = cvar.bind(py).call_method0(pyo3::intern!(py, "get"))?;
    let tup = val.cast::<PyTuple>()?;
    if tup.is_empty() {
        return Ok(Vec::new());
    }
    let mut out = Vec::with_capacity(tup.len());
    for item in tup.iter() {
        let rec = item.cast::<PyTraceRecorder>()?.borrow();
        let matches = match (&rec.pool_ids, pool_id) {
            (None, _) | (_, None) => true,
            (Some(ids), Some(pid)) => ids.contains(&pid),
        };
        if matches {
            out.push(rec.inner.clone());
        }
    }
    Ok(out)
}
