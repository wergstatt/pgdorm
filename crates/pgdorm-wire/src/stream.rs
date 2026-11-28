//! Incremental row streaming (`E6`) preserving `Execute { max_rows: 0 }` and PG parallel workers.

use std::sync::Arc;
use std::time::Instant;

use bytes::BytesMut;
use pgdorm_compiler::CompiledQuery;
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;

use crate::conn::pipeline::overlay_result_formats;
use crate::conn::{
    parse_command_tag_rows, parse_pg_error, parse_row_description, PgConn, PreparedEntry,
};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary};
use crate::pool::{PgPool, PooledConn};
use crate::row::{ColumnMeta, PgRow, QueryResult};
use crate::tx::PgTx;

/// Wire state for an active streaming query on a `PgConn`.
pub struct PgStreamState {
    sql: String,
    op_tag: Option<String>,
    shape_hash: u64,
    cache_key: (u64, Vec<u32>),
    stmt_name: String,
    need_parse: bool,
    cacheable: bool,
    result_formats: Vec<i16>,
    columns: Arc<Vec<ColumnMeta>>,
    finished: bool,
    total_rows: usize,
    rows_affected: u64,
    bytes_sent: usize,
    recv_before: usize,
    started: Instant,
    pg_err: Option<WireError>,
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
        self.check_query_capabilities(query)?;
        self.write_buf.clear();
        let mut batch_parsed = Vec::new();
        let mut stmt_buf = BytesMut::with_capacity(512);
        let prep = self.prepare_and_bind(query, false, &mut batch_parsed, &mut stmt_buf)?;
        self.write_buf.extend_from_slice(&stmt_buf);
        frontend::sync(&mut self.write_buf);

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
            result_formats: prep.result_formats,
            columns: prep.cached_columns.unwrap_or_else(|| Arc::new(Vec::new())),
            finished: false,
            total_rows: 0,
            rows_affected: 0,
            bytes_sent,
            recv_before,
            started,
            pg_err: None,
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
                Message::RowDescription(desc) => {
                    let mut parsed = parse_row_description(&desc)?;
                    overlay_result_formats(&mut parsed, &state.result_formats);
                    state.columns = Arc::new(parsed);
                }
                Message::NoData => {
                    state.columns = Arc::new(Vec::new());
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
                    if state.need_parse && state.cacheable && state.pg_err.is_none() {
                        self.stmt_cache.put(
                            state.cache_key.clone(),
                            PreparedEntry {
                                name: state.stmt_name.clone(),
                                columns: Arc::clone(&state.columns),
                            },
                        );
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
}

impl PgRowStream {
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
                    self.guard.take();
                }
                Ok(Some(batch))
            }
            Ok(None) => {
                self.guard.take();
                Ok(None)
            }
            Err(err) => {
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
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us());
        let state = match guard.conn_or_err()?.start_stream(query).await {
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
        })
    }
}

impl PgTx {
    /// Drain any in-flight incremental stream on this tx so subsequent commands stay synced.
    pub async fn drain_active_stream(&mut self) -> Result<(), WireError> {
        if let Some((mut state, hooks)) = self.active_stream.take() {
            if let Ok(conn) = self.conn_mut() {
                conn.drain_stream(&mut state, &hooks).await?;
            }
        }
        Ok(())
    }

    /// Start an incremental row stream inside this pinned transaction (sending lazy `BEGIN` first).
    pub async fn start_stream(&mut self, query: &CompiledQuery) -> Result<(), WireError> {
        self.drain_active_stream().await?;
        self.ensure_started().await?;
        let hooks = self.take_hooks();
        let conn = self.conn_mut()?;
        let state = conn.start_stream(query).await?;
        self.active_stream = Some((Box::new(state), hooks));
        Ok(())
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
        }
        res
    }
}
