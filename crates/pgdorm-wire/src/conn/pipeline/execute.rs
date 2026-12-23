//! Extended Query pipeline response decoding, stale-plan retries, and `EXPLAIN` helpers.

use std::sync::Arc;
use std::time::Instant;

use pgdorm_compiler::CompiledQuery;
use postgres_protocol::message::backend::Message;

use crate::config::PoolMode;
use crate::conn::pipeline::encode::{overlay_result_formats, BatchBufs, PreparedBind};
use crate::conn::pipeline::{
    can_retry_tx_mode_stale_plan, collect_text_fallback_queries, is_drop_table_sql,
    next_slot_columns,
};
use crate::conn::{
    parse_command_tag_rows, parse_pg_error, parse_row_description, PgConn, PreparedEntry,
};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary};
use crate::row::{ColumnMeta, PgRow, QueryResult};

pub(in crate::conn) struct PipelineResponses {
    pub(in crate::conn) results: Vec<QueryResult>,
    pub(in crate::conn) parsed_stmts: Vec<String>,
    pub(in crate::conn) newly_described: Vec<(String, Arc<Vec<ColumnMeta>>)>,
    pub(in crate::conn) pg_err: Option<WireError>,
}

struct FlushStats {
    stmt_count: u64,
    hits: u64,
    bytes_sent: usize,
    bytes_recv: usize,
    wall_us: u64,
}

fn emit_pipeline_hooks(
    hooks: &FlushHooks,
    pending: &[PreparedBind],
    results: &[QueryResult],
    stats: &FlushStats,
    err: Option<&WireError>,
) {
    hooks.emit_result(
        FlushSummary {
            stmt_count: stats.stmt_count,
            hits: stats.hits,
            bytes_sent: stats.bytes_sent,
            bytes_recv: stats.bytes_recv,
            wall_us: stats.wall_us,
            err,
        },
        || {
            pending
                .iter()
                .enumerate()
                .map(|(i, p)| {
                    let r = results.get(i);
                    ExecutedStmt {
                        sql: p.sql.clone(),
                        op_tag: p.op_tag.clone(),
                        shape_hash: p.shape_hash,
                        prepared_hit: !p.need_parse,
                        rows: r.map_or(0, |res| res.rows.len()),
                        rows_affected: r.map_or(0, |res| res.rows_affected),
                    }
                })
                .collect()
        },
    );
}

impl PgConn {
    pub(in crate::conn) fn reconcile_parsed_statements(
        &mut self,
        pending: &[PreparedBind],
        parsed_stmts: &[String],
        newly_described: &[(String, Arc<Vec<ColumnMeta>>)],
    ) {
        for p in pending {
            if !p.need_parse || !p.cacheable {
                continue;
            }
            if !parsed_stmts.iter().any(|n| n == &p.stmt_name) {
                continue;
            }
            if let Some((_, cols)) = newly_described.iter().find(|(n, _)| n == &p.stmt_name) {
                self.stmt_cache.put(
                    p.cache_key.clone(),
                    PreparedEntry {
                        name: p.stmt_name.clone(),
                        columns: Arc::clone(cols),
                    },
                );
            } else {
                self.pending_close_stmts.push(p.stmt_name.clone());
            }
        }
    }

    /// Execute a single compiled parameterized query with binary wire protocol & LRU cache.
    pub async fn query_compiled(
        &mut self,
        query: &CompiledQuery,
        hooks: &FlushHooks,
    ) -> Result<QueryResult, WireError> {
        let mut results = self
            .query_pipeline(std::slice::from_ref(query), hooks)
            .await?;
        Ok(results.remove(0))
    }

    /// Execute `queries` in a **single PostgreSQL Extended Query pipeline round-trip** (1 `Sync`).
    ///
    /// Every statement executes individually (preserving full `pg_stat_statements` visibility)
    /// while hitting the socket exactly ONCE.
    pub async fn query_pipeline(
        &mut self,
        queries: &[CompiledQuery],
        hooks: &FlushHooks,
    ) -> Result<Vec<QueryResult>, WireError> {
        self.query_pipeline_with_rollback(queries, hooks, false)
            .await
    }

