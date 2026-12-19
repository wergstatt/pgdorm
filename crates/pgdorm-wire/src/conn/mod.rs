//! Single PostgreSQL v3 binary connection with SCRAM-SHA-256, LRU cache, pipelining, and WireObserver.

pub(crate) mod pipeline;
pub mod probe;
pub(crate) mod sql_lex;
mod startup;

use std::collections::{HashMap, HashSet};
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::{Duration, Instant};

use bytes::BytesMut;
use fallible_iterator::FallibleIterator;
use lru::LruCache;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::PgCapabilities;
use postgres_protocol::message::backend::{ErrorResponseBody, Message, RowDescriptionBody};
use postgres_protocol::message::frontend;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use crate::config::{LoadBalanceHosts, PgConfig, PgHost, PoolMode, SslMode, TargetSessionAttrs};
use crate::error::{PgError, WireError};
use crate::row::ColumnMeta;
use crate::transport::{connect_stream, send_cancel_request_to_host, PgStream};
use crate::tx::TxOptions;

const STMT_CACHE_CAPACITY: usize = 256;
const DEFAULT_READ_BUF_CAP: usize = 65_536;
const DEFAULT_WRITE_BUF_CAP: usize = 4096;
const MAX_RETAINED_BUF_CAP: usize = 256 * 1024;
const STARTUP_57P03_BACKOFF_MS: [u64; 4] = [25, 50, 100, 200];

#[derive(Clone)]
pub(crate) struct PreparedEntry {
    pub(crate) name: String,
    pub(crate) columns: Arc<Vec<ColumnMeta>>,
}

