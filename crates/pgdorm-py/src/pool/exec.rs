//! Shared async execution wrappers for `RustPool` and `RustTx`.

use std::sync::Arc;

use pgdorm_compiler::CompiledQuery;
use pgdorm_wire::{
    nested_query_results_to_json_array, query_result_to_json_array, query_result_to_json_object,
    query_result_to_record_batch, PgPool, PgTx, ProbedQuery, QueryResult, WireProbeOutcome,
};
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use tokio::sync::Mutex as AsyncMutex;

use crate::arrow::{extract_arrow_reader, PyArrowCopyStream, PyArrowStream};
use crate::convert::PyPgTypeArg;
use crate::ddl::PyCompiledDdl;
use crate::errors::wire_err_to_py;
use crate::hydrate::{hydrate_pipeline_results, hydrate_query_result};
use crate::pool::tx::{PyRowStream, RowStreamBackend};
use crate::query::{AttachedProbe, PyCompiledQuery};

pub(super) enum ExecTarget {
    Pool(PgPool),
    Tx(Arc<AsyncMutex<PgTx>>),
}

impl ExecTarget {
    async fn run_compiled(&self, query: &CompiledQuery) -> PyResult<QueryResult> {
        match self {
            Self::Pool(pool) => pool.query_compiled(query).await,
            Self::Tx(tx) => tx.lock().await.query_compiled(query).await,
        }
        .map_err(wire_err_to_py)
    }

