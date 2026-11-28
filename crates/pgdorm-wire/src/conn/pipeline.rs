//! Extended Query pipeline execution (`1-RTT Sync`), LRU prepared-statement recovery, and EXPLAIN.

use std::sync::Arc;
use std::time::Instant;

use bytes::BytesMut;
use pgdorm_compiler::{compile_explain, CompiledQuery};
use pgdorm_ir::Value;
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;

use crate::codec::encode_value;
use crate::config::PoolMode;
use crate::conn::{
    parse_command_tag_rows, parse_pg_error, parse_row_description, PgConn, PreparedEntry,
    STMT_CACHE_CAPACITY,
};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, WireFlushEvent};
use crate::row::{ColumnMeta, PgRow, QueryResult};

impl PgConn {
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
        if queries.is_empty() {
            return Ok(Vec::new());
        }
        for q in queries {
            if q.requires_pg19 && !self.capabilities.is_pg19_or_newer() {
                return Err(WireError::UnsupportedFeature {
                    feature: "PostgreSQL 19 SQL feature (e.g. ON CONFLICT DO SELECT)",
                    required_major: 19,
                    actual: self.capabilities.server_version_num(),
                });
            }
        }

        match self.exec_pipeline_once(queries, hooks, false).await {
            Ok(res) => Ok(res),
            Err(err) if err.is_stale_plan() => {
                let is_deallocated_all = matches!(
                    &err,
                    WireError::Postgres(pg) if pg.sqlstate == "26000"
                );
                let mut evicted = false;
                if is_deallocated_all {
                    if !self.stmt_cache.is_empty() {
                        self.stmt_cache.clear();
                        evicted = true;
                    }
                } else {
                    for q in queries {
                        if self.prepared_statements && q.is_safe_to_cache_prepared {
                            let oids: Vec<u32> = q.param_types.iter().map(|t| t.pg_oid()).collect();
                            let key = (q.shape_hash, oids);
                            if self.pool_mode == PoolMode::Transaction {
                                self.unnamed_pinned.insert(key.clone());
                            }
                            if let Some(old) = self.stmt_cache.pop(&key) {
                                if self.is_idle() {
                                    self.close_statement(&old.name).await.ok();
                                }
                                evicted = true;
                            }
                        }
                    }
                }
                if evicted && self.is_idle() {
                    // PgBouncer 1.21+ deduplicates named prepared statements by SQL text on the
                    // backend, so re-parsing a new named statement still hits PgBouncer's stale
                    // `PGBOUNCER_N` plan after `0A000`. Retrying via the unnamed statement `""`
                    // forces PostgreSQL to re-plan cleanly!
                    let force_unnamed =
                        self.pool_mode == PoolMode::Transaction && !is_deallocated_all;
                    return self.exec_pipeline_once(queries, hooks, force_unnamed).await;
                }
                Err(err)
            }
            Err(err) => Err(err),
        }
    }

    async fn exec_pipeline_once(
        &mut self,
        queries: &[CompiledQuery],
        hooks: &FlushHooks,
        force_unnamed: bool,
    ) -> Result<Vec<QueryResult>, WireError> {
        struct PendingStmt {
            sql: String,
            op_tag: Option<String>,
            shape_hash: u64,
            cache_key: (u64, Vec<u32>),
            stmt_name: String,
            need_parse: bool,
            cacheable: bool,
            cached_columns: Option<Arc<Vec<ColumnMeta>>>,
            result_formats: Vec<i16>,
        }

        self.write_buf.clear();
        let mut pending: Vec<PendingStmt> = Vec::with_capacity(queries.len());
        // Track statements newly parsed earlier inside this same pipeline batch so duplicate
        // shapes in one pipeline reuse the same statement name cleanly without re-parsing!
        let mut batch_parsed: Vec<((u64, Vec<u32>), String)> = Vec::new();
        // Queue all LRU eviction Close(S) messages at the front of the pipeline so a mid-pipeline
        // error in user statements can never cause PostgreSQL to skip statement deallocation.
        let mut stmt_buf = BytesMut::with_capacity(2048);

        for query in queries {
            let param_oids: Vec<u32> = query.param_types.iter().map(|t| t.pg_oid()).collect();
            let cache_key = (query.shape_hash, param_oids.clone());

            let base_cacheable = !force_unnamed
                && self.prepared_statements
                && query.is_safe_to_cache_prepared
                && !self.unnamed_pinned.contains(&cache_key);
            let meets_threshold = if !base_cacheable {
                false
            } else if self.prepare_threshold <= 1 || self.stmt_cache.contains(&cache_key) {
                true
            } else {
                if self.shape_counts.len() >= 4096 && !self.shape_counts.contains_key(&cache_key) {
                    self.shape_counts.clear();
                }
                let count = self.shape_counts.entry(cache_key.clone()).or_insert(0);
                *count = count.saturating_add(1);
                *count >= self.prepare_threshold
            };
            let cacheable = base_cacheable && meets_threshold;
            let cached = if cacheable {
                self.stmt_cache.get(&cache_key).cloned()
            } else {
                None
            };
            let in_batch = if cached.is_none() && cacheable {
                batch_parsed
                    .iter()
                    .find(|(k, _)| k == &cache_key)
                    .map(|(_, name)| name.clone())
            } else {
                None
            };

            let (stmt_name, need_parse, cached_columns) = if let Some(entry) = cached {
                (entry.name, false, Some(entry.columns))
            } else if let Some(name) = in_batch {
                (name, false, None)
            } else if cacheable {
                if self.stmt_cache.len() + batch_parsed.len() >= STMT_CACHE_CAPACITY {
                    if let Some((_, old)) = self.stmt_cache.pop_lru() {
                        frontend::close(b'S', &old.name, &mut self.write_buf)?;
                    }
                }
                self.next_stmt_id += 1;
                let name = format!("s{}", self.next_stmt_id);
                batch_parsed.push((cache_key.clone(), name.clone()));
                (name, true, None)
            } else {
                (String::new(), true, None)
            };

            if need_parse {
                frontend::parse(
                    &stmt_name,
                    &query.sql,
                    param_oids.iter().copied(),
                    &mut stmt_buf,
                )?;
                frontend::describe(b'S', &stmt_name, &mut stmt_buf)?;
            }

            let param_formats = query.param_types.iter().map(|ty| {
                if matches!(ty, pgdorm_ir::PgType::Custom(_)) {
                    0i16
                } else {
                    1i16
                }
            });
            let result_formats: Vec<i16> = if !query.result_formats.is_empty() {
                query.result_formats.clone()
            } else {
                match &cached_columns {
                    Some(cols) if !cols.is_empty() => cols
                        .iter()
                        .map(|c| {
                            if crate::codec::is_binary_supported_oid(c.pg_oid) {
                                1i16
                            } else {
                                0i16
                            }
                        })
                        .collect(),
                    _ => vec![1i16],
                }
            };
            let cached_columns = cached_columns.map(|cols| {
                let updated: Vec<ColumnMeta> = cols
                    .iter()
                    .enumerate()
                    .map(|(i, c)| ColumnMeta {
                        name: c.name.clone(),
                        pg_oid: c.pg_oid,
                        format: if result_formats.len() == 1 {
                            result_formats[0]
                        } else {
                            *result_formats.get(i).unwrap_or(&1)
                        },
                    })
                    .collect();
                Arc::new(updated)
            });
            frontend::bind(
                "",
                &stmt_name,
                param_formats,
                query.params.iter(),
                |val, buf| {
                    encode_value(val, buf)
                        .map_err(|e| Box::new(e) as Box<dyn std::error::Error + Sync + Send>)
                },
                result_formats.iter().copied(),
                &mut stmt_buf,
            )
            .map_err(|e| match e {
                frontend::BindError::Conversion(err) => WireError::Codec(err.to_string()),
                frontend::BindError::Serialization(io) => WireError::Io(io),
            })?;

            // Under transaction pooling (PgBouncer), a cache hit can land on a different PG
            // backend that freshly prepared the statement after an ALTER COLUMN TYPE (no 0A000).
            // Sending Describe(Portal) in the same pipeline costs 0 RTTs and keeps RowDescription
            // OIDs exact for binary decoding.
            if !need_parse && self.pool_mode == PoolMode::Transaction {
                frontend::describe(b'P', "", &mut stmt_buf)?;
            }

            // Always `max_rows = 0` so PG never disables parallel query workers!
            frontend::execute("", 0, &mut stmt_buf)?;
            // Eagerly release portal memory
            frontend::close(b'P', "", &mut stmt_buf)?;

            pending.push(PendingStmt {
                sql: query.sql.clone(),
                op_tag: query.op_tag.clone(),
                shape_hash: query.shape_hash,
                cache_key,
                stmt_name,
                need_parse,
                cacheable,
                cached_columns,
                result_formats,
            });
        }

        self.write_buf.extend_from_slice(&stmt_buf);
        // Single Sync for the ENTIRE pipeline batch => 1 network round-trip!
        frontend::sync(&mut self.write_buf);

        let bytes_sent = self.write_buf.len();
        let recv_before = self.bytes_read_counter;
        let started = Instant::now();
        self.flush_write().await?;

        let mut results: Vec<QueryResult> = Vec::with_capacity(pending.len());
        let mut idx = 0usize;
        let mut cur_cols: Arc<Vec<ColumnMeta>> = pending[0]
            .cached_columns
            .clone()
            .unwrap_or_else(|| Arc::new(Vec::new()));
        let mut cur_rows: Vec<PgRow> = Vec::new();
        let mut pg_err: Option<WireError> = None;

        // Track newly described column metadata within this pipeline so duplicate shapes share it
        let mut newly_described: Vec<(String, Arc<Vec<ColumnMeta>>)> = Vec::new();

        loop {
            match self.read_message().await? {
                Message::RowDescription(desc) => {
                    let mut parsed = parse_row_description(&desc)?;
                    // `Describe(Statement)` always reports `format = 0` because Bind has not yet
                    // chosen result formats. Overlay the actual formats requested in `Bind`.
                    if let Some(p) = pending.get(idx) {
                        for (i, col) in parsed.iter_mut().enumerate() {
                            col.format = if p.result_formats.len() == 1 {
                                p.result_formats[0]
                            } else {
                                *p.result_formats.get(i).unwrap_or(&1)
                            };
                        }
                    }
                    cur_cols = Arc::new(parsed);
                    if idx < pending.len() {
                        newly_described
                            .push((pending[idx].stmt_name.clone(), Arc::clone(&cur_cols)));
                    }
                }
                Message::NoData => {
                    cur_cols = Arc::new(Vec::new());
                    if idx < pending.len() {
                        newly_described
                            .push((pending[idx].stmt_name.clone(), Arc::clone(&cur_cols)));
                    }
                }
                Message::DataRow(body) => {
                    cur_rows.push(PgRow::from_body(Arc::clone(&cur_cols), &body)?);
                }
                Message::CommandComplete(body) => {
                    let rows_affected = body.tag().ok().map(parse_command_tag_rows).unwrap_or(0);
                    results.push(QueryResult {
                        columns: Arc::clone(&cur_cols),
                        rows: std::mem::take(&mut cur_rows),
                        rows_affected,
                    });
                    idx += 1;
                    if idx < pending.len() {
                        cur_cols = pending[idx]
                            .cached_columns
                            .clone()
                            .or_else(|| {
                                newly_described
                                    .iter()
                                    .find(|(n, _)| n == &pending[idx].stmt_name)
                                    .map(|(_, c)| Arc::clone(c))
                            })
                            .unwrap_or_else(|| Arc::new(Vec::new()));
                    }
                }
                Message::EmptyQueryResponse => {
                    results.push(QueryResult {
                        columns: Arc::new(Vec::new()),
                        rows: Vec::new(),
                        rows_affected: 0,
                    });
                    idx += 1;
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

        // Commit statements that actually completed Parse+Describe on the backend before any error
        // (prepared statements survive transaction rollback, so skipping them would leak past cap).
        for p in &pending {
            if p.need_parse && p.cacheable {
                if let Some((_, cols)) = newly_described.iter().find(|(n, _)| n == &p.stmt_name) {
                    self.stmt_cache.put(
                        p.cache_key.clone(),
                        PreparedEntry {
                            name: p.stmt_name.clone(),
                            columns: Arc::clone(cols),
                        },
                    );
                }
            }
        }

        let wall_us = started.elapsed().as_micros() as u64;
        let bytes_recv = self.bytes_read_counter.saturating_sub(recv_before);
        self.queries_executed = self.queries_executed.saturating_add(pending.len() as u64);

        let hits = pending.iter().filter(|p| !p.need_parse).count() as u64;
        let misses = (pending.len() as u64).saturating_sub(hits);
        if let Some(counters) = &hooks.counters {
            counters.record_flush(pending.len() as u64, hits, misses, pg_err.is_some());
        }

        if let Some(err) = pg_err {
            if hooks.wants_event() {
                let (error_sqlstate, error_message) = match &err {
                    WireError::Postgres(pg) => {
                        (Some(pg.sqlstate.clone()), Some(pg.message.clone()))
                    }
                    other => (None, Some(other.to_string())),
                };
                let executed = pending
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
                    .collect();
                hooks.emit(WireFlushEvent {
                    wave_index: 0,
                    statements: executed,
                    sync_count: 1,
                    bytes_sent,
                    bytes_recv,
                    wall_us,
                    pool_wait_us: hooks.pool_wait_us,
                    error_sqlstate,
                    error_message,
                });
            }
            return Err(err);
        }

        // Cold unknown-OID text-format fallback (E1): if a cold single-statement read returned
        // an unknown/extension OID in binary format, re-execute once now that `stmt_cache` has
        // `RowDescription` so `Bind` requests text format (`format = 0`) for those columns.
        if queries.len() == 1 && results.len() == 1 && pending[0].need_parse && pending[0].cacheable
        {
            let trimmed = pending[0].sql.trim_start();
            let is_read = trimmed.starts_with("SELECT") || trimmed.starts_with("WITH");
            let has_unknown_binary = results[0]
                .columns
                .iter()
                .any(|c| c.format == 1 && !crate::codec::is_binary_supported_oid(c.pg_oid));
            if is_read && has_unknown_binary {
                return Box::pin(self.exec_pipeline_once(queries, hooks, false)).await;
            }
        }

        if hooks.wants_event() {
            let executed = pending
                .iter()
                .zip(results.iter())
                .map(|(p, r)| ExecutedStmt {
                    sql: p.sql.clone(),
                    op_tag: p.op_tag.clone(),
                    shape_hash: p.shape_hash,
                    prepared_hit: !p.need_parse,
                    rows: r.rows.len(),
                    rows_affected: r.rows_affected,
                })
                .collect();
            hooks.emit(WireFlushEvent {
                wave_index: 0,
                statements: executed,
                sync_count: 1,
                bytes_sent,
                bytes_recv,
                wall_us,
                pool_wait_us: hooks.pool_wait_us,
                error_sqlstate: None,
                error_message: None,
            });
        }

        Ok(results)
    }

    /// Run `EXPLAIN (FORMAT JSON...)` inside a rolled-back transaction, optionally setting
    /// `SET LOCAL enable_seqscan = off` for deterministic small-table index usability checks!
    pub async fn explain_compiled(
        &mut self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
    ) -> Result<String, WireError> {
        let begin_sql = if disable_seqscan {
            "BEGIN; SET LOCAL enable_seqscan = off;"
        } else {
            "BEGIN;"
        };
        self.execute_simple(begin_sql).await?;

        let explain_q = compile_explain(query, analyze, buffers);
        let no_hooks = FlushHooks::default();
        let res = self.query_compiled(&explain_q, &no_hooks).await;
        // Always rollback so DML EXPLAIN ANALYZE never mutates state and SET LOCAL never leaks!
        let _ = self.execute_simple("ROLLBACK;").await;

        let qr = res?;
        let row = qr
            .rows
            .first()
            .ok_or_else(|| WireError::Protocol("EXPLAIN returned no rows".into()))?;
        match row.decode_col(0)? {
            Value::Text(json) | Value::Json(json) => Ok(json),
            other => Err(WireError::Codec(format!(
                "expected EXPLAIN JSON text, got {other:?}"
            ))),
        }
    }
}