    pub(crate) async fn query_pipeline_with_rollback(
        &mut self,
        queries: &[CompiledQuery],
        hooks: &FlushHooks,
        rollback_on_err: bool,
    ) -> Result<Vec<QueryResult>, WireError> {
        if queries.is_empty() {
            return Ok(Vec::new());
        }
        for q in queries {
            self.check_query_capabilities(q)?;
        }

        let (res, pending, stats) = self.exec_pipeline_raw(queries, hooks, false).await?;
        match res {
            Ok(results) => {
                emit_pipeline_hooks(hooks, &pending, &results, &stats, None);
                Ok(results)
            }
            Err(err) if err.is_stale_plan() => {
                let (to_close, evicted, is_deallocated_all) =
                    self.evict_stale_plan_entries(queries, &err);
                self.queue_close_evicted_statements(to_close);
                if rollback_on_err && (self.tx_status == b'E' || self.tx_status == b'T') {
                    let _ = self.execute_simple("ROLLBACK").await;
                }
                if (evicted
                    || can_retry_tx_mode_stale_plan(
                        self.pool_mode,
                        is_deallocated_all,
                        rollback_on_err,
                        queries.len(),
                        &err,
                    ))
                    && self.is_idle()
                {
                    // PgBouncer 1.21+ deduplicates named prepared statements by SQL text on the
                    // backend, so re-parsing a new named statement still hits PgBouncer's stale
                    // `PGBOUNCER_N` plan after `0A000`. Retrying via the unnamed statement `""`
                    // forces PostgreSQL to re-plan cleanly!
                    let force_unnamed =
                        self.pool_mode == PoolMode::Transaction && !is_deallocated_all;
                    let (retry_res, retry_pending, retry_stats) = self
                        .exec_pipeline_raw(queries, hooks, force_unnamed)
                        .await?;
                    return match retry_res {
                        Ok(results) => {
                            emit_pipeline_hooks(
                                hooks,
                                &retry_pending,
                                &results,
                                &retry_stats,
                                None,
                            );
                            Ok(results)
                        }
                        Err(retry_err) => {
                            emit_pipeline_hooks(
                                hooks,
                                &retry_pending,
                                &[],
                                &retry_stats,
                                Some(&retry_err),
                            );
                            Err(retry_err)
                        }
                    };
                }
                emit_pipeline_hooks(hooks, &pending, &[], &stats, Some(&err));
                Err(err)
            }
            Err(err) => {
                if rollback_on_err && (self.tx_status == b'E' || self.tx_status == b'T') {
                    let _ = self.execute_simple("ROLLBACK").await;
                }
                emit_pipeline_hooks(hooks, &pending, &[], &stats, Some(&err));
                Err(err)
            }
        }
    }

