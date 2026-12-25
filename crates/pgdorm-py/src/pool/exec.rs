//! Shared async execution wrappers for `RustPool` and `RustTx`.

use std::sync::Arc;

use pgdorm_compiler::CompiledQuery;
use pgdorm_wire::conn::probe::ProbedPipelineError;
use pgdorm_wire::{
    query_result_to_json_array, query_result_to_json_object, CopyInSpec, PgPool, PgTx, ProbedQuery,
    QueryResult, TraceRecorder, WireProbeOutcome,
};
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};
use tokio::sync::Mutex as AsyncMutex;

use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::{encode_nested_json_bytes, hydrate_pipeline_results, hydrate_query_result};
use crate::pool::tx::{PyRowStream, RowStreamBackend};
use crate::query::{AttachedProbe, PyCompiledQuery};

pub(super) enum ExecTargetKind {
    Pool(PgPool),
    Tx(Arc<AsyncMutex<PgTx>>),
}

pub(super) struct ExecTarget {
    kind: ExecTargetKind,
    traces: Vec<TraceRecorder>,
}

pub(super) fn record_probe_err(queries: &[PyCompiledQuery], pe: ProbedPipelineError) -> PyErr {
    for completed in pe.completed_probes {
        if let Some(attached) = queries
            .get(completed.user_idx)
            .and_then(|q| q.probe.as_ref())
        {
            attached.record_outcome(completed.outcome, completed.rows_affected);
        }
    }
    wire_err_to_py(pe.error)
}

pub(super) fn finish_single_probe(
    attached: &AttachedProbe,
    res: Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError>,
) -> PyResult<QueryResult> {
    let mut pairs = res.map_err(|pe| {
        for completed in pe.completed_probes {
            if completed.user_idx == 0 {
                attached.record_outcome(completed.outcome, completed.rows_affected);
            }
        }
        wire_err_to_py(pe.error)
    })?;
    let (qr, outcome) = pairs.remove(0);
    attached.record_outcome(outcome, qr.rows_affected);
    Ok(qr)
}

impl ExecTarget {
    pub(super) fn pool(pool: PgPool, traces: Vec<TraceRecorder>) -> Self {
        Self {
            kind: ExecTargetKind::Pool(pool),
            traces,
        }
    }

    pub(super) fn tx(tx: Arc<AsyncMutex<PgTx>>, traces: Vec<TraceRecorder>) -> Self {
        Self {
            kind: ExecTargetKind::Tx(tx),
            traces,
        }
    }

    async fn run_compiled(&self, query: &CompiledQuery) -> PyResult<QueryResult> {
        match &self.kind {
            ExecTargetKind::Pool(pool) => {
                pool.query_compiled_with_traces(query, &self.traces).await
            }
            ExecTargetKind::Tx(tx) => {
                tx.lock()
                    .await
                    .query_compiled_with_traces(query, &self.traces)
                    .await
            }
        }
        .map_err(wire_err_to_py)
    }

    async fn run_pipeline(
        &self,
        compiled: &[CompiledQuery],
        commit: bool,
    ) -> PyResult<Vec<QueryResult>> {
        match &self.kind {
            ExecTargetKind::Pool(pool) => {
                pool.query_pipeline_with_traces(compiled, &self.traces)
                    .await
            }
            ExecTargetKind::Tx(tx) => {
                tx.lock()
                    .await
                    .query_pipeline_with_traces(compiled, commit, &self.traces)
                    .await
            }
        }
        .map_err(wire_err_to_py)
    }

    async fn run_query(&self, query: &PyCompiledQuery) -> PyResult<QueryResult> {
        let Some(attached) = &query.probe else {
            return self.run_compiled(&query.inner).await;
        };
        if let Some(wire_probe) = attached.to_wire_probe() {
            let item = ProbedQuery {
                query: query.inner.clone(),
                probe: Some(wire_probe),
            };
            let res = match &self.kind {
                ExecTargetKind::Pool(pool) => {
                    pool.query_pipeline_with_probes_and_traces(&[item], &self.traces)
                        .await
                }
                ExecTargetKind::Tx(tx) => {
                    tx.lock()
                        .await
                        .query_pipeline_with_probes_and_traces(&[item], false, &self.traces)
                        .await
                }
            };
            return finish_single_probe(attached, res);
        }
        let res = self.run_compiled(&query.inner).await?;
        attached.record_outcome(WireProbeOutcome::Skipped, res.rows_affected);
        Ok(res)
    }

