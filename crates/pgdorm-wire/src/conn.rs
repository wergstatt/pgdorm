//! Single PostgreSQL v3 binary connection with SCRAM-SHA-256, LRU cache, pipelining, and WireObserver.

use std::collections::HashSet;
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::Instant;

use bytes::BytesMut;
use fallible_iterator::FallibleIterator;
use lru::LruCache;
use pgdorm_compiler::{compile_explain, CompiledQuery};
use pgdorm_ir::{PgCapabilities, Value};
use postgres_protocol::authentication::md5_hash;
use postgres_protocol::authentication::sasl::{ChannelBinding, ScramSha256, SCRAM_SHA_256};
use postgres_protocol::message::backend::{ErrorResponseBody, Message, RowDescriptionBody};
use postgres_protocol::message::frontend;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use crate::codec::encode_value;
use crate::config::{PgConfig, PgHost, PoolMode, SslMode, TargetSessionAttrs};
use crate::error::{PgError, WireError};
use crate::observer::{ExecutedStmt, FlushHooks, WireFlushEvent};
use crate::row::{ColumnMeta, PgRow, QueryResult};
use crate::transport::{connect_stream, send_cancel_request_to_host, PgStream};

const STMT_CACHE_CAPACITY: usize = 256;

#[derive(Clone)]
pub(crate) struct PreparedEntry {
    pub(crate) name: String,
    pub(crate) columns: Arc<Vec<ColumnMeta>>,
}

pub struct PgConn {
    stream: PgStream,
    read_buf: BytesMut,
    pub(crate) write_buf: BytesMut,
    capabilities: PgCapabilities,
    pub(crate) stmt_cache: LruCache<(u64, Vec<u32>), PreparedEntry>,
    /// Shapes pinned to unnamed `""` after `0A000` under transaction pooling (PgBouncer keeps stale `PGBOUNCER_N`).
    pub(crate) unnamed_pinned: HashSet<(u64, Vec<u32>)>,
    pub(crate) next_stmt_id: u64,
    pub(crate) bytes_read_counter: usize,
    initialized_temp_tables: HashSet<String>,
    /// Last PostgreSQL `ReadyForQuery` transaction status byte: `b'I'` idle, `b'T'` in tx, `b'E'` failed tx.
    pub(crate) tx_status: u8,
    /// True from the moment bytes are flushed to PostgreSQL until the terminal `ReadyForQuery` arrives.
    /// Guards against returning a desynchronized socket to the pool when an async task is cancelled.
    pub(crate) in_flight: bool,
    /// `(process_id, secret_key)` from `BackendKeyData` for out-of-band `CancelRequest`.
    backend_key: Option<(i32, i32)>,
    cancel_host: PgHost,
    pool_mode: PoolMode,
    prepared_statements: bool,
    created_at: Instant,
    last_used_at: Instant,
}

impl PgConn {
    async fn connect_single_host(
        host: &PgHost,
        config: &PgConfig,
        force_tls: bool,
    ) -> Result<Self, WireError> {
        let stream = connect_stream(host, config, force_tls).await?;
        let now = Instant::now();
        let mut conn = Self {
            stream,
            read_buf: BytesMut::with_capacity(8192),
            write_buf: BytesMut::with_capacity(4096),
            capabilities: PgCapabilities::from_version_num(pgdorm_ir::MIN_POSTGRES_VERSION)?,
            stmt_cache: LruCache::new(NonZeroUsize::new(STMT_CACHE_CAPACITY).unwrap()),
            unnamed_pinned: HashSet::new(),
            next_stmt_id: 0,
            bytes_read_counter: 0,
            initialized_temp_tables: HashSet::new(),
            tx_status: b'I',
            in_flight: false,
            backend_key: None,
            cancel_host: host.clone(),
            pool_mode: config.pool_mode,
            prepared_statements: config.prepared_statements,
            created_at: now,
            last_used_at: now,
        };
        conn.startup(config).await?;
        Ok(conn)
    }

