//! Single PostgreSQL v3 binary connection with SCRAM-SHA-256, LRU cache, pipelining, and WireObserver.

pub(crate) mod pipeline;
pub mod probe;
mod sasl;
mod simple_exec;
pub(crate) mod sql_lex;
mod startup;
#[cfg(test)]
mod tests;

use std::collections::{HashMap, HashSet};
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::{Duration, Instant};

use bytes::BytesMut;
use fallible_iterator::FallibleIterator;
use lru::LruCache;
use pgdorm_ir::PgCapabilities;
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use crate::config::{PgConfig, PgHost, PoolMode, SslMode, TargetSessionAttrs};
use crate::error::WireError;
use crate::row::ColumnMeta;
use crate::transport::{connect_stream, PgStream};

#[cfg(test)]
pub(crate) use simple_exec::format_search_path_option;
pub use simple_exec::parse_command_tag_rows;
pub(crate) use simple_exec::{
    apply_pooler_search_path, classify_simple_exec, format_config_search_path_option,
    parse_pg_error, parse_row_description, pooler_search_path_guc, requires_pg19_simple_sql,
    set_local_search_path_query, spawn_cancel_request, spawn_terminate, SimpleExecMode,
};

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
    /// True after receiving `CopyInResponse` and before flushing `CopyDone`/`CopyFail` or `ReadyForQuery`.
    pub(crate) in_copy_in: bool,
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
            in_copy_in: false,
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
        let order = simple_exec::host_connect_order(config.hosts.len(), config.load_balance_hosts);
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
        self.in_copy_in = false;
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
        if self.in_copy_in {
            let _ = self.send_copy_fail("cancelled").await?;
        }
        loop {
            match self.read_message().await? {
                Message::CopyInResponse(_) => {
                    self.in_copy_in = true;
                    let _ = self.send_copy_fail("cancelled").await?;
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    return Ok(());
                }
                _ => {}
            }
        }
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