    async fn run_queries(
        &self,
        queries: &[PyCompiledQuery],
        commit: bool,
    ) -> PyResult<Vec<QueryResult>> {
        let any_wire_probe = queries.iter().any(|q| {
            q.probe
                .as_ref()
                .is_some_and(|p| p.to_wire_probe().is_some())
        });
        if any_wire_probe {
            let items: Vec<ProbedQuery> = queries
                .iter()
                .map(|q| ProbedQuery {
                    query: q.inner.clone(),
                    probe: q.probe.as_ref().and_then(|p| p.to_wire_probe()),
                })
                .collect();
            let res = match &self.kind {
                ExecTargetKind::Pool(pool) => {
                    pool.query_pipeline_with_probes_and_traces(&items, &self.traces)
                        .await
                }
                ExecTargetKind::Tx(tx) => {
                    tx.lock()
                        .await
                        .query_pipeline_with_probes_and_traces(&items, commit, &self.traces)
                        .await
                }
            };
            let pairs = res.map_err(|pe| record_probe_err(queries, pe))?;
            let mut out = Vec::with_capacity(pairs.len());
            for (q, (res, outcome)) in queries.iter().zip(pairs) {
                if let Some(attached) = &q.probe {
                    attached.record_outcome(outcome, res.rows_affected);
                }
                out.push(res);
            }
            return Ok(out);
        }

        let compiled: Vec<CompiledQuery> = queries.iter().map(|q| q.inner.clone()).collect();
        let results = self.run_pipeline(&compiled, commit).await?;
        for (q, res) in queries.iter().zip(results.iter()) {
            if let Some(attached) = &q.probe {
                attached.record_outcome(WireProbeOutcome::Skipped, res.rows_affected);
            }
        }
        Ok(results)
    }

    pub(super) fn execute_compiled_silent<'py>(
        self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            let res = match self.kind {
                ExecTargetKind::Pool(pool) => pool.query_compiled_silent(&query.inner).await,
                ExecTargetKind::Tx(tx) => tx.lock().await.query_compiled_silent(&query.inner).await,
            }
            .map_err(wire_err_to_py)?;
            hydrate_query_result(res, None)
        })
    }

    pub(super) fn execute_compiled<'py>(
        self,
        py: Python<'py>,
        query: PyCompiledQuery,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            let res = self.run_query(&query).await?;
            hydrate_query_result(res, hydrate_cls)
        })
    }

    pub(super) fn execute_json<'py>(
        self,
        py: Python<'py>,
        query: PyCompiledQuery,
        single_object: bool,
        server_mode: bool,
        commit: bool,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            let res = if commit {
                let mut results = self.run_queries(&[query], true).await?;
                results.remove(0)
            } else {
                self.run_query(&query).await?
            };
            if server_mode {
                extract_server_json_bytes(res, single_object)
            } else if let Some(cls) = hydrate_cls {
                Python::attach(|py| encode_nested_json_bytes(py, cls.bind(py), &res, single_object))
            } else {
                encode_json_bytes(res, single_object)
            }
        })
    }

    pub(super) fn execute_pipeline<'py>(
        self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        commit: bool,
        hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            let results = self.run_queries(&queries, commit).await?;
            hydrate_pipeline_results(results, hydrate_classes)
        })
    }

    pub(super) fn execute_ddl<'py>(
        self,
        py: Python<'py>,
        ddl: PyCompiledDdl,
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            match self.kind {
                ExecTargetKind::Pool(pool) => pool
                    .execute_simple_with_traces(&ddl.sql, &self.traces)
                    .await
                    .map_err(wire_err_to_py),
                ExecTargetKind::Tx(tx) => {
                    let mut guard = tx.lock().await;
                    let q = pgdorm_wire::tx::control_query(ddl.sql);
                    guard
                        .query_compiled_with_traces(&q, &self.traces)
                        .await
                        .map_err(wire_err_to_py)?;
                    Ok(())
                }
            }
        })
    }

    pub(super) fn open_stream<'py>(
        self,
        py: Python<'py>,
        query: PyCompiledQuery,
        batch_size: usize,
        hydrate_cls: Option<Py<PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if batch_size == 0 {
            return Err(PyValueError::new_err("batch_size must be >= 1"));
        }
        crate::spawn_py_future(py, async move {
            let wire_probe: Option<(Arc<AttachedProbe>, pgdorm_wire::ProbeSpec)> = query
                .probe
                .as_ref()
                .and_then(|a| a.to_wire_probe().map(|wp| (Arc::clone(a), wp)));
            let backend = match self.kind {
                ExecTargetKind::Pool(pool) => match wire_probe {
                    Some((attached, wp)) => {
                        let (stream, outcome) = pool
                            .open_stream_with_probe_and_traces(
                                &query.inner,
                                &wp,
                                batch_size,
                                &self.traces,
                            )
                            .await
                            .map_err(wire_err_to_py)?;
                        attached.record_outcome(outcome, 0);
                        RowStreamBackend::Pool(Box::new(stream))
                    }
                    None => {
                        let stream = pool
                            .open_stream_with_traces(&query.inner, batch_size, &self.traces)
                            .await
                            .map_err(wire_err_to_py)?;
                        RowStreamBackend::Pool(Box::new(stream))
                    }
                },
                ExecTargetKind::Tx(tx) => {
                    {
                        let mut guard = tx.lock().await;
                        match wire_probe {
                            Some((attached, wp)) => {
                                let outcome = guard
                                    .start_stream_with_probe_and_traces(
                                        &query.inner,
                                        &wp,
                                        &self.traces,
                                    )
                                    .await
                                    .map_err(wire_err_to_py)?;
                                attached.record_outcome(outcome, 0);
                            }
                            None => {
                                guard
                                    .start_stream_with_traces(&query.inner, &self.traces)
                                    .await
                                    .map_err(wire_err_to_py)?;
                            }
                        }
                    }
                    RowStreamBackend::Tx { tx, batch_size }
                }
            };
            Ok(PyRowStream {
                inner: Arc::new(AsyncMutex::new(backend)),
                hydrate_cls,
            })
        })
    }

    pub(super) fn copy_in<'py>(
        self,
        py: Python<'py>,
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        column_types: &Bound<'py, PyList>,
        column_arrays: &Bound<'py, PyList>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (parsed_types, parsed_arrays) = crate::query::insert_select::parse_typed_column_arrays(
            &table,
            &columns,
            column_types.iter(),
            column_arrays.iter(),
        )?;
        let spec = CopyInSpec {
            schema,
            table,
            columns,
            column_types: parsed_types,
            column_arrays: parsed_arrays,
        };
        crate::spawn_py_future(py, async move {
            match &self.kind {
                ExecTargetKind::Pool(pool) => pool.copy_in_with_traces(&spec, &self.traces).await,
                ExecTargetKind::Tx(tx) => {
                    tx.lock()
                        .await
                        .copy_in_with_traces(&spec, &self.traces)
                        .await
                }
            }
            .map_err(wire_err_to_py)
        })
    }
}