    pub(in crate::conn) async fn read_pipeline_responses(
        &mut self,
        pending: &[PreparedBind],
    ) -> Result<PipelineResponses, WireError> {
        let mut results: Vec<QueryResult> = Vec::with_capacity(pending.len());
        let mut idx = 0usize;
        let mut cur_cols: Arc<Vec<ColumnMeta>> = pending[0]
            .cached_columns
            .clone()
            .unwrap_or_else(|| Arc::new(Vec::new()));
        let mut cur_rows: Vec<PgRow> = Vec::new();
        let mut pg_err: Option<WireError> = None;
        let mut parsed_stmts: Vec<String> = Vec::new();
        let mut newly_described: Vec<(String, Arc<Vec<ColumnMeta>>)> = Vec::new();

        loop {
            match self.read_message().await? {
                Message::ParseComplete => {
                    if let Some(p) = pending.get(idx) {
                        if p.need_parse && !p.stmt_name.is_empty() {
                            parsed_stmts.push(p.stmt_name.clone());
                        }
                    }
                }
                Message::RowDescription(desc) => {
                    let mut parsed = parse_row_description(&desc)?;
                    if let Some(p) = pending.get(idx) {
                        overlay_result_formats(&mut parsed, &p.result_formats);
                        cur_cols = Arc::new(parsed);
                        if p.need_parse && p.cacheable {
                            newly_described.push((p.stmt_name.clone(), Arc::clone(&cur_cols)));
                        }
                    } else {
                        cur_cols = Arc::new(parsed);
                    }
                }
                Message::NoData => {
                    cur_cols = Arc::new(Vec::new());
                    if let Some(p) = pending.get(idx) {
                        if p.need_parse && p.cacheable {
                            newly_described.push((p.stmt_name.clone(), Arc::clone(&cur_cols)));
                        }
                    }
                }
                Message::DataRow(body) => {
                    cur_rows.push(PgRow::from_body(Arc::clone(&cur_cols), &body)?);
                }
                Message::CommandComplete(body) => {
                    let tag = body.tag().ok();
                    let rows_affected = tag.map(parse_command_tag_rows).unwrap_or(0);
                    results.push(QueryResult {
                        columns: Arc::clone(&cur_cols),
                        rows: std::mem::take(&mut cur_rows),
                        rows_affected,
                        rolled_back: tag == Some("ROLLBACK"),
                    });
                    idx += 1;
                    cur_cols = next_slot_columns(pending, idx, &newly_described);
                }
                Message::EmptyQueryResponse => {
                    cur_rows.clear();
                    results.push(QueryResult {
                        columns: Arc::new(Vec::new()),
                        rows: Vec::new(),
                        rows_affected: 0,
                        rolled_back: false,
                    });
                    idx += 1;
                    cur_cols = next_slot_columns(pending, idx, &newly_described);
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    let mut parsed = parse_pg_error(&err);
                    if let WireError::Postgres(ref mut pg) = parsed {
                        if pending.len() > 1 {
                            pg.stmt_index = Some(idx);
                        }
                        if let Some(p) = pending.get(idx) {
                            pg.op_tag = p.op_tag.clone();
                            pg.sql = Some(p.sql.clone());
                        }
                    }
                    pg_err = Some(parsed);
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                _ => {}
            }
        }
        Ok(PipelineResponses {
            results,
            parsed_stmts,
            newly_described,
            pg_err,
        })
    }

    async fn exec_pipeline_raw(
        &mut self,
        queries: &[CompiledQuery],
        hooks: &FlushHooks,
        force_unnamed: bool,
    ) -> Result<
        (
            Result<Vec<QueryResult>, WireError>,
            Vec<PreparedBind>,
            FlushStats,
        ),
        WireError,
    > {
        self.drain_pending_reply().await?;
        let mut pending: Vec<PreparedBind> = Vec::with_capacity(queries.len());
        // Queue unrelated LRU eviction Close(S) at the front of the pipeline and defer any
        // eviction of a statement referenced in this batch until after stmt_buf.
        let mut bufs = BatchBufs::with_capacity(2048);
        for query in queries {
            match self.prepare_and_bind(query, force_unnamed, &mut bufs) {
                Ok(prep) => pending.push(prep),
                Err(err) => {
                    self.rollback_batch_evictions(bufs);
                    return Err(err);
                }
            }
        }

        self.assemble_pipeline_write_buf(&bufs)?;

        let bytes_sent = self.write_buf.len();
        let recv_before = self.bytes_read_counter;
        let started = Instant::now();
        let deadline = self.active_deadline.take();
        let responses = if let Some(dl) = deadline {
            tokio::time::timeout(dl, async {
                self.flush_write().await?;
                self.read_pipeline_responses(&pending).await
            })
            .await
            .map_err(|_| WireError::ClientTimeout(dl))??
        } else {
            self.flush_write().await?;
            self.read_pipeline_responses(&pending).await?
        };
        let PipelineResponses {
            mut results,
            parsed_stmts,
            newly_described,
            pg_err,
        } = responses;
        self.reconcile_parsed_statements(&pending, &parsed_stmts, &newly_described);
        let wall_us = started.elapsed().as_micros() as u64;
        let bytes_recv = self.bytes_read_counter.saturating_sub(recv_before);
        self.queries_executed = self.queries_executed.saturating_add(results.len() as u64);
        let stmt_count = pending.len() as u64;
        let hits = pending.iter().filter(|p| !p.need_parse).count() as u64;
        let stats = FlushStats {
            stmt_count,
            hits,
            bytes_sent,
            bytes_recv,
            wall_us,
        };

        if pg_err.is_none() && queries.iter().any(|q| is_drop_table_sql(&q.sql)) {
            self.clear_temp_initialized();
        }
        // Cold unknown-OID text-format fallback (E1): re-execute read-only SELECTs once with
        // explicit text format for unsupported OIDs (never re-executing DML/writable CTEs!).
        let ended_tx = queries.last().is_some_and(|q| q.sql == "COMMIT");
        if pg_err.is_none() && !ended_tx && results.len() == queries.len() {
            let retry_indices = collect_text_fallback_queries(
                queries
                    .iter()
                    .zip(results.iter())
                    .enumerate()
                    .map(|(i, (q, r))| (i, q, r)),
                |q| q,
                |r| r,
                |i| pending[i].need_parse,
            );
            if !retry_indices.is_empty() {
                if let Some(counters) = &hooks.counters {
                    counters.record_flush(
                        stmt_count,
                        hits,
                        stmt_count.saturating_sub(hits),
                        wall_us,
                        false,
                    );
                }
                let retry_qs: Vec<CompiledQuery> =
                    retry_indices.iter().map(|(_, q)| q.clone()).collect();
                let (retry_res, retry_pending, retry_stats) =
                    Box::pin(self.exec_pipeline_raw(&retry_qs, hooks, false)).await?;
                match retry_res {
                    Ok(retried) => {
                        for ((orig_idx, _), fixed) in retry_indices.into_iter().zip(retried) {
                            results[orig_idx] = fixed;
                        }
                        return Ok((Ok(results), retry_pending, retry_stats));
                    }
                    Err(e) => return Ok((Err(e), retry_pending, retry_stats)),
                }
            }
        }
        let outcome = match pg_err {
            Some(err) => Err(err),
            None => Ok(results),
        };
        Ok((outcome, pending, stats))
    }
}
