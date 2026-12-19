//! Incremental row streaming (`E6`) preserving `Execute { max_rows: 0 }` and PG parallel workers.

use std::sync::Arc;
use std::time::Instant;

use pgdorm_compiler::CompiledQuery;
use postgres_protocol::message::backend::Message;

use crate::conn::pipeline::{overlay_result_formats, BatchBufs};
use crate::conn::probe::{ProbeSpec, WireProbeOutcome};
use crate::conn::{
    parse_command_tag_rows, parse_pg_error, parse_row_description, pooler_search_path_guc,
    set_local_search_path_query, PgConn, PreparedEntry,
};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary, TraceRecorder};
use crate::pool::{PgPool, PooledConn};
use crate::row::{ColumnMeta, PgRow, QueryResult};
use crate::tx::{
    control_query, restore_local_statement_timeout_query,
    save_and_set_local_statement_timeout_query, set_local_statement_timeout_query, PgTx,
};

/// Wire state for an active streaming query on a `PgConn`.
pub struct PgStreamState {
    sql: String,
    op_tag: Option<String>,
    shape_hash: u64,
    cache_key: (u64, Vec<u32>),
    stmt_name: String,
    need_parse: bool,
    cacheable: bool,
    parse_complete: bool,
    described: bool,
    result_formats: Vec<i16>,
    columns: Arc<Vec<ColumnMeta>>,
    finished: bool,
    total_rows: usize,
    rows_affected: u64,
    bytes_sent: usize,
    recv_before: usize,
    started: Instant,
    pg_err: Option<WireError>,
    restore_timeout: bool,
    skip_results: usize,
}

impl PgStreamState {
    pub const fn is_finished(&self) -> bool {
        self.finished
    }
}

impl PgConn {
    /// Flush `Parse` (if cold) + `Bind` + `Execute("", 0)` + `Close(P)` + `Sync` without reading rows yet.
    ///
    /// Keeps `max_rows = 0` so PostgreSQL parallel query workers stay enabled while rows stream
    /// incrementally in `next_stream_batch`.
    pub async fn start_stream(
        &mut self,
        query: &CompiledQuery,
    ) -> Result<PgStreamState, WireError> {
        self.start_stream_with_preamble(&[], query).await
    }

    pub(crate) async fn start_stream_with_preamble(
        &mut self,
        preamble: &[CompiledQuery],
        query: &CompiledQuery,
    ) -> Result<PgStreamState, WireError> {
        self.check_query_capabilities(query)?;
        self.drain_pending_reply().await?;
        let mut bufs = BatchBufs::with_capacity(512);
        for pre in preamble {
            if let Err(err) = self.prepare_and_bind(pre, true, &mut bufs) {
                self.rollback_batch_evictions(bufs);
                return Err(err);
            }
        }
        let prep = match self.prepare_and_bind(query, false, &mut bufs) {
            Ok(p) => p,
            Err(err) => {
                self.rollback_batch_evictions(bufs);
                return Err(err);
            }
        };
        self.assemble_pipeline_write_buf(&bufs)?;

        let bytes_sent = self.write_buf.len();
        let recv_before = self.bytes_read_counter;
        let started = Instant::now();
        self.flush_write().await?;

        Ok(PgStreamState {
            sql: prep.sql,
            op_tag: prep.op_tag,
            shape_hash: prep.shape_hash,
            cache_key: prep.cache_key,
            stmt_name: prep.stmt_name,
            need_parse: prep.need_parse,
            cacheable: prep.cacheable,
            parse_complete: false,
            described: false,
            result_formats: prep.result_formats,
            columns: prep.cached_columns.unwrap_or_else(|| Arc::new(Vec::new())),
            finished: false,
            total_rows: 0,
            rows_affected: 0,
            bytes_sent,
            recv_before,
            started,
            pg_err: None,
            restore_timeout: false,
            skip_results: preamble.len(),
        })
    }