    async fn run_pipeline(
        &self,
        compiled: &[CompiledQuery],
        commit: bool,
    ) -> PyResult<Vec<QueryResult>> {
        match self {
            Self::Pool(pool) => pool.query_pipeline(compiled).await,
            Self::Tx(tx) => tx.lock().await.query_pipeline(compiled, commit).await,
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
            let mut pairs = match self {
                Self::Pool(pool) => pool.query_pipeline_with_probes(&[item]).await,
                Self::Tx(tx) => {
                    tx.lock()
                        .await
                        .query_pipeline_with_probes(&[item], false)
                        .await
                }
            }
            .map_err(|pe| wire_err_to_py(pe.error))?;
            let (res, outcome) = pairs.remove(0);
            attached.record_outcome(outcome, res.rows_affected);
            return Ok(res);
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
            let res = match self {
                Self::Pool(pool) => pool.query_pipeline_with_probes(&items).await,
                Self::Tx(tx) => {
                    tx.lock()
                        .await
                        .query_pipeline_with_probes(&items, commit)
                        .await
                }
            };
            let pairs = match res {
                Ok(pairs) => pairs,
                Err(pe) => {
                    for completed in pe.completed_probes {
                        if let Some(attached) = queries
                            .get(completed.user_idx)
                            .and_then(|q| q.probe.as_ref())
                        {
                            attached.record_outcome(completed.outcome, completed.rows_affected);
                        }
                    }
                    return Err(wire_err_to_py(pe.error));
                }
            };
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
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            let res = self.run_query(&query).await?;
            if server_mode {
                extract_server_json_bytes(res, single_object)
            } else {
                encode_json_bytes(res, single_object)
            }
        })
    }

    pub(super) fn execute_nested_json<'py>(
        self,
        py: Python<'py>,
        parent: PyCompiledQuery,
        child: PyCompiledQuery,
        on: (String, String),
        alias: String,
        omit_child_fk: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (parent_key, child_fk) = on;
        crate::spawn_py_future(py, async move {
            let queries = [parent, child];
            let mut results = self.run_queries(&queries, false).await?;
            let child_res = results.pop().ok_or_else(|| {
                PyLookupError::new_err("nested_json: missing child pipeline result")
            })?;
            let parent_res = results.pop().ok_or_else(|| {
                PyLookupError::new_err("nested_json: missing parent pipeline result")
            })?;
            let bytes = nested_query_results_to_json_array(
                &parent_res,
                &child_res,
                &parent_key,
                &child_fk,
                &alias,
                omit_child_fk,
            )
            .map_err(wire_err_to_py)?;
            Python::attach(|py| Ok(PyBytes::new(py, &bytes).into_any().unbind()))
        })
    }

    pub(super) fn execute_arrow<'py>(
        self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        crate::spawn_py_future(py, async move {
            let res = self.run_query(&query).await?;
            let batch = query_result_to_record_batch(&res).map_err(wire_err_to_py)?;
            Ok(PyArrowStream::from_single_batch(batch))
        })
    }

    pub(super) fn copy_to_arrow<'py>(
        self,
        py: Python<'py>,
        copy_sql: String,
        columns: Vec<(String, PyPgTypeArg)>,
        batch_size: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let parsed_cols: Vec<(String, pgdorm_ir::PgType)> =
            columns.into_iter().map(|(n, ty)| (n, ty.0)).collect();
        crate::spawn_py_future(py, async move {
            let (schema, batches) = match self {
                Self::Pool(pool) => {
                    pool.copy_to_arrow(&copy_sql, &parsed_cols, batch_size)
                        .await
                }
                Self::Tx(tx) => {
                    tx.lock()
                        .await
                        .copy_to_arrow(&copy_sql, &parsed_cols, batch_size)
                        .await
                }
            }
            .map_err(wire_err_to_py)?;
            Ok(PyArrowStream::from_batches(schema, batches))
        })
    }

    pub(super) fn open_copy_to_arrow<'py>(
        self,
        py: Python<'py>,
        copy_sql: String,
        columns: Vec<(String, PyPgTypeArg)>,
        batch_size: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        if batch_size == 0 {
            return Err(PyValueError::new_err("batch_size must be >= 1"));
        }
        let parsed_cols: Vec<(String, pgdorm_ir::PgType)> =
            columns.into_iter().map(|(n, ty)| (n, ty.0)).collect();
        crate::spawn_py_future(py, async move {
            match self {
                Self::Pool(pool) => {
                    let stream = pool
                        .open_copy_to_arrow(&copy_sql, parsed_cols, batch_size)
                        .await
                        .map_err(wire_err_to_py)?;
                    Ok(PyArrowCopyStream::from_pool(stream))
                }
                Self::Tx(tx) => {
                    tx.lock()
                        .await
                        .start_copy_to_arrow(&copy_sql, parsed_cols, batch_size)
                        .await
                        .map_err(wire_err_to_py)?;
                    Ok(PyArrowCopyStream::from_tx(tx))
                }
            }
        })
    }

    pub(super) fn copy_from_arrow<'py>(
        self,
        py: Python<'py>,
        copy_sql: String,
        col_types: Vec<PyPgTypeArg>,
        source: &Bound<'py, PyAny>,
        text_format: bool,
        requires_pg19: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let parsed_types: Vec<pgdorm_ir::PgType> = col_types.into_iter().map(|ty| ty.0).collect();
        let reader = extract_arrow_reader(source)?;
        crate::spawn_py_future(py, async move {
            match self {
                Self::Pool(pool) => {
                    pool.copy_from_arrow_iter(
                        &copy_sql,
                        &parsed_types,
                        reader,
                        text_format,
                        requires_pg19,
                    )
                    .await
                }
                Self::Tx(tx) => {
                    tx.lock()
                        .await
                        .copy_from_arrow_iter(
                            &copy_sql,
                            &parsed_types,
                            reader,
                            text_format,
                            requires_pg19,
                        )
                        .await
                }
            }
            .map_err(wire_err_to_py)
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
            match self {
                Self::Pool(pool) => {
                    if ddl.requires_pg19 && !pool.capabilities().is_pg19_or_newer() {
                        return Err(wire_err_to_py(pgdorm_wire::WireError::UnsupportedFeature {
                            feature: "PostgreSQL 19 DDL feature (REPACK)",
                            required_major: 19,
                            actual: pool.capabilities().server_version_num(),
                        }));
                    }
                    pool.execute_simple(&ddl.sql).await.map_err(wire_err_to_py)
                }
                Self::Tx(tx) => {
                    let mut guard = tx.lock().await;
                    let mut q = pgdorm_wire::tx::control_query(ddl.sql);
                    q.requires_pg19 = ddl.requires_pg19;
                    guard.query_compiled(&q).await.map_err(wire_err_to_py)?;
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
            let backend = match self {
                Self::Pool(pool) => match wire_probe {
                    Some((attached, wp)) => {
                        let (stream, outcome) = pool
                            .open_stream_with_probe(&query.inner, &wp, batch_size)
                            .await
                            .map_err(wire_err_to_py)?;
                        attached.record_outcome(outcome, 0);
                        RowStreamBackend::Pool(Box::new(stream))
                    }
                    None => {
                        let stream = pool
                            .open_stream(&query.inner, batch_size)
                            .await
                            .map_err(wire_err_to_py)?;
                        RowStreamBackend::Pool(Box::new(stream))
                    }
                },
                Self::Tx(tx) => {
                    {
                        let mut guard = tx.lock().await;
                        match wire_probe {
                            Some((attached, wp)) => {
                                let outcome = guard
                                    .start_stream_with_probe(&query.inner, &wp)
                                    .await
                                    .map_err(wire_err_to_py)?;
                                attached.record_outcome(outcome, 0);
                            }
                            None => {
                                guard
                                    .start_stream(&query.inner)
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
