//! Single PostgreSQL v3 binary connection with SCRAM-SHA-256, LRU cache, pipelining, and WireObserver.

pub(crate) mod pipeline;
mod protocol;
pub(crate) mod search_path;
mod startup;

use std::collections::{HashMap, HashSet};
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::Instant;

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

pub(crate) use protocol::{
    parse_command_tag_rows, parse_pg_error, parse_row_description, spawn_cancel_request,
};
pub(crate) use search_path::format_config_search_path_option;

const STMT_CACHE_CAPACITY: usize = 256;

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
    pub(crate) next_stmt_id: u64,
    pub(crate) bytes_read_counter: usize,
    initialized_temp_tables: HashSet<String>,
    /// Last PostgreSQL `ReadyForQuery` transaction status byte: `b'I'` idle, `b'T'` in tx, `b'E'` failed tx.
    pub(crate) tx_status: u8,
    /// True from the moment bytes are flushed to PostgreSQL until the terminal `ReadyForQuery` arrives.
    /// Guards against returning a desynchronized socket to the pool when an async task is cancelled.
    pub(crate) in_flight: bool,
    /// `(process_id, secret_key)` from `BackendKeyData` for out-of-band `CancelRequest`.
    pub(super) backend_key: Option<(i32, i32)>,
    cancel_host: PgHost,
    pub(super) pool_mode: PoolMode,
    prepared_statements: bool,
    pub(crate) prepare_threshold: u32,
    pub(crate) shape_counts: HashMap<(u64, Vec<u32>), u32>,
    pub(crate) queries_executed: u64,
    generation: u64,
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
            read_buf: BytesMut::with_capacity(65_536),
            write_buf: BytesMut::with_capacity(4096),
            capabilities: PgCapabilities::from_version_num(pgdorm_ir::MIN_POSTGRES_VERSION)?,
            server_version_str: String::new(),
            tls_active,
            channel_binding_used: false,
            stmt_cache: LruCache::new(NonZeroUsize::MIN.saturating_add(STMT_CACHE_CAPACITY - 1)),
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
            prepare_threshold: config.prepare_threshold,
            shape_counts: HashMap::new(),
            queries_executed: 0,
            generation: 0,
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

    pub(super) async fn close_statement(&mut self, name: &str) -> Result<(), WireError> {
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