    /// Read up to `batch_size` rows from an in-flight stream; returns `Ok(None)` when exhausted.
    pub async fn next_stream_batch(
        &mut self,
        state: &mut PgStreamState,
        batch_size: usize,
        hooks: &FlushHooks,
    ) -> Result<Option<QueryResult>, WireError> {
        if state.finished {
            return Ok(None);
        }
        let batch_size = batch_size.max(1);
        let mut rows: Vec<PgRow> = Vec::with_capacity(batch_size.min(1024));

        loop {
            match self.read_message().await? {
                Message::CommandComplete(_) | Message::EmptyQueryResponse
                    if state.skip_results > 0 =>
                {
                    state.skip_results -= 1;
                }
                Message::ParseComplete
                | Message::RowDescription(_)
                | Message::NoData
                | Message::DataRow(_)
                    if state.skip_results > 0 => {}
                Message::ParseComplete => {
                    state.parse_complete = true;
                }
                Message::RowDescription(desc) => {
                    let mut parsed = parse_row_description(&desc)?;
                    overlay_result_formats(&mut parsed, &state.result_formats);
                    state.columns = Arc::new(parsed);
                    state.described = true;
                }
                Message::NoData => {
                    state.columns = Arc::new(Vec::new());
                    state.described = true;
                }
                Message::DataRow(body) => {
                    rows.push(PgRow::from_body(Arc::clone(&state.columns), &body)?);
                    state.total_rows += 1;
                    if rows.len() >= batch_size {
                        return Ok(Some(QueryResult {
                            columns: Arc::clone(&state.columns),
                            rows,
                            rows_affected: 0,
                        }));
                    }
                }
                Message::CommandComplete(body) => {
                    state.rows_affected = body.tag().ok().map(parse_command_tag_rows).unwrap_or(0);
                }
                Message::ErrorResponse(err) if state.pg_err.is_none() => {
                    state.pg_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    state.finished = true;
                    if state.need_parse && state.cacheable {
                        if state.parse_complete && state.described {
                            self.stmt_cache.put(
                                state.cache_key.clone(),
                                PreparedEntry {
                                    name: state.stmt_name.clone(),
                                    columns: Arc::clone(&state.columns),
                                },
                            );
                        } else if state.parse_complete {
                            self.pending_close_stmts.push(state.stmt_name.clone());
                        }
                    }
                    hooks.emit_result(
                        FlushSummary {
                            stmt_count: 1,
                            hits: u64::from(!state.need_parse),
                            bytes_sent: state.bytes_sent,
                            bytes_recv: self.bytes_read_counter.saturating_sub(state.recv_before),
                            wall_us: state.started.elapsed().as_micros() as u64,
                            err: state.pg_err.as_ref(),
                        },
                        || {
                            vec![ExecutedStmt {
                                sql: state.sql.clone(),
                                op_tag: state.op_tag.clone(),
                                shape_hash: state.shape_hash,
                                prepared_hit: !state.need_parse,
                                rows: state.total_rows,
                                rows_affected: state.rows_affected,
                            }]
                        },
                    );
                    if let Some(err) = state.pg_err.take() {
                        return Err(err);
                    }
                    if rows.is_empty() {
                        return Ok(None);
                    }
                    return Ok(Some(QueryResult {
                        columns: Arc::clone(&state.columns),
                        rows,
                        rows_affected: state.rows_affected,
                    }));
                }
                _ => {}
            }
        }
    }

    /// Drain remaining messages until `ReadyForQuery` so an interrupted transaction stream stays synced.
    pub async fn drain_stream(
        &mut self,
        state: &mut PgStreamState,
        hooks: &FlushHooks,
    ) -> Result<(), WireError> {
        while !state.finished {
            match self.next_stream_batch(state, 1024, hooks).await {
                Ok(Some(_)) => {}
                Ok(None) | Err(_) => break,
            }
        }
        Ok(())
    }
}

/// Pool-owned incremental row stream. Dropping before exhaustion cancels & discards the connection.
pub struct PgRowStream {
    guard: Option<PooledConn>,
    state: PgStreamState,
    hooks: FlushHooks,
    batch_size: usize,
    in_implicit_tx: bool,
}

