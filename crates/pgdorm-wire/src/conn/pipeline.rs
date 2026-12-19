//! Extended Query pipeline execution (`1-RTT Sync`), LRU prepared-statement recovery, and EXPLAIN.

use std::sync::Arc;
use std::time::Instant;

use bytes::BytesMut;
use pgdorm_compiler::{compile_explain_opts, CompiledQuery};
use pgdorm_ir::Value;
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;

use crate::codec::{encode_value, is_binary_supported_oid};
use crate::config::PoolMode;
use crate::conn::{
    parse_command_tag_rows, parse_pg_error, parse_row_description, PgConn, PreparedEntry,
    STMT_CACHE_CAPACITY,
};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary};
use crate::row::{ColumnMeta, PgRow, QueryResult};

pub(crate) struct PreparedBind {
    pub(crate) sql: String,
    pub(crate) op_tag: Option<String>,
    pub(crate) shape_hash: u64,
    pub(crate) cache_key: (u64, Vec<u32>),
    pub(crate) stmt_name: String,
    pub(crate) need_parse: bool,
    pub(crate) cacheable: bool,
    pub(crate) cached_columns: Option<Arc<Vec<ColumnMeta>>>,
    pub(crate) result_formats: Vec<i16>,
}

pub(super) struct PipelineResponses {
    pub(super) results: Vec<QueryResult>,
    pub(super) parsed_stmts: Vec<String>,
    pub(super) newly_described: Vec<(String, Arc<Vec<ColumnMeta>>)>,
    pub(super) pg_err: Option<WireError>,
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

pub(crate) struct BatchBufs {
    pub(crate) parsed: Vec<((u64, Vec<u32>), String)>,
    pub(crate) used_names: Vec<String>,
    pub(crate) evicted: Vec<((u64, Vec<u32>), PreparedEntry)>,
    pub(crate) pre_close: BytesMut,
    pub(crate) stmts: BytesMut,
    pub(crate) post_close: BytesMut,
}

impl BatchBufs {
    pub(crate) fn with_capacity(cap: usize) -> Self {
        Self {
            parsed: Vec::new(),
            used_names: Vec::new(),
            evicted: Vec::new(),
            pre_close: BytesMut::new(),
            stmts: BytesMut::with_capacity(cap),
            post_close: BytesMut::new(),
        }
    }
}

pub(crate) fn is_drop_table_sql(sql: &str) -> bool {
    crate::conn::sql_lex::matches_leading_keywords(sql, &["DROP", "TABLE"])
}

pub(crate) fn is_read_only_select_sql(sql: &str) -> bool {
    let s = sql.trim_start();
    if s.starts_with("SELECT") {
        return true;
    }
    s.starts_with("WITH")
        && !s.contains("INSERT INTO ")
        && !s.contains("UPDATE ")
        && !s.contains("DELETE FROM ")
        && !s.contains("MERGE INTO ")
}

fn ensure_column_formats(
    cols: Arc<Vec<ColumnMeta>>,
    result_formats: &[i16],
) -> Arc<Vec<ColumnMeta>> {
    let matches = cols.iter().enumerate().all(|(i, c)| {
        let want = if result_formats.len() == 1 {
            result_formats[0]
        } else {
            *result_formats.get(i).unwrap_or(&1)
        };
        c.format == want
    });
    if matches {
        return cols;
    }
    let mut updated: Vec<ColumnMeta> = cols.as_ref().clone();
    overlay_result_formats(&mut updated, result_formats);
    Arc::new(updated)
}

fn encode_stmt_frames(
    query: &CompiledQuery,
    stmt_name: &str,
    param_oids: &[u32],
    need_parse: bool,
    need_describe_p: bool,
    result_formats: &[i16],
    frame: &mut BytesMut,
) -> Result<(), WireError> {
    if need_parse {
        frontend::parse(stmt_name, &query.sql, param_oids.iter().copied(), frame)?;
        frontend::describe(b'S', stmt_name, frame)?;
    }
    let param_formats = query
        .param_types
        .iter()
        .map(|ty| i16::from(!ty.uses_text_param_format()));
    frontend::bind(
        "",
        stmt_name,
        param_formats,
        query.params.iter(),
        |val, buf| {
            encode_value(val, buf)
                .map_err(|e| Box::new(e) as Box<dyn std::error::Error + Sync + Send>)
        },
        result_formats.iter().copied(),
        frame,
    )
    .map_err(|e| match e {
        frontend::BindError::Conversion(err) => WireError::Codec(err.to_string()),
        frontend::BindError::Serialization(io) => WireError::Io(io),
    })?;
    // Transaction pooling (PgBouncer) can switch backends after ALTER COLUMN TYPE without 0A000.
    if need_describe_p {
        frontend::describe(b'P', "", frame)?;
    }
    frontend::execute("", 0, frame)?;
    frontend::close(b'P', "", frame)?;
    Ok(())
}

/// Overlay `Bind`'s requested result formats onto `ColumnMeta` (`Describe` always reports `0`).
pub(crate) fn overlay_result_formats(cols: &mut [ColumnMeta], result_formats: &[i16]) {
    for (i, col) in cols.iter_mut().enumerate() {
        col.format = if result_formats.len() == 1 {
            result_formats[0]
        } else {
            *result_formats.get(i).unwrap_or(&1)
        };
    }
}

fn resolve_result_formats(
    query_formats: &[i16],
    cached_columns: Option<&[ColumnMeta]>,
) -> Vec<i16> {
    if let Some(cols) = cached_columns.filter(|c| !c.is_empty()) {
        cols.iter()
            .enumerate()
            .map(|(i, c)| {
                let compile_fmt = if query_formats.len() == 1 {
                    query_formats[0]
                } else {
                    *query_formats.get(i).unwrap_or(&1)
                };
                i16::from(compile_fmt != 0 && is_binary_supported_oid(c.pg_oid))
            })
            .collect()
    } else if !query_formats.is_empty() {
        query_formats.to_vec()
    } else {
        vec![1i16]
    }
}

fn next_slot_columns(
    pending: &[PreparedBind],
    idx: usize,
    newly_described: &[(String, Arc<Vec<ColumnMeta>>)],
) -> Arc<Vec<ColumnMeta>> {
    let Some(p) = pending.get(idx) else {
        return Arc::new(Vec::new());
    };
    p.cached_columns
        .clone()
        .or_else(|| {
            newly_described
                .iter()
                .find(|(n, _)| n == &p.stmt_name)
                .map(|(_, c)| Arc::clone(c))
        })
        .unwrap_or_else(|| Arc::new(Vec::new()))
}

/// Collect read-only SELECT queries whose cold binary response included unsupported OIDs so
/// they can be re-executed once with explicit text result format (`format = 0`).
pub(crate) fn collect_text_fallback_queries<'a, Q, R>(
    items: impl IntoIterator<Item = (usize, &'a Q, &'a R)>,
    get_query: impl Fn(&Q) -> &CompiledQuery,
    get_result: impl Fn(&R) -> &QueryResult,
    should_check: impl Fn(usize) -> bool,
) -> Vec<(usize, CompiledQuery)>
where
    Q: 'a,
    R: 'a,
{
    items
        .into_iter()
        .filter_map(|(orig_idx, q_item, r_item)| {
            if !should_check(orig_idx) {
                return None;
            }
            let q = get_query(q_item);
            let res = get_result(r_item);
            if is_read_only_select_sql(&q.sql)
                && res
                    .columns
                    .iter()
                    .any(|c| c.format == 1 && !is_binary_supported_oid(c.pg_oid))
            {
                let mut fixed = q.clone();
                fixed.result_formats = res
                    .columns
                    .iter()
                    .map(|c| i16::from(is_binary_supported_oid(c.pg_oid)))
                    .collect();
                Some((orig_idx, fixed))
            } else {
                None
            }
        })
        .collect()
}