pub struct PgConn {
    pub(super) stream: PgStream,
    read_buf: BytesMut,
    pub(crate) write_buf: BytesMut,
    pub(super) capabilities: PgCapabilities,
    pub(super) server_version_str: String,
    pub(super) tls_active: bool,
    pub(super) channel_binding_used: bool,
    pub(crate) stmt_cache: LruCache<(u64, Vec<u32>), PreparedEntry>,
    /// Shapes pinned to unnamed `""` after `0A000` under transaction pooling (PgBouncer keeps stale `PGBOUNCER_N`).
    pub(crate) unnamed_pinned: HashSet<(u64, Vec<u32>)>,
    /// Server-allocated prepared statement names that received `ParseComplete` without
    /// `RowDescription`/`NoData` and must be closed on the next flush.
    pub(crate) pending_close_stmts: Vec<String>,
    pub(crate) next_stmt_id: u64,
    pub(crate) bytes_read_counter: usize,
    initialized_temp_tables: HashSet<String>,
    /// Last PostgreSQL `ReadyForQuery` transaction status byte: `b'I'` idle, `b'T'` in tx, `b'E'` failed tx.
    pub(crate) tx_status: u8,
    /// True from the moment bytes are flushed to PostgreSQL until the terminal `ReadyForQuery` arrives.
    /// Guards against returning a desynchronized socket to the pool when an async task is cancelled.
    pub(crate) in_flight: bool,
    /// True while `write_all` is mid-flight; if cancelled before completion, framing cannot be drained.
    pub(crate) write_dirty: bool,
    /// `(process_id, secret_key)` from `BackendKeyData` for out-of-band `CancelRequest`.
    pub(super) backend_key: Option<(i32, i32)>,
    cancel_host: PgHost,
    pub(super) pool_mode: PoolMode,
    prepared_statements: bool,
    pub(crate) prepare_threshold: u32,
    pub(crate) shape_counts: HashMap<(u64, Vec<u32>), u32>,
    pub(crate) queries_executed: u64,
    generation: u64,
    pool_id: usize,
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
        let tls_active = stream.is_tls();
        let now = Instant::now();
        let mut conn = Self {
            stream,
            read_buf: BytesMut::with_capacity(DEFAULT_READ_BUF_CAP),
            write_buf: BytesMut::with_capacity(DEFAULT_WRITE_BUF_CAP),
            capabilities: PgCapabilities::from_version_num(pgdorm_ir::MIN_POSTGRES_VERSION)?,
            server_version_str: String::new(),
            tls_active,
            channel_binding_used: false,
            stmt_cache: LruCache::new(NonZeroUsize::MIN.saturating_add(STMT_CACHE_CAPACITY - 1)),
            unnamed_pinned: HashSet::new(),
            pending_close_stmts: Vec::new(),
            next_stmt_id: 0,
            bytes_read_counter: 0,
            initialized_temp_tables: HashSet::new(),
            tx_status: b'I',
            in_flight: false,
            write_dirty: false,
            backend_key: None,
            cancel_host: host.clone(),
            pool_mode: config.pool_mode,
            prepared_statements: config.prepared_statements,
            prepare_threshold: config.prepare_threshold,
            shape_counts: HashMap::new(),
            queries_executed: 0,
            generation: 0,
            pool_id: 0,
            created_at: now,
            last_used_at: now,
        };
        conn.startup(config).await?;
        Ok(conn)
    }

    async fn check_is_read_only(&mut self) -> Result<bool, WireError> {
        let mut is_ro = false;
        self.run_simple_query("SHOW transaction_read_only", |msg| {
            if let Message::DataRow(body) = msg {
                let mut ranges = body.ranges();
                if let Some(Some(range)) = ranges
                    .next()
                    .map_err(|e| WireError::Protocol(format!("invalid DataRow: {e}")))?
                {
                    if body.buffer()[range].eq_ignore_ascii_case(b"on") {
                        is_ro = true;
                    }
                }
            }
            Ok(())
        })
        .await?;
        Ok(is_ro)
    }

    async fn try_connect_round(
        config: &PgConfig,
        order: &[usize],
    ) -> Result<Self, (Option<WireError>, bool)> {
        let mut last_err: Option<WireError> = None;
        let mut saw_57p03 = false;
        let mut standby_fallback: Option<Self> = None;

        for &idx in order {
            let host = &config.hosts[idx];
            let conn_res = match Self::connect_single_host(host, config, false).await {
                Ok(c) => Ok(c),
                Err(e)
                    if config.sslmode == SslMode::Allow
                        && matches!(e, WireError::Postgres(_))
                        && !e.is_cannot_connect_now() =>
                {
                    Self::connect_single_host(host, config, true).await
                }
                Err(e) => Err(e),
            };
            let conn = match conn_res {
                Ok(c) => c,
                Err(e) => {
                    saw_57p03 |= e.is_cannot_connect_now();
                    last_err = Some(e);
                    continue;
                }
            };

            match Self::check_session_attrs(conn, config, &mut standby_fallback).await {
                Ok(Some(accepted)) => {
                    if let Some(mut fb) = standby_fallback {
                        fb.send_terminate().await;
                    }
                    return Ok(accepted);
                }
                Ok(None) => {}
                Err(err) => {
                    last_err = Some(err);
                }
            }
        }

        if let Some(fallback) = standby_fallback {
            return Ok(fallback);
        }
        Err((last_err, saw_57p03))
    }

    async fn check_session_attrs(
        mut conn: Self,
        config: &PgConfig,
        standby_fallback: &mut Option<Self>,
    ) -> Result<Option<Self>, WireError> {
        let reject = match config.target_session_attrs {
            TargetSessionAttrs::Any => return Ok(Some(conn)),
            TargetSessionAttrs::ReadWrite => match conn.check_is_read_only().await {
                Ok(false) => return Ok(Some(conn)),
                Ok(true) => {
                    WireError::Protocol("host is read-only; target_session_attrs=read-write".into())
                }
                Err(e) => e,
            },
            TargetSessionAttrs::ReadOnly => match conn.check_is_read_only().await {
                Ok(true) => return Ok(Some(conn)),
                Ok(false) => {
                    WireError::Protocol("host is read-write; target_session_attrs=read-only".into())
                }
                Err(e) => e,
            },
            TargetSessionAttrs::PreferStandby => match conn.check_is_read_only().await {
                Ok(true) => return Ok(Some(conn)),
                Ok(false) => {
                    if standby_fallback.is_none() {
                        *standby_fallback = Some(conn);
                    } else {
                        conn.send_terminate().await;
                    }
                    return Ok(None);
                }
                Err(e) => e,
            },
        };
        conn.send_terminate().await;
        Err(reject)
    }

    pub async fn connect(config: &PgConfig) -> Result<Self, WireError> {
        let order = host_connect_order(config.hosts.len(), config.load_balance_hosts);
        let deadline = config.connect_timeout.map(|d| Instant::now() + d);
        let mut last_err: Option<WireError> = None;

        for attempt in 0..=STARTUP_57P03_BACKOFF_MS.len() {
            match Self::try_connect_round(config, &order).await {
                Ok(conn) => return Ok(conn),
                Err((err, saw_57p03)) => {
                    last_err = err;
                    let Some(&delay_ms) = saw_57p03
                        .then(|| STARTUP_57P03_BACKOFF_MS.get(attempt))
                        .flatten()
                    else {
                        break;
                    };
                    let mut delay = Duration::from_millis(delay_ms);
                    if let Some(dl) = deadline {
                        let Some(rem) = dl.checked_duration_since(Instant::now()) else {
                            break;
                        };
                        if rem.is_zero() {
                            break;
                        }
                        delay = delay.min(rem);
                    }
                    tokio::time::sleep(delay).await;
                }
            }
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

    pub fn server_version(&self) -> &str {
        &self.server_version_str
    }

    pub const fn tls_active(&self) -> bool {
        self.tls_active
    }

    pub const fn channel_binding_used(&self) -> bool {
        self.channel_binding_used
    }

    pub const fn pool_mode(&self) -> PoolMode {
        self.pool_mode
    }

    pub const fn prepared_statements(&self) -> bool {
        self.prepared_statements
    }

    pub const fn queries_executed(&self) -> u64 {
        self.queries_executed
    }

    pub const fn generation(&self) -> u64 {
        self.generation
    }

    pub(crate) fn set_generation(&mut self, generation: u64) {
        self.generation = generation;
    }

    pub fn pool_id(&self) -> usize {
        self.pool_id
    }

    pub(crate) fn set_pool_id(&mut self, pool_id: usize) {
        self.pool_id = pool_id;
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

    pub fn clear_temp_initialized(&mut self) {
        self.initialized_temp_tables.clear();
    }

    /// Reclaim oversized read/write wire buffers after large queries or bulk batches.
    pub(crate) fn shrink_buffers_if_large(&mut self) {
        if self.read_buf.is_empty() && self.read_buf.capacity() > MAX_RETAINED_BUF_CAP {
            self.read_buf = BytesMut::with_capacity(DEFAULT_READ_BUF_CAP);
        }
        if self.write_buf.capacity() > MAX_RETAINED_BUF_CAP {
            self.write_buf = BytesMut::with_capacity(DEFAULT_WRITE_BUF_CAP);
        }
    }

    /// Best-effort graceful PostgreSQL `Terminate ('X')` message + socket shutdown.
    pub(crate) async fn send_terminate(&mut self) {
        if self.in_flight || self.write_dirty {
            return;
        }
        self.write_buf.clear();
        frontend::terminate(&mut self.write_buf);
        let _ = self.stream.write_all(&self.write_buf).await;
        let _ = self.stream.shutdown().await;
    }

    /// If a previous command on this connection was cancelled after flushing to PostgreSQL,
    /// drain its remaining backend messages up to `ReadyForQuery` so the wire stays synchronized.
    pub(crate) async fn drain_pending_reply(&mut self) -> Result<(), WireError> {
        if !self.in_flight {
            return Ok(());
        }
        if self.write_dirty {
            return Err(WireError::Protocol(
                "connection desynchronized during cancelled write".into(),
            ));
        }
        loop {
            if let Message::ReadyForQuery(rfq) = self.read_message().await? {
                self.mark_ready(rfq.status());
                return Ok(());
            }
        }
    }

    /// Execute a simple-protocol `'Q'` query, draining until `ReadyForQuery` while invoking
    /// `on_msg` for non-error, non-RFQ backend messages and surfacing the first `ErrorResponse`.
    pub(crate) async fn run_simple_query(
        &mut self,
        sql: &str,
        mut on_msg: impl FnMut(Message) -> Result<(), WireError>,
    ) -> Result<(), WireError> {
        self.drain_pending_reply().await?;
        self.write_buf.clear();
        frontend::query(sql, &mut self.write_buf)?;
        self.flush_write().await?;

        let mut pg_err: Option<WireError> = None;
        let mut handler_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                other if handler_err.is_none() => {
                    if let Err(err) = on_msg(other) {
                        handler_err = Some(err);
                    }
                }
                _ => {}
            }
        }
        if let Some(err) = handler_err {
            return Err(err);
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(())
    }

    /// Execute a simple SQL query with no bind parameters and return column 0 of the last row.
    pub(crate) async fn query_simple_scalar(&mut self, sql: &str) -> Result<String, WireError> {
        let mut out: Option<String> = None;
        self.run_simple_query(sql, |msg| {
            if let Message::DataRow(dr) = msg {
                if let Ok(Some(Some(range))) = dr.ranges().next() {
                    out = Some(String::from_utf8_lossy(&dr.buffer()[range]).into_owned());
                }
            }
            Ok(())
        })
        .await?;
        out.ok_or_else(|| WireError::Protocol("EXPLAIN returned no rows".into()))
    }

    /// Execute a simple DDL or utility SQL statement (no bind parameters).
    pub async fn execute_simple(&mut self, sql: &str) -> Result<(), WireError> {
        if requires_pg19_simple_sql(sql) && !self.capabilities.is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 DDL feature (REPACK)",
                required_major: 19,
                actual: self.capabilities.server_version_num(),
            });
        }
        self.run_simple_query(sql, |_| Ok(())).await
    }

    pub(crate) async fn flush_write(&mut self) -> Result<(), WireError> {
        self.in_flight = true;
        self.write_dirty = true;
        self.stream.write_all(&self.write_buf).await?;
        self.write_dirty = false;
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
    let mut pg = PgError {
        sqlstate: String::from("XX000"),
        message: String::from("unknown PostgreSQL error"),
        detail: None,
        hint: None,
        schema: None,
        table: None,
        column: None,
        constraint: None,
        position: None,
        context: None,
        routine: None,
        stmt_index: None,
        op_tag: None,
        sql: None,
    };
    let mut fields = err.fields();
    while let Ok(Some(field)) = fields.next() {
        let val = || String::from_utf8_lossy(field.value_bytes()).into_owned();
        match field.type_() {
            b'C' => pg.sqlstate = val(),
            b'M' => pg.message = val(),
            b'D' => pg.detail = Some(val()),
            b'H' => pg.hint = Some(val()),
            b's' => pg.schema = Some(val()),
            b't' => pg.table = Some(val()),
            b'c' => pg.column = Some(val()),
            b'n' => pg.constraint = Some(val()),
            b'P' => pg.position = val().parse::<u32>().ok(),
            b'W' => pg.context = Some(val()),
            b'R' => pg.routine = Some(val()),
            _ => {}
        }
    }
    WireError::Postgres(Box::new(pg))
}