impl PgRowStream {
    async fn finish_implicit_tx(guard: &mut PooledConn, ok: bool) {
        if let Ok(conn) = guard.conn_or_err() {
            if conn.tx_status() == b'T' || conn.tx_status() == b'E' {
                let end = if ok && conn.tx_status() == b'T' {
                    "COMMIT"
                } else {
                    "ROLLBACK"
                };
                let _ = conn.execute_simple(end).await;
            }
        }
    }

    pub async fn next_batch(&mut self) -> Result<Option<QueryResult>, WireError> {
        let Some(guard) = self.guard.as_mut() else {
            return Ok(None);
        };
        let conn = guard.conn_or_err()?;
        let res = conn
            .next_stream_batch(&mut self.state, self.batch_size, &self.hooks)
            .await;
        match res {
            Ok(Some(batch)) => {
                if self.state.is_finished() {
                    if self.in_implicit_tx {
                        Self::finish_implicit_tx(guard, true).await;
                    }
                    self.guard.take();
                }
                Ok(Some(batch))
            }
            Ok(None) => {
                if self.in_implicit_tx {
                    Self::finish_implicit_tx(guard, true).await;
                }
                self.guard.take();
                Ok(None)
            }
            Err(err) => {
                if self.in_implicit_tx {
                    Self::finish_implicit_tx(guard, false).await;
                }
                guard.discard_if_transport_err(&err);
                self.guard.take();
                Err(err)
            }
        }
    }

    /// Explicitly close the stream. If still in-flight, discards the connection & triggers CancelRequest.
    pub fn close(&mut self) {
        self.guard.take();
    }
}

impl PgPool {
    /// Open an incremental row stream executing `query` with `Execute { max_rows: 0 }`.
    pub async fn open_stream(
        &self,
        query: &CompiledQuery,
        batch_size: usize,
    ) -> Result<PgRowStream, WireError> {
        self.open_stream_with_traces(query, batch_size, &[]).await
    }

    pub async fn open_stream_with_traces(
        &self,
        query: &CompiledQuery,
        batch_size: usize,
        traces: &[TraceRecorder],
    ) -> Result<PgRowStream, WireError> {
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us(), traces);
        let sp = pooler_search_path_guc(self.config());
        let in_implicit_tx = sp.is_some() || query.statement_timeout_ms.is_some();
        let preamble = if in_implicit_tx {
            let mut p = vec![control_query("BEGIN".to_string())];
            if let Some(sp_guc) = sp {
                p.push(set_local_search_path_query(sp_guc));
            }
            if let Some(ms) = query.statement_timeout_ms {
                p.push(set_local_statement_timeout_query(ms));
            }
            p
        } else {
            Vec::new()
        };
        let state = match guard
            .conn_or_err()?
            .start_stream_with_preamble(&preamble, query)
            .await
        {
            Ok(s) => s,
            Err(err) => {
                guard.discard_if_transport_err(&err);
                return Err(err);
            }
        };
        Ok(PgRowStream {
            guard: Some(guard),
            state,
            hooks,
            batch_size: batch_size.max(1),
            in_implicit_tx,
        })
    }

    /// Open a streaming query while running its read-only coverage probe inside the same snapshot.
    pub async fn open_stream_with_probe(
        &self,
        query: &CompiledQuery,
        probe: &ProbeSpec,
        batch_size: usize,
    ) -> Result<(PgRowStream, WireProbeOutcome), WireError> {
        self.open_stream_with_probe_and_traces(query, probe, batch_size, &[])
            .await
    }

    pub async fn open_stream_with_probe_and_traces(
        &self,
        query: &CompiledQuery,
        probe: &ProbeSpec,
        batch_size: usize,
        traces: &[TraceRecorder],
    ) -> Result<(PgRowStream, WireProbeOutcome), WireError> {
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us(), traces);
        let sp = pooler_search_path_guc(self.config());
        let begin_sql = if probe.has_row_lock {
            "BEGIN"
        } else {
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
        };
        let mut preamble = vec![control_query(begin_sql.to_owned())];
        if let Some(sp_guc) = sp {
            preamble.push(set_local_search_path_query(sp_guc));
        }
        if let Some(ms) = query.statement_timeout_ms {
            preamble.push(set_local_statement_timeout_query(ms));
        }
        let outcome = match guard
            .conn_or_err()?
            .run_silent_savepoint_probe(&preamble, probe)
            .await
        {
            Ok(out) => out,
            Err(err) => {
                PgRowStream::finish_implicit_tx(&mut guard, false).await;
                guard.discard_if_transport_err(&err);
                return Err(err);
            }
        };
        let state = match guard.conn_or_err()?.start_stream(query).await {
            Ok(s) => s,
            Err(err) => {
                PgRowStream::finish_implicit_tx(&mut guard, false).await;
                guard.discard_if_transport_err(&err);
                return Err(err);
            }
        };
        Ok((
            PgRowStream {
                guard: Some(guard),
                state,
                hooks,
                batch_size: batch_size.max(1),
                in_implicit_tx: true,
            },
            outcome,
        ))
    }
}

