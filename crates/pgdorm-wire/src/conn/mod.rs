//! Single PostgreSQL v3 binary connection with SCRAM-SHA-256, LRU cache, pipelining, and WireObserver.

use std::collections::{HashMap, HashSet};
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::Instant;

use bytes::BytesMut;
use fallible_iterator::FallibleIterator;
use lru::LruCache;
use pgdorm_ir::PgCapabilities;
use postgres_protocol::authentication::md5_hash;
use postgres_protocol::authentication::sasl::{
    ChannelBinding, ScramSha256, SCRAM_SHA_256, SCRAM_SHA_256_PLUS,
};
use postgres_protocol::message::backend::{ErrorResponseBody, Message, RowDescriptionBody};
use postgres_protocol::message::frontend;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

use crate::config::{ChannelBindingMode, PgConfig, PgHost, PoolMode, SslMode, TargetSessionAttrs};
use crate::error::{PgError, WireError};
use crate::row::ColumnMeta;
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
    server_version_str: String,
    tls_active: bool,
    channel_binding_used: bool,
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
            read_buf: BytesMut::with_capacity(8192),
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

    async fn resolve_password(config: &PgConfig) -> Result<String, WireError> {
        match &config.password_provider {
            Some(provider) => provider().await,
            None => Ok(config.password.clone()),
        }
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
        // PgBouncer rejects auto-injected `-c search_path=...` startup options by default (08P01),
        // so in transaction-pooling mode pgdorm relies on explicit schema qualification in SQL.
        // User-supplied DSN `?options=...` (e.g. Neon `options=endpoint=...`) are still forwarded.
        let merged_options: Option<String> =
            match (self.pool_mode, &config.options, &config.search_path) {
                (PoolMode::Direct, Some(opts), Some(sp)) => {
                    Some(format!("{opts} {}", format_search_path_option(sp)))
                }
                (PoolMode::Direct, None, Some(sp)) => Some(format_search_path_option(sp)),
                (_, Some(opts), _) => Some(opts.clone()),
                (PoolMode::Direct, None, None) | (PoolMode::Transaction, None, _) => None,
            };
        if let Some(opts) = merged_options {
            params.push(("options", opts));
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
                    let password = Self::resolve_password(config).await?;
                    self.write_buf.clear();
                    frontend::password_message(password.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationMd5Password(body) => {
                    let password = Self::resolve_password(config).await?;
                    let hash = md5_hash(config.user.as_bytes(), password.as_bytes(), body.salt());
                    self.write_buf.clear();
                    frontend::password_message(hash.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSasl(body) => {
                    let mut mechs = body.mechanisms();
                    let mut has_scram = false;
                    let mut has_scram_plus = false;
                    while let Some(m) = mechs
                        .next()
                        .map_err(|e| WireError::Protocol(format!("SASL mech error: {e}")))?
                    {
                        if m == SCRAM_SHA_256_PLUS {
                            has_scram_plus = true;
                        } else if m == SCRAM_SHA_256 {
                            has_scram = true;
                        }
                    }

                    let (mech, cb, used_cb) = match config.channel_binding {
                        ChannelBindingMode::Require => {
                            if !self.tls_active {
                                return Err(WireError::Protocol(
                                    "channel_binding=require cannot be satisfied without TLS"
                                        .into(),
                                ));
                            }
                            if !has_scram_plus {
                                return Err(WireError::Protocol(
                                    "channel_binding=require failed: server did not offer SCRAM-SHA-256-PLUS"
                                        .into(),
                                ));
                            }
                            let digest =
                                self.stream.tls_server_end_point_hash()?.ok_or_else(|| {
                                    WireError::Protocol(
                                        "channel_binding=require failed: missing TLS server certificate"
                                            .into(),
                                    )
                                })?;
                            (
                                SCRAM_SHA_256_PLUS,
                                ChannelBinding::tls_server_end_point(digest),
                                true,
                            )
                        }
                        ChannelBindingMode::Prefer => {
                            if self.tls_active && has_scram_plus {
                                if let Some(digest) = self.stream.tls_server_end_point_hash()? {
                                    (
                                        SCRAM_SHA_256_PLUS,
                                        ChannelBinding::tls_server_end_point(digest),
                                        true,
                                    )
                                } else if has_scram {
                                    (SCRAM_SHA_256, ChannelBinding::unrequested(), false)
                                } else {
                                    return Err(WireError::Protocol(
                                        "server does not offer SCRAM-SHA-256".into(),
                                    ));
                                }
                            } else if has_scram {
                                (SCRAM_SHA_256, ChannelBinding::unrequested(), false)
                            } else {
                                return Err(WireError::Protocol(
                                    "server does not offer SCRAM-SHA-256".into(),
                                ));
                            }
                        }
                        ChannelBindingMode::Disable => {
                            if !has_scram {
                                return Err(WireError::Protocol(
                                    "server does not offer SCRAM-SHA-256".into(),
                                ));
                            }
                            // RFC 5802: `n,,` tells PostgreSQL the client intentionally disabled
                            // channel binding (sending `y,,` on a TLS server triggers 28000).
                            (SCRAM_SHA_256, ChannelBinding::unsupported(), false)
                        }
                    };

                    let password = Self::resolve_password(config).await?;
                    let state = ScramSha256::new(password.as_bytes(), cb);
                    self.write_buf.clear();
                    frontend::sasl_initial_response(mech, state.message(), &mut self.write_buf)?;
                    self.flush_write().await?;
                    self.channel_binding_used = used_cb;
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
                            self.server_version_str = val.to_owned();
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

        if config.channel_binding == ChannelBindingMode::Require && !self.channel_binding_used {
            return Err(WireError::Protocol(
                "channel_binding=require failed: server did not authenticate with SCRAM-SHA-256-PLUS"
                    .into(),
            ));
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
    let mut schema = None;
    let mut table = None;
    let mut column = None;
    let mut constraint = None;
    let mut position = None;
    let mut context = None;
    let mut fields = err.fields();
    while let Ok(Some(field)) = fields.next() {
        let val = || String::from_utf8_lossy(field.value_bytes()).into_owned();
        match field.type_() {
            b'C' => sqlstate = val(),
            b'M' => message = val(),
            b'D' => detail = Some(val()),
            b'H' => hint = Some(val()),
            b's' => schema = Some(val()),
            b't' => table = Some(val()),
            b'c' => column = Some(val()),
            b'n' => constraint = Some(val()),
            b'P' => position = val().parse::<u32>().ok(),
            b'W' => context = Some(val()),
            _ => {}
        }
    }
    WireError::Postgres(Box::new(PgError {
        sqlstate,
        message,
        detail,
        hint,
        schema,
        table,
        column,
        constraint,
        position,
        context,
        stmt_index: None,
        op_tag: None,
        sql: None,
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

pub(crate) mod pipeline;