pub fn parse_command_tag_rows(tag: &str) -> u64 {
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
                Duration::from_secs(2),
                send_cancel_request_to_host(&host, process_id, secret_key),
            )
            .await;
        });
    }
}

/// Send a best-effort PostgreSQL `Terminate ('X')` frame when an idle connection is closed or evicted.
pub(crate) fn spawn_terminate(mut conn: PgConn) {
    if conn.is_in_flight() || conn.write_dirty {
        return;
    }
    if let Ok(handle) = tokio::runtime::Handle::try_current() {
        handle.spawn(async move {
            let _ = tokio::time::timeout(Duration::from_millis(500), conn.send_terminate()).await;
        });
    }
}

fn host_connect_order(len: usize, policy: LoadBalanceHosts) -> Vec<usize> {
    use std::collections::hash_map::RandomState;
    use std::hash::BuildHasher;

    let mut order: Vec<usize> = (0..len).collect();
    if policy == LoadBalanceHosts::Random && len > 1 {
        let hasher = RandomState::new();
        for i in (1..len).rev() {
            let r = hasher.hash_one(i as u64);
            let j = (r as usize) % (i + 1);
            order.swap(i, j);
        }
    }
    order
}

pub(crate) fn format_config_search_path_option(config: &PgConfig) -> Option<String> {
    if !config.search_path_schemas.is_empty() {
        let joined = config
            .search_path_schemas
            .iter()
            .map(|s| pgdorm_ir::quote_ident(s))
            .collect::<Vec<_>>()
            .join(", ");
        let escaped = joined.replace('\\', "\\\\").replace(' ', "\\ ");
        return Some(format!("-c search_path={escaped}"));
    }
    config.search_path.as_deref().map(format_search_path_option)
}