impl PgConn {
    pub(crate) fn check_query_capabilities(&self, query: &CompiledQuery) -> Result<(), WireError> {
        if query.requires_pg19 && !self.capabilities.is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 SQL feature (e.g. ON CONFLICT DO SELECT)",
                required_major: 19,
                actual: self.capabilities.server_version_num(),
            });
        }
        Ok(())
    }

    fn should_cache_shape(
        &mut self,
        query: &CompiledQuery,
        cache_key: &(u64, Vec<u32>),
        force_unnamed: bool,
    ) -> bool {
        let base_cacheable = !force_unnamed
            && self.prepared_statements
            && query.is_safe_to_cache_prepared
            && query.shape_hash != 0
            && !self.unnamed_pinned.contains(cache_key);
        if !base_cacheable {
            return false;
        }
        if self.prepare_threshold <= 1 || self.stmt_cache.contains(cache_key) {
            return true;
        }
        if self.shape_counts.len() >= 4096 && !self.shape_counts.contains_key(cache_key) {
            self.shape_counts.clear();
        }
        let count = self.shape_counts.entry(cache_key.clone()).or_insert(0);
        *count = count.saturating_add(1);
        *count >= self.prepare_threshold
    }

    pub(crate) fn rollback_batch_evictions(&mut self, bufs: BatchBufs) {
        for (key, entry) in bufs.evicted.into_iter().rev() {
            self.stmt_cache.put(key, entry);
        }
    }

    pub(crate) fn assemble_pipeline_write_buf(
        &mut self,
        bufs: &BatchBufs,
    ) -> Result<(), WireError> {
        self.write_buf.clear();
        for name in self.pending_close_stmts.drain(..) {
            frontend::close(b'S', &name, &mut self.write_buf)?;
        }
        self.write_buf.extend_from_slice(&bufs.pre_close);
        self.write_buf.extend_from_slice(&bufs.stmts);
        self.write_buf.extend_from_slice(&bufs.post_close);
        frontend::sync(&mut self.write_buf);
        Ok(())
    }

    pub(super) fn reconcile_parsed_statements(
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

    fn commit_prepared_alloc(
        &mut self,
        cache_key: &(u64, Vec<u32>),
        stmt_name: &str,
        bufs: &mut BatchBufs,
    ) -> Result<(), WireError> {
        if self.stmt_cache.len() + bufs.parsed.len() >= STMT_CACHE_CAPACITY {
            if let Some((old_key, old)) = self.stmt_cache.pop_lru() {
                let close_dst = if bufs.used_names.iter().any(|n| n == &old.name) {
                    &mut bufs.post_close
                } else {
                    &mut bufs.pre_close
                };
                frontend::close(b'S', &old.name, close_dst)?;
                bufs.evicted.push((old_key, old));
            }
        }
        self.next_stmt_id += 1;
        bufs.parsed.push((cache_key.clone(), stmt_name.to_owned()));
        Ok(())
    }

    /// Encode `Parse` (if cold) + `Bind` + optional `Describe(P)` + `Execute("", 0)` + `Close(P)`
    /// into `bufs.stmts`, queuing LRU eviction `Close(S)` onto `bufs.pre_close` (or `bufs.post_close`
    /// if the evicted statement was already referenced earlier in this batch) only after `encode_value`
    /// succeeds.
    pub(crate) fn prepare_and_bind(
        &mut self,
        query: &CompiledQuery,
        force_unnamed: bool,
        bufs: &mut BatchBufs,
    ) -> Result<PreparedBind, WireError> {
        let param_oids: Vec<u32> = query.param_types.iter().map(|t| t.pg_oid()).collect();
        let cache_key = (query.shape_hash, param_oids);
        let cacheable = self.should_cache_shape(query, &cache_key, force_unnamed);
        let cached = cacheable
            .then(|| self.stmt_cache.get(&cache_key).cloned())
            .flatten();
        let in_batch = (cached.is_none() && cacheable)
            .then(|| {
                bufs.parsed
                    .iter()
                    .find(|(k, _)| k == &cache_key)
                    .map(|(_, n)| n.clone())
            })
            .flatten();
        let (stmt_name, need_parse, allocated_new, cached_columns) = if let Some(entry) = cached {
            (entry.name, false, false, Some(entry.columns))
        } else if let Some(name) = in_batch {
            (name, false, false, None)
        } else if cacheable {
            (format!("s{}", self.next_stmt_id + 1), true, true, None)
        } else {
            (String::new(), true, false, None)
        };

        let result_formats = resolve_result_formats(
            &query.result_formats,
            cached_columns.as_deref().map(Vec::as_slice),
        );
        let saved_len = bufs.stmts.len();
        let need_describe_p = !need_parse && self.pool_mode == PoolMode::Transaction;
        if let Err(err) = encode_stmt_frames(
            query,
            &stmt_name,
            &cache_key.1,
            need_parse,
            need_describe_p,
            &result_formats,
            &mut bufs.stmts,
        ) {
            bufs.stmts.truncate(saved_len);
            return Err(err);
        }
        let cached_columns =
            cached_columns.map(|cols| ensure_column_formats(cols, &result_formats));

        if allocated_new {
            self.commit_prepared_alloc(&cache_key, &stmt_name, bufs)?;
        }
        if !stmt_name.is_empty() {
            bufs.used_names.push(stmt_name.clone());
        }
        Ok(PreparedBind {
            sql: query.sql.clone(),
            op_tag: query.op_tag.clone(),
            shape_hash: query.shape_hash,
            cache_key,
            stmt_name,
            need_parse,
            cacheable,
            cached_columns,
            result_formats,
        })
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

    /// Collect and apply cache evictions after a `0A000` (stale plan) or `26000` (`DEALLOCATE ALL`)
    /// error, pinning affected shapes to unnamed `""` under `PoolMode::Transaction` so PgBouncer
    /// 1.21+ does not re-hit a stale backend `PGBOUNCER_N` plan.
    pub(crate) fn evict_stale_plan_entries<'a>(
        &mut self,
        queries: impl IntoIterator<Item = &'a CompiledQuery>,
        err: &WireError,
    ) -> (Vec<String>, bool, bool) {
        let is_deallocated_all = matches!(
            err,
            WireError::Postgres(pg) if pg.sqlstate == "26000"
        );
        let mut evicted = false;
        let mut to_close = Vec::new();
        if is_deallocated_all {
            self.pending_close_stmts.clear();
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
                        to_close.push(old.name);
                        evicted = true;
                    }
                }
            }
        }
        (to_close, evicted, is_deallocated_all)
    }

    pub(crate) fn queue_close_evicted_statements(&mut self, names: Vec<String>) {
        self.pending_close_stmts.extend(names);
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
                if evicted && self.is_idle() {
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

    pub(super) async fn read_pipeline_responses(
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
                    let rows_affected = body.tag().ok().map(parse_command_tag_rows).unwrap_or(0);
                    results.push(QueryResult {
                        columns: Arc::clone(&cur_cols),
                        rows: std::mem::take(&mut cur_rows),
                        rows_affected,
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
        self.flush_write().await?;

        let PipelineResponses {
            mut results,
            parsed_stmts,
            newly_described,
            pg_err,
        } = self.read_pipeline_responses(&pending).await?;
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
                    counters.record_flush(stmt_count, hits, stmt_count.saturating_sub(hits), false);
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

    /// Run `EXPLAIN (FORMAT JSON...)` inside a rolled-back transaction, optionally setting
    /// `SET LOCAL enable_seqscan = off` and transaction-local `search_path`, pipelined into 1 RTT.
    pub async fn explain_compiled(
        &mut self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
        search_path: Option<&str>,
    ) -> Result<String, WireError> {
        let explain_q = compile_explain_opts(query, analyze, buffers, generic_plan);
        if generic_plan {
            let mut sql = String::from("BEGIN;");
            if let Some(sp) = search_path {
                let escaped = sp.replace('\'', "''");
                sql.push_str(" SELECT set_config('search_path', '");
                sql.push_str(&escaped);
                sql.push_str("', true);");
            }
            if disable_seqscan {
                sql.push_str(" SET LOCAL enable_seqscan = off;");
            }
            sql.push(' ');
            sql.push_str(&explain_q.sql);
            if !explain_q.sql.trim_end().ends_with(';') {
                sql.push(';');
            }
            sql.push_str(" ROLLBACK;");
            let res = self.query_simple_scalar(&sql).await;
            if res.is_err() && (self.tx_status == b'E' || self.tx_status == b'T') {
                let _ = self.execute_simple("ROLLBACK;").await;
            }
            return res;
        }
        let mut batch = Vec::with_capacity(5);
        batch.push(crate::tx::control_query("BEGIN".to_string()));
        if let Some(sp) = search_path {
            batch.push(crate::conn::set_local_search_path_query(sp.to_owned()));
        }
        if disable_seqscan {
            batch.push(crate::tx::control_query(
                "SET LOCAL enable_seqscan = off".to_string(),
            ));
        }
        let explain_idx = batch.len();
        batch.push(explain_q);
        batch.push(crate::tx::control_query("ROLLBACK".to_string()));
        let results = self
            .query_pipeline_with_rollback(&batch, &FlushHooks::default(), true)
            .await?;
        extract_explain_json(&results[explain_idx])
    }

    pub(crate) async fn explain_in_tx(
        &mut self,
        preamble: &[CompiledQuery],
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
    ) -> Result<String, WireError> {
        let explain_q = compile_explain_opts(query, analyze, buffers, generic_plan);
        if generic_plan {
            if !preamble.is_empty() {
                self.query_pipeline(preamble, &FlushHooks::default())
                    .await?;
            }
            let mut sql = String::from("SAVEPOINT _pgdorm_explain;");
            if disable_seqscan {
                sql.push_str(" SET LOCAL enable_seqscan = off;");
            }
            sql.push(' ');
            sql.push_str(&explain_q.sql);
            if !explain_q.sql.trim_end().ends_with(';') {
                sql.push(';');
            }
            sql.push_str(
                " ROLLBACK TO SAVEPOINT _pgdorm_explain; RELEASE SAVEPOINT _pgdorm_explain;",
            );
            let res = self.query_simple_scalar(&sql).await;
            if res.is_err() && (self.tx_status == b'E' || self.tx_status == b'T') {
                let _ = self
                    .execute_simple(
                        "ROLLBACK TO SAVEPOINT _pgdorm_explain; RELEASE SAVEPOINT _pgdorm_explain;",
                    )
                    .await;
            }
            return res;
        }
        let mut batch = Vec::with_capacity(preamble.len() + 5);
        batch.extend(preamble.iter().cloned());
        batch.push(crate::tx::control_query(
            "SAVEPOINT _pgdorm_explain".to_string(),
        ));
        if disable_seqscan {
            batch.push(crate::tx::control_query(
                "SET LOCAL enable_seqscan = off".to_string(),
            ));
        }
        let explain_idx = batch.len();
        batch.push(explain_q);
        batch.push(crate::tx::control_query(
            "ROLLBACK TO SAVEPOINT _pgdorm_explain".to_string(),
        ));
        batch.push(crate::tx::control_query(
            "RELEASE SAVEPOINT _pgdorm_explain".to_string(),
        ));
        let res = self.query_pipeline(&batch, &FlushHooks::default()).await;
        match res {
            Ok(results) => extract_explain_json(&results[explain_idx]),
            Err(err) => {
                if self.tx_status == b'E' || self.tx_status == b'T' {
                    let _ = self
                        .execute_simple(
                            "ROLLBACK TO SAVEPOINT _pgdorm_explain; RELEASE SAVEPOINT _pgdorm_explain;",
                        )
                        .await;
                }
                Err(err)
            }
        }
    }
}

fn extract_explain_json(qr: &QueryResult) -> Result<String, WireError> {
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

#[cfg(test)]
mod unit_tests {
    use super::is_drop_table_sql;

    #[test]
    fn identifies_drop_table_with_comments_whitespace_and_word_boundaries() {
        for sql in [
            "DROP TABLE t",
            "drop table if exists dorm.room",
            "DROP\tTABLE\ndorm.room",
            "DROP TABLE;",
            "-- note\nDROP TABLE t",
            "/* outer /* inner */ */ DROP /* mid */ TABLE t",
        ] {
            assert!(is_drop_table_sql(sql), "{sql:?}");
        }
        for sql in [
            "DROP TABLE_audit",
            "DROP TABLESPACE ts",
            "DROP_TABLE t",
            "CREATE TABLE drop_table_audit (id int)",
            r#"CREATE TABLE "DROP TABLE" (id int)"#,
            r#""DROP TABLE""#,
            r#""DROP" TABLE t"#,
            r#"DROP "TABLE" t"#,
            "SELECT 'DROP TABLE t'",
            "/* DROP TABLE t */ SELECT 1",
            "-- DROP TABLE t",
            "DROP",
            "",
        ] {
            assert!(!is_drop_table_sql(sql), "{sql:?}");
        }
    }
}