impl PgTx {
    async fn maybe_restore_stream_timeout(&mut self, restore: bool) {
        if restore {
            if let Ok(conn) = self.conn_mut() {
                if conn.tx_status() == b'T' {
                    let q = restore_local_statement_timeout_query();
                    let _ = conn.query_pipeline(&[q], &FlushHooks::default()).await;
                }
            }
        }
    }

    /// Drain any in-flight incremental stream on this tx so subsequent commands stay synced.
    pub async fn drain_active_stream(&mut self) -> Result<(), WireError> {
        if let Some((mut state, hooks)) = self.active_stream.take() {
            let restore = state.restore_timeout;
            if let Ok(conn) = self.conn_mut() {
                conn.drain_stream(&mut state, &hooks).await?;
            }
            self.maybe_restore_stream_timeout(restore).await;
        }
        Ok(())
    }

    /// Start an incremental row stream inside this pinned transaction (sending lazy `BEGIN` first).
    pub async fn start_stream(&mut self, query: &CompiledQuery) -> Result<(), WireError> {
        self.start_stream_with_traces(query, &[]).await
    }

    pub async fn start_stream_with_traces(
        &mut self,
        query: &CompiledQuery,
        traces: &[TraceRecorder],
    ) -> Result<(), WireError> {
        self.drain_active_stream().await?;
        let mut preamble = self.take_start_preamble();
        let hooks = self.take_hooks(traces);
        let restore_timeout = if let Some(ms) = query.statement_timeout_ms {
            preamble.push(save_and_set_local_statement_timeout_query(ms));
            true
        } else {
            false
        };
        let conn = self.conn_mut()?;
        let mut state = conn.start_stream_with_preamble(&preamble, query).await?;
        state.restore_timeout = restore_timeout;
        self.active_stream = Some((Box::new(state), hooks));
        Ok(())
    }

    /// Start a streaming query inside this pinned transaction after running its silent coverage probe.
    pub async fn start_stream_with_probe(
        &mut self,
        query: &CompiledQuery,
        probe: &ProbeSpec,
    ) -> Result<WireProbeOutcome, WireError> {
        self.start_stream_with_probe_and_traces(query, probe, &[])
            .await
    }

    pub async fn start_stream_with_probe_and_traces(
        &mut self,
        query: &CompiledQuery,
        probe: &ProbeSpec,
        traces: &[TraceRecorder],
    ) -> Result<WireProbeOutcome, WireError> {
        self.drain_active_stream().await?;
        let preamble = self.take_start_preamble();
        let outcome = self
            .conn_mut()?
            .run_silent_savepoint_probe(&preamble, probe)
            .await?;
        self.start_stream_with_traces(query, traces).await?;
        Ok(outcome)
    }

    pub async fn next_stream_batch(
        &mut self,
        batch_size: usize,
    ) -> Result<Option<QueryResult>, WireError> {
        let Some((mut state, hooks)) = self.active_stream.take() else {
            return Ok(None);
        };
        let conn = self.conn_mut()?;
        let res = conn.next_stream_batch(&mut state, batch_size, &hooks).await;
        if !state.is_finished() && res.is_ok() {
            self.active_stream = Some((state, hooks));
        } else {
            self.maybe_restore_stream_timeout(state.restore_timeout)
                .await;
        }
        res
    }
}
