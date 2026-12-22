//! Pool query execution helpers: simple DDL, pipelined batches, probes, EXPLAIN, and fallbacks.

use std::sync::Arc;
use std::time::Instant;

use parking_lot::Mutex;
use pgdorm_compiler::CompiledQuery;

use crate::conn::pipeline::{
    collect_text_fallback_queries, compute_client_deadline, is_drop_table_sql,
};
use crate::conn::probe::{
    standalone_begin_sql, ProbedPipelineError, ProbedQuery, SlotKind, WireProbeOutcome,
};
use crate::conn::{
    classify_simple_exec, pooler_search_path_guc, requires_pg19_simple_sql,
    set_local_search_path_query, PgConn, SimpleExecMode,
};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary, TraceRecorder};
use crate::pool::{PgPool, PooledConn};
use crate::row::QueryResult;
use crate::tx::{
    control_query, remap_batch_error_index, restore_local_statement_timeout_query,
    save_and_set_local_statement_timeout_query,
};

impl PgPool {
    pub async fn execute_simple(&self, sql: &str) -> Result<(), WireError> {
        self.execute_simple_with_traces(sql, &[]).await
    }

    pub async fn execute_simple_with_traces(
        &self,
        sql: &str,
        traces: &[TraceRecorder],
    ) -> Result<(), WireError> {
        if requires_pg19_simple_sql(sql) && !self.capabilities().is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 DDL feature (REPACK)",
                required_major: 19,
                actual: self.capabilities().server_version_num(),
            });
        }
        let mode = classify_simple_exec(sql);
        let sp = match mode {
            SimpleExecMode::Bare => None,
            SimpleExecMode::Normal => pooler_search_path_guc(self.config()),
        };
        let is_drop_table = is_drop_table_sql(sql);
        self.with_reused_retry(false, |mut guard| {
            let sp = sp.clone();
            async move {
                let hooks = self.flush_hooks(guard.take_wait_us(), traces);
                let started = Instant::now();
                let (sent, res) = match guard.conn_or_err() {
                    Ok(conn) => {
                        let (sent, res) = match (mode, sp) {
                            (SimpleExecMode::Normal, Some(sp)) => {
                                let escaped = sp.replace('\'', "''");
                                let sent = format!(
                                    "BEGIN; SELECT set_config('search_path', '{escaped}', true); {sql}; COMMIT;"
                                );
                                let res = conn.execute_simple(&sent).await;
                                (sent, res)
                            }
                            _ => (sql.to_string(), conn.execute_simple(sql).await),
                        };
                        if res.is_err() && (conn.tx_status() == b'E' || conn.tx_status() == b'T') {
                            let _ = conn.execute_simple("ROLLBACK").await;
                        }
                        if res.is_ok() && is_drop_table {
                            conn.clear_temp_initialized();
                        }
                        (sent, res)
                    }
                    Err(e) => (sql.to_string(), Err(e)),
                };
                emit_simple_flush(&hooks, &sent, started, res.as_ref().err());
                (guard, res)
            }
        })
        .await
    }

    async fn exec_batch_on_guard(
        &self,
        guard: &mut PooledConn,
        queries: &[CompiledQuery],
        traces: &[TraceRecorder],
    ) -> Result<Vec<QueryResult>, WireError> {
        let hooks = self.flush_hooks(guard.take_wait_us(), traces);
        let sp_opt = pooler_search_path_guc(self.config());
        let any_timeout = queries.iter().any(|q| q.statement_timeout_ms.is_some());
        let conn = guard.conn_or_err()?;
        conn.set_client_deadline(compute_client_deadline(queries));
        if sp_opt.is_none() && !any_timeout {
            return conn.query_pipeline(queries, &hooks).await;
        }
        let (batch, batch_to_caller, result_indices) = build_pooler_batch(queries, sp_opt.clone());

        let mut raw = conn
            .query_pipeline_with_rollback(&batch, &hooks, true)
            .await
            .map_err(|mut err| {
                remap_batch_error_index(&mut err, &batch_to_caller, queries.len());
                err
            })?;
        // Only re-execute read-only SELECTs that hit unsupported binary OIDs; never re-run a
        // committed batch that may contain DML statements.
        let retries = collect_text_fallback_queries(
            result_indices
                .iter()
                .enumerate()
                .map(|(qi, &bi)| (qi, &queries[qi], &raw[bi])),
            |q| q,
            |r| r,
            |_| true,
        );
        if !retries.is_empty() {
            let fixed = exec_text_fallback_selects(conn, sp_opt, &retries, queries.len()).await?;
            for (qi, res) in fixed {
                raw[result_indices[qi]] = res;
            }
        }
        Ok(result_indices
            .into_iter()
            .map(|bi| std::mem::take(&mut raw[bi]))
            .collect())
    }

    pub async fn query_compiled_silent(
        &self,
        query: &CompiledQuery,
    ) -> Result<QueryResult, WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn_or_err()?;
        conn.query_compiled(query, &FlushHooks::default()).await
    }

    pub async fn query_compiled_with_traces(
        &self,
        query: &CompiledQuery,
        traces: &[TraceRecorder],
    ) -> Result<QueryResult, WireError> {
        self.with_reused_retry(query.is_retry_safe, |mut guard| async move {
            let res = self
                .exec_batch_on_guard(&mut guard, std::slice::from_ref(query), traces)
                .await
                .map(|mut v| v.remove(0));
            (guard, res)
        })
        .await
    }

    pub async fn query_pipeline_with_traces(
        &self,
        queries: &[CompiledQuery],
        traces: &[TraceRecorder],
    ) -> Result<Vec<QueryResult>, WireError> {
        if queries.is_empty() {
            return Ok(Vec::new());
        }
        let retry_safe = queries.iter().all(|q| q.is_retry_safe);
        self.with_reused_retry(retry_safe, |mut guard| async move {
            let res = self.exec_batch_on_guard(&mut guard, queries, traces).await;
            (guard, res)
        })
        .await
    }

    async fn exec_probed_on_guard(
        &self,
        guard: &mut PooledConn,
        items: &[ProbedQuery],
        traces: &[TraceRecorder],
    ) -> Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError> {
        let hooks = self.flush_hooks(guard.take_wait_us(), traces);
        let sp_opt = pooler_search_path_guc(self.config());
        let any_timeout = items
            .iter()
            .any(|it| it.query.statement_timeout_ms.is_some());
        let conn = guard.conn_or_err()?;

        let wrapper_kind = if sp_opt.is_some() || any_timeout {
            SlotKind::VisibleControl
        } else {
            SlotKind::WrapperControl
        };
        let mut prefix = vec![(
            control_query(standalone_begin_sql(items).to_owned()),
            wrapper_kind,
        )];
        if let Some(sp_guc) = sp_opt.clone() {
            prefix.push((
                set_local_search_path_query(sp_guc),
                SlotKind::VisibleControl,
            ));
        }
        let suffix = vec![(control_query("COMMIT".to_owned()), wrapper_kind)];

        let mut pairs = match conn
            .query_pipeline_with_probes(prefix.clone(), items, suffix.clone(), &hooks, true)
            .await
        {
            Ok(res) => res,
            Err(pe) if pe.error.is_stale_plan() && conn.is_idle() => {
                let (to_close, _, _) = conn.evict_stale_plan_entries(
                    prefix
                        .iter()
                        .map(|(q, _)| q)
                        .chain(items.iter().map(|it| &it.query))
                        .chain(suffix.iter().map(|(q, _)| q)),
                    &pe.error,
                );
                conn.queue_close_evicted_statements(to_close);
                conn.query_pipeline_with_probes(prefix, items, suffix, &hooks, true)
                    .await?
            }
            Err(pe) => return Err(pe),
        };
        retry_unknown_oid_selects(conn, items, &mut pairs, sp_opt).await?;
        Ok(pairs)
    }

    /// Like `query_pipeline_with_probes`, attaching per-call task-isolated `TraceRecorder`s.
    pub async fn query_pipeline_with_probes_and_traces(
        &self,
        items: &[ProbedQuery],
        traces: &[TraceRecorder],
    ) -> Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError> {
        if items.is_empty() {
            return Ok(Vec::new());
        }
        let partial = Arc::new(Mutex::new(Vec::new()));
        let partial_ref = Arc::clone(&partial);
        let retry_safe = items.iter().all(|it| it.query.is_retry_safe);
        let res = self
            .with_reused_retry(retry_safe, |mut guard| {
                let partial_slot = Arc::clone(&partial_ref);
                async move {
                    let res = match self.exec_probed_on_guard(&mut guard, items, traces).await {
                        Ok(pairs) => Ok(pairs),
                        Err(pe) => {
                            *partial_slot.lock() = pe.completed_probes;
                            Err(pe.error)
                        }
                    };
                    (guard, res)
                }
            })
            .await;
        res.map_err(|error| ProbedPipelineError {
            error,
            completed_probes: std::mem::take(&mut *partial.lock()),
            failed_user_idx: None,
        })
    }

    pub async fn explain_compiled(
        &self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
    ) -> Result<String, WireError> {
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    conn.explain_compiled(
                        query,
                        disable_seqscan,
                        analyze,
                        buffers,
                        generic_plan,
                        sp.as_deref(),
                    )
                    .await
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }
}