pub(crate) fn format_search_path_option(search_path: &str) -> String {
    let escaped = search_path
        .replace('\\', "\\\\")
        .replace('"', "\"\"")
        .replace(' ', "\\ ");
    format!("-c search_path=\"{escaped}\",public")
}

pub(crate) fn pooler_search_path_guc(config: &PgConfig) -> Option<String> {
    if config.pool_mode != PoolMode::Transaction {
        return None;
    }
    if !config.search_path_schemas.is_empty() {
        Some(
            config
                .search_path_schemas
                .iter()
                .map(|s| pgdorm_ir::quote_ident(s))
                .collect::<Vec<_>>()
                .join(", "),
        )
    } else {
        config.search_path.as_deref().map(pgdorm_ir::quote_ident)
    }
}

pub(crate) fn set_local_search_path_query(guc: String) -> CompiledQuery {
    crate::tx::set_local_setting_query("search_path".to_owned(), guc)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SimpleExecMode {
    Normal,
    Bare,
}

pub(crate) fn requires_pg19_simple_sql(sql: &str) -> bool {
    sql_lex::matches_leading_keywords(sql, &["REPACK"])
}

fn is_bare_leading_stmt(sql: &str) -> bool {
    let mut scanner = sql_lex::SqlScanner::new(sql);
    let Some(first) = scanner.next_token() else {
        return true;
    };
    let sql_lex::SqlToken::Word(word) = first else {
        return false;
    };
    if ["BEGIN", "COMMIT", "ROLLBACK", "REPACK"]
        .iter()
        .any(|kw| word.eq_ignore_ascii_case(kw))
    {
        return true;
    }
    (word.eq_ignore_ascii_case("CREATE") || word.eq_ignore_ascii_case("DROP"))
        && matches!(
            scanner.next_token(),
            Some(sql_lex::SqlToken::Word(second)) if second.eq_ignore_ascii_case("DATABASE")
        )
}

pub(crate) fn classify_simple_exec(sql: &str) -> SimpleExecMode {
    if is_bare_leading_stmt(sql) || sql_lex::contains_any_keyword(sql, &["VACUUM", "CONCURRENTLY"])
    {
        return SimpleExecMode::Bare;
    }
    SimpleExecMode::Normal
}

pub(crate) fn apply_pooler_search_path(config: &PgConfig, options: &mut TxOptions) {
    if options
        .local_settings
        .iter()
        .any(|(k, _)| k == "search_path")
    {
        return;
    }
    if let Some(val) = pooler_search_path_guc(config) {
        options
            .local_settings
            .insert(0, ("search_path".to_owned(), val));
    }
}

#[cfg(test)]
mod unit_tests {
    use super::{
        classify_simple_exec, host_connect_order, requires_pg19_simple_sql, SimpleExecMode,
    };
    use crate::config::LoadBalanceHosts;

    #[test]
    fn classifies_concurrently_and_repack_bare_and_gates_repack_pg19() {
        assert_eq!(
            classify_simple_exec("CREATE INDEX CONCURRENTLY ix ON dorm.room (code)"),
            SimpleExecMode::Bare
        );
        assert_eq!(
            classify_simple_exec("REPACK (CONCURRENTLY) dorm.room"),
            SimpleExecMode::Bare
        );
        assert_eq!(
            classify_simple_exec("REPACK dorm.room"),
            SimpleExecMode::Bare
        );
        assert_eq!(
            classify_simple_exec(r#"REPACK "s"."t""#),
            SimpleExecMode::Bare
        );
        assert_eq!(
            classify_simple_exec(r#"REPACK (CONCURRENTLY) "s"."t""#),
            SimpleExecMode::Bare
        );
        assert_eq!(
            classify_simple_exec(r#"REPACK (CONCURRENTLY, ANALYZE) "s"."t" USING INDEX "ix""#),
            SimpleExecMode::Bare
        );
        assert_eq!(
            classify_simple_exec("CREATE TABLE dorm.t (id int)"),
            SimpleExecMode::Normal
        );
        assert!(requires_pg19_simple_sql("REPACK (CONCURRENTLY) dorm.room"));
        assert!(requires_pg19_simple_sql(r#"REPACK "s"."t""#));
        assert!(requires_pg19_simple_sql(r#"REPACK (CONCURRENTLY) "s"."t""#));
        assert!(requires_pg19_simple_sql(
            r#"REPACK (CONCURRENTLY, ANALYZE) "s"."t" USING INDEX "ix""#
        ));
        assert!(requires_pg19_simple_sql("  repack(analyze) dorm.room"));
        assert!(!requires_pg19_simple_sql(
            "CREATE INDEX CONCURRENTLY ix ON dorm.room (id)"
        ));
    }

    #[test]
    fn classifies_simple_exec_with_comments_whitespace_and_word_boundaries() {
        // Positive cases: tabs, newlines, leading line/nested-block comments, parentheses.
        for sql in [
            "",
            "   \t\n",
            "-- comment only",
            "/* nested /* comment */ only */",
            "BEGIN",
            "BEGIN;",
            "/* lead */ BEGIN\tISOLATION LEVEL SERIALIZABLE",
            "COMMIT;",
            "-- note\nCOMMIT\t",
            "ROLLBACK",
            "ROLLBACK;",
            "ROLLBACK\nTO SAVEPOINT sp",
            "CREATE\tDATABASE\tapp_db",
            "/* c */ DROP\nDATABASE app_db",
            "VACUUM",
            "VACUUM\t(FULL, ANALYZE)\tdorm.room",
            "-- lead\nVACUUM dorm.room",
            "/* outer /* inner */ */ VACUUM dorm.room",
            "SELECT 1; VACUUM dorm.room",
            "CREATE\tINDEX\nCONCURRENTLY\tix ON dorm.room (code)",
            "DROP INDEX CONCURRENTLY ix",
            "REPACK",
            "REPACK;",
            "REPACK\tdorm.room",
            "-- lead\nREPACK\n(CONCURRENTLY) dorm.room",
        ] {
            assert_eq!(classify_simple_exec(sql), SimpleExecMode::Bare, "{sql:?}");
        }

        // Negative cases: identifier substrings, quoted identifiers, literals, comments.
        for sql in [
            "CREATE TABLE vacuum_log (id int)",
            "CREATE TABLE repack_jobs (id int)",
            "CREATE TABLE concurrently_audit (id int)",
            "CREATE TABLE begin_events (id int)",
            "CREATE TABLE commit_log (id int)",
            "CREATE TABLE rollback_state (id int)",
            "CREATE TABLE create_database_notes (id int)",
            r#"CREATE TABLE "VACUUM" (id int)"#,
            r#"CREATE TABLE "CONCURRENTLY" (id int)"#,
            r#"CREATE TABLE "REPACK" (id int)"#,
            "SELECT 'VACUUM'",
            "SELECT E'escaped\\' VACUUM'",
            "SELECT $$CONCURRENTLY$$",
            "SELECT $tag$VACUUM$tag$",
            "/* VACUUM */ SELECT 1",
            "-- REPACK\nSELECT 1",
            r#"CREATE "DATABASE" foo"#,
            "CREATE TABLE t (id int)",
        ] {
            assert_eq!(classify_simple_exec(sql), SimpleExecMode::Normal, "{sql:?}");
        }
    }

    #[test]
    fn gates_repack_pg19_with_comments_whitespace_and_word_boundaries() {
        for sql in [
            "REPACK",
            "REPACK;",
            "REPACK\tdorm.room",
            "REPACK\n(CONCURRENTLY) dorm.room",
            "-- lead\nREPACK dorm.room",
            "/* outer /* inner */ */ repack(analyze) dorm.room",
        ] {
            assert!(requires_pg19_simple_sql(sql), "{sql:?}");
        }
        for sql in [
            "REPACK_jobs",
            "CREATE TABLE repack_jobs (id int)",
            r#""REPACK" dorm.room"#,
            "SELECT 'REPACK'",
            "/* REPACK */ SELECT 1",
            "-- REPACK\nSELECT 1",
            "",
        ] {
            assert!(!requires_pg19_simple_sql(sql), "{sql:?}");
        }
    }

    #[test]
    fn host_connect_order_preserves_or_permutes_hosts() {
        assert_eq!(
            host_connect_order(3, LoadBalanceHosts::Disable),
            vec![0, 1, 2]
        );
        assert_eq!(host_connect_order(1, LoadBalanceHosts::Random), vec![0]);
        let mut saw_non_identity = false;
        for _ in 0..32 {
            let ord = host_connect_order(4, LoadBalanceHosts::Random);
            let mut sorted = ord.clone();
            sorted.sort_unstable();
            assert_eq!(sorted, vec![0, 1, 2, 3]);
            if ord != vec![0, 1, 2, 3] {
                saw_non_identity = true;
            }
        }
        assert!(saw_non_identity);
    }
}