    async fn check_is_read_only(&mut self) -> Result<bool, WireError> {
        self.write_buf.clear();
        frontend::query("SHOW transaction_read_only", &mut self.write_buf)?;
        self.flush_write().await?;
        let mut is_ro = false;
        let mut pg_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::DataRow(body) => {
                    let mut ranges = body.ranges();
                    if let Some(Some(range)) = ranges
                        .next()
                        .map_err(|e| WireError::Protocol(format!("invalid DataRow: {e}")))?
                    {
                        let slice = &body.buffer()[range];
                        if slice.eq_ignore_ascii_case(b"on") {
                            is_ro = true;
                        }
                    }
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(is_ro)
    }

    pub async fn connect(config: &PgConfig) -> Result<Self, WireError> {
        let mut last_err: Option<WireError> = None;
        let mut standby_fallback: Option<Self> = None;

        for host in &config.hosts {
            let conn_res = match Self::connect_single_host(host, config, false).await {
                Ok(c) => Ok(c),
                Err(WireError::Postgres(_)) if config.sslmode == SslMode::Allow => {
                    Self::connect_single_host(host, config, true).await
                }
                Err(e) => Err(e),
            };
            let mut conn = match conn_res {
                Ok(c) => c,
                Err(e) => {
                    last_err = Some(e);
                    continue;
                }
            };

            match config.target_session_attrs {
                TargetSessionAttrs::Any => return Ok(conn),
                TargetSessionAttrs::ReadWrite => {
                    if !conn.check_is_read_only().await? {
                        return Ok(conn);
                    }
                    last_err = Some(WireError::Protocol(
                        "host is read-only; target_session_attrs=read-write".into(),
                    ));
                }
                TargetSessionAttrs::ReadOnly => {
                    if conn.check_is_read_only().await? {
                        return Ok(conn);
                    }
                    last_err = Some(WireError::Protocol(
                        "host is read-write; target_session_attrs=read-only".into(),
                    ));
                }
                TargetSessionAttrs::PreferStandby => {
                    if conn.check_is_read_only().await? {
                        return Ok(conn);
                    }
                    if standby_fallback.is_none() {
                        standby_fallback = Some(conn);
                    }
                }
            }
        }

        if let Some(fallback) = standby_fallback {
            return Ok(fallback);
        }
        Err(last_err
            .unwrap_or_else(|| WireError::Protocol("no PostgreSQL hosts configured".into())))
    }

    pub const fn created_at(&self) -> Instant {
        self.created_at
    }

    pub const fn last_used_at(&self) -> Instant {
        self.last_used_at
    }

    pub fn touch_used(&mut self) {
        self.last_used_at = Instant::now();
    }

    /// Minimal health-check ping (`""` empty query -> `EmptyQueryResponse` + `ReadyForQuery`).
    pub async fn ping(&mut self) -> Result<(), WireError> {
        self.execute_simple("").await
    }

    pub const fn capabilities(&self) -> PgCapabilities {
        self.capabilities
    }

    pub const fn pool_mode(&self) -> PoolMode {
        self.pool_mode
    }

    pub const fn prepared_statements(&self) -> bool {
        self.prepared_statements
    }

    pub const fn tx_status(&self) -> u8 {
        self.tx_status
    }

    pub const fn is_in_flight(&self) -> bool {
        self.in_flight
    }

    pub fn is_idle(&self) -> bool {
        self.tx_status == b'I' && !self.in_flight && self.read_buf.is_empty()
    }

    pub(crate) fn mark_ready(&mut self, status: u8) {
        self.tx_status = status;
        self.in_flight = false;
    }

    pub(crate) fn cancel_info(&self) -> Option<(PgHost, i32, i32)> {
        self.backend_key
            .map(|(pid, key)| (self.cancel_host.clone(), pid, key))
    }

    pub fn is_temp_initialized(&self, key: &str) -> bool {
        self.initialized_temp_tables.contains(key)
    }

    pub fn mark_temp_initialized(&mut self, key: String) {
        self.initialized_temp_tables.insert(key);
    }

    async fn startup(&mut self, config: &PgConfig) -> Result<(), WireError> {
        let mut params: Vec<(&str, String)> = vec![
            ("user", config.user.clone()),
            ("database", config.database.clone()),
            ("client_encoding", "UTF8".to_string()),
            ("TimeZone", "UTC".to_string()),
        ];
        if let Some(app_name) = &config.application_name {
            params.push(("application_name", app_name.clone()));
        }
        // PgBouncer rejects startup `options` by default (08P01); in transaction-pooling mode,
        // pgdorm relies on explicit schema qualification in compiled SQL instead.
        if self.pool_mode == PoolMode::Direct {
            if let Some(sp) = &config.search_path {
                params.push(("options", format_search_path_option(sp)));
            }
        }

        self.write_buf.clear();
        frontend::startup_message(
            params.iter().map(|(k, v)| (*k, v.as_str())),
            &mut self.write_buf,
        )?;
        self.flush_write().await?;

        let mut scram: Option<ScramSha256> = None;
        let mut server_version_num: Option<u32> = None;

        loop {
            match self.read_message().await? {
                Message::AuthenticationOk => {}
                Message::AuthenticationCleartextPassword => {
                    self.write_buf.clear();
                    frontend::password_message(config.password.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationMd5Password(body) => {
                    let hash = md5_hash(
                        config.user.as_bytes(),
                        config.password.as_bytes(),
                        body.salt(),
                    );
                    self.write_buf.clear();
                    frontend::password_message(hash.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSasl(body) => {
                    let mut mechs = body.mechanisms();
                    let mut supports_scram = false;
                    while let Some(m) = mechs
                        .next()
                        .map_err(|e| WireError::Protocol(format!("SASL mech error: {e}")))?
                    {
                        if m == SCRAM_SHA_256 {
                            supports_scram = true;
                            break;
                        }
                    }
                    if !supports_scram {
                        return Err(WireError::Protocol(
                            "server does not offer SCRAM-SHA-256".into(),
                        ));
                    }
                    let state =
                        ScramSha256::new(config.password.as_bytes(), ChannelBinding::unrequested());
                    self.write_buf.clear();
                    frontend::sasl_initial_response(
                        SCRAM_SHA_256,
                        state.message(),
                        &mut self.write_buf,
                    )?;
                    self.flush_write().await?;
                    scram = Some(state);
                }
                Message::AuthenticationSaslContinue(body) => {
                    let state = scram
                        .as_mut()
                        .ok_or_else(|| WireError::Protocol("unexpected SASL continue".into()))?;
                    state.update(body.data())?;
                    self.write_buf.clear();
                    frontend::sasl_response(state.message(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSaslFinal(body) => {
                    let state = scram
                        .as_mut()
                        .ok_or_else(|| WireError::Protocol("unexpected SASL final".into()))?;
                    state.finish(body.data())?;
                }
                Message::ParameterStatus(body) => {
                    if matches!(body.name(), Ok("server_version")) {
                        if let Ok(val) = body.value() {
                            server_version_num = parse_server_version_num(val);
                        }
                    }
                }
                Message::BackendKeyData(body) => {
                    self.backend_key = Some((body.process_id(), body.secret_key()));
                }
                Message::NoticeResponse(_) => {}
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) => return Err(parse_pg_error(&err)),
                _ => {}
            }
        }

        let version = server_version_num
            .ok_or_else(|| WireError::Protocol("server did not report server_version".into()))?;
        self.capabilities = PgCapabilities::from_version_num(version)?;
        Ok(())
    }

    /// Execute a simple DDL or utility SQL statement (no bind parameters).
    pub async fn execute_simple(&mut self, sql: &str) -> Result<(), WireError> {
        self.write_buf.clear();
        frontend::query(sql, &mut self.write_buf)?;
        self.flush_write().await?;

        let mut pg_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(())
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

            let cacheable = !force_unnamed
                && self.prepared_statements
                && query.is_safe_to_cache_prepared
                && !self.unnamed_pinned.contains(&cache_key);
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
                    pg_err = Some(parse_pg_error(&err));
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

    async fn close_statement(&mut self, name: &str) -> Result<(), WireError> {
        self.write_buf.clear();
        frontend::close(b'S', name, &mut self.write_buf)?;
        frontend::sync(&mut self.write_buf);
        self.flush_write().await?;
        loop {
            if let Message::ReadyForQuery(rfq) = self.read_message().await? {
                self.mark_ready(rfq.status());
                break;
            }
        }
        Ok(())
    }

    pub(crate) async fn flush_write(&mut self) -> Result<(), WireError> {
        self.in_flight = true;
        self.stream.write_all(&self.write_buf).await?;
        Ok(())
    }

    pub(crate) async fn read_message(&mut self) -> Result<Message, WireError> {
        loop {
            if let Some(msg) = Message::parse(&mut self.read_buf)? {
                return Ok(msg);
            }
            let n = self.stream.read_buf(&mut self.read_buf).await?;
            if n == 0 {
                return Err(WireError::Protocol(
                    "PostgreSQL connection closed unexpectedly".into(),
                ));
            }
            self.bytes_read_counter += n;
        }
    }
}

pub(crate) fn parse_row_description(
    desc: &RowDescriptionBody,
) -> Result<Vec<ColumnMeta>, WireError> {
    let mut cols = Vec::new();
    let mut fields = desc.fields();
    while let Some(field) = fields
        .next()
        .map_err(|e| WireError::Protocol(format!("RowDescription error: {e}")))?
    {
        cols.push(ColumnMeta {
            name: field.name().to_owned(),
            pg_oid: field.type_oid(),
            format: field.format(),
        });
    }
    Ok(cols)
}

pub(crate) fn parse_pg_error(err: &ErrorResponseBody) -> WireError {
    let mut sqlstate = String::from("XX000");
    let mut message = String::from("unknown PostgreSQL error");
    let mut detail = None;
    let mut hint = None;
    let mut table = None;
    let mut column = None;
    let mut constraint = None;
    let mut fields = err.fields();
    while let Ok(Some(field)) = fields.next() {
        let val = || String::from_utf8_lossy(field.value_bytes()).into_owned();
        match field.type_() {
            b'C' => sqlstate = val(),
            b'M' => message = val(),
            b'D' => detail = Some(val()),
            b'H' => hint = Some(val()),
            b't' => table = Some(val()),
            b'c' => column = Some(val()),
            b'n' => constraint = Some(val()),
            _ => {}
        }
    }
    WireError::Postgres(Box::new(PgError {
        sqlstate,
        message,
        detail,
        hint,
        table,
        column,
        constraint,
    }))
}

pub(crate) fn parse_command_tag_rows(tag: &str) -> u64 {
    tag.rsplit(' ')
        .next()
        .and_then(|n| n.parse::<u64>().ok())
        .unwrap_or(0)
}

/// Fire a best-effort out-of-band PostgreSQL `CancelRequest` on a short-lived socket so a
/// cancelled query does not keep consuming server resources after the client drops its future.
pub(crate) fn spawn_cancel_request(host: PgHost, process_id: i32, secret_key: i32) {
    if let Ok(handle) = tokio::runtime::Handle::try_current() {
        handle.spawn(async move {
            let _ = tokio::time::timeout(
                std::time::Duration::from_secs(2),
                send_cancel_request_to_host(&host, process_id, secret_key),
            )
            .await;
        });
    }
}

fn format_search_path_option(search_path: &str) -> String {
    let escaped = search_path.replace('\\', "\\\\").replace('"', "\"\"");
    format!("-c search_path=\"{escaped}\",public")
}

/// Parse PostgreSQL `ParameterStatus("server_version")` (e.g. `"18.3"`, `"19.0 (Alpine)"`,
/// `"19devel"`, `"19beta1"`, `"18rc1"`) into PostgreSQL's `server_version_num` integer.
fn parse_server_version_num(raw: &str) -> Option<u32> {
    let token = raw.split_whitespace().next()?;
    let mut parts = token.split('.');
    let major_digits: String = parts
        .next()?
        .chars()
        .take_while(|c| c.is_ascii_digit())
        .collect();
    if major_digits.is_empty() {
        return None;
    }
    let major: u32 = major_digits.parse().ok()?;
    let minor: u32 = parts
        .next()
        .and_then(|p| {
            let digits: String = p.chars().take_while(|c| c.is_ascii_digit()).collect();
            digits.parse().ok()
        })
        .unwrap_or(0);
    Some(major * 10_000 + minor)
}

#[cfg(test)]
mod tests {
    use super::{format_search_path_option, parse_server_version_num};

    #[test]
    fn parses_release_versions() {
        assert_eq!(parse_server_version_num("18.3"), Some(180_003));
        assert_eq!(parse_server_version_num("19.0 (Alpine)"), Some(190_000));
    }

    #[test]
    fn parses_pre_release_versions() {
        assert_eq!(parse_server_version_num("19devel"), Some(190_000));
        assert_eq!(parse_server_version_num("19beta1"), Some(190_000));
        assert_eq!(parse_server_version_num("18rc1"), Some(180_000));
    }

    #[test]
    fn escapes_search_path_quotes_and_backslashes() {
        assert_eq!(
            format_search_path_option(r#"my "weird"\schema"#),
            r#"-c search_path="my ""weird""\\schema",public"#
        );
    }
}