fn build_pooler_batch(
    queries: &[CompiledQuery],
    sp: Option<String>,
) -> (Vec<CompiledQuery>, Vec<Option<usize>>, Vec<usize>) {
    let mut batch = Vec::with_capacity(queries.len() * 3 + 3);
    let mut batch_to_caller: Vec<Option<usize>> = Vec::with_capacity(queries.len() * 3 + 3);
    batch.push(control_query("BEGIN".to_string()));
    batch_to_caller.push(None);
    if let Some(sp) = sp {
        batch.push(set_local_search_path_query(sp));
        batch_to_caller.push(None);
    }
    let mut result_indices = Vec::with_capacity(queries.len());
    for (orig_idx, q) in queries.iter().enumerate() {
        if let Some(ms) = q.statement_timeout_ms {
            batch.push(save_and_set_local_statement_timeout_query(ms));
            batch_to_caller.push(None);
            result_indices.push(batch.len());
            batch.push(q.clone());
            batch_to_caller.push(Some(orig_idx));
            batch.push(restore_local_statement_timeout_query());
            batch_to_caller.push(None);
        } else {
            result_indices.push(batch.len());
            batch.push(q.clone());
            batch_to_caller.push(Some(orig_idx));
        }
    }
    batch.push(control_query("COMMIT".to_string()));
    batch_to_caller.push(None);
    (batch, batch_to_caller, result_indices)
}