pub(super) fn encode_json_bytes(res: QueryResult, single_object: bool) -> PyResult<Py<PyAny>> {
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

pub(super) fn extract_server_json_bytes(
    res: QueryResult,
    single_object: bool,
) -> PyResult<Py<PyAny>> {
    if res.rows.len() != 1 {
        if single_object {
            return Err(PyLookupError::new_err(format!(
                "Expected exactly 1 row, got {}",
                res.rows.len()
            )));
        }
        return Python::attach(|py| Ok(PyBytes::new(py, b"[]").into_any().unbind()));
    }
    let raw = res.rows[0].raw_col_with_format(0).map_err(wire_err_to_py)?;
    let slice = match raw {
        Some(col) => col.bytes,
        None if single_object => b"null",
        None => b"[]",
    };
    Python::attach(|py| Ok(PyBytes::new(py, slice).into_any().unbind()))
}

#[derive(FromPyObject)]
pub(super) enum PySearchPath {
    Single(String),
    Multi(Vec<String>),
}

pub(super) fn split_search_path(sp: Option<PySearchPath>) -> (Option<String>, Vec<String>) {
    match sp {
        Some(PySearchPath::Single(s)) => (Some(s), Vec::new()),
        Some(PySearchPath::Multi(v)) => (None, v),
        None => (None, Vec::new()),
    }
}

pub(super) fn parse_opt_duration(
    name: &str,
    secs: Option<f64>,
) -> PyResult<Option<std::time::Duration>> {
    match secs {
        None => Ok(None),
        Some(s) if s.is_finite() && s > 0.0 => Ok(Some(std::time::Duration::from_secs_f64(s))),
        Some(bad) => Err(PyValueError::new_err(format!(
            "{name} must be a positive finite number or None, got {bad}"
        ))),
    }
}