async fn exec_text_fallback_selects(
    conn: &mut PgConn,
    sp: Option<String>,
    retries: &[(usize, CompiledQuery)],
    caller_len: usize,
) -> Result<Vec<(usize, QueryResult)>, WireError> {
    let any_timeout = retries
        .iter()
        .any(|(_, q)| q.statement_timeout_ms.is_some());
    let qs: Vec<CompiledQuery> = retries.iter().map(|(_, q)| q.clone()).collect();
    let mut results = if sp.is_some() || any_timeout {
        let (batch, batch_to_caller, result_indices) = build_pooler_batch(&qs, sp);
        let mapped_to_caller: Vec<Option<usize>> = batch_to_caller
            .into_iter()
            .map(|idx| idx.map(|i| retries[i].0))
            .collect();
        let mut raw = conn
            .query_pipeline_with_rollback(&batch, &FlushHooks::default(), true)
            .await
            .map_err(|mut err| {
                remap_batch_error_index(&mut err, &mapped_to_caller, caller_len);
                err
            })?;
        result_indices
            .into_iter()
            .map(|bi| std::mem::take(&mut raw[bi]))
            .collect()
    } else {
        conn.query_pipeline(&qs, &FlushHooks::default()).await?
    };
    Ok(retries
        .iter()
        .zip(results.drain(..))
        .map(|((orig_idx, _), res)| (*orig_idx, res))
        .collect())
}

/// Re-run cold read-only SELECTs whose binary response returned unsupported OIDs in text format.
/// When `sp` is `Some(...)` (e.g. after a wrapper `COMMIT`), re-establishes transaction-local
/// `search_path` so `PoolMode::Transaction` retries resolve the caller's schema.
pub(crate) async fn retry_unknown_oid_selects(
    conn: &mut PgConn,
    items: &[ProbedQuery],
    pairs: &mut [(QueryResult, WireProbeOutcome)],
    sp: Option<String>,
) -> Result<(), WireError> {
    let retries = collect_text_fallback_queries(
        items
            .iter()
            .zip(pairs.iter())
            .enumerate()
            .map(|(i, (it, p))| (i, it, p)),
        |it| &it.query,
        |(res, _)| res,
        |_| true,
    );
    if retries.is_empty() {
        return Ok(());
    }
    let fixed = exec_text_fallback_selects(conn, sp, &retries, items.len()).await?;
    for (orig_idx, res) in fixed {
        pairs[orig_idx].0 = res;
    }
    Ok(())
}

fn emit_simple_flush(hooks: &FlushHooks, sql: &str, started: Instant, err: Option<&WireError>) {
    let wall_us = u64::try_from(started.elapsed().as_micros()).unwrap_or(u64::MAX);
    hooks.emit_result(
        FlushSummary {
            stmt_count: 1,
            hits: 0,
            bytes_sent: sql.len(),
            bytes_recv: 0,
            wall_us,
            err,
        },
        || {
            vec![ExecutedStmt {
                sql: sql.to_string(),
                op_tag: None,
                shape_hash: 0,
                prepared_hit: false,
                rows: 0,
                rows_affected: 0,
            }]
        },
    );
}
