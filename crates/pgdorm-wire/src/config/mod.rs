//! PostgreSQL connection configuration types and builder methods.

mod dsn;
#[cfg(test)]
mod tests;

use std::fmt;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;

use crate::error::WireError;

pub const DEFAULT_ACQUIRE_TIMEOUT: Duration = Duration::from_secs(30);
pub const DEFAULT_CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
pub const DEFAULT_KEEPALIVES_IDLE: Duration = Duration::from_secs(60);
pub const DEFAULT_KEEPALIVES_INTERVAL: Duration = Duration::from_secs(10);
pub const DEFAULT_KEEPALIVES_COUNT: u32 = 5;

/// Dynamic async password/token factory invoked on each new connection (e.g. cloud IAM tokens).
pub type PasswordProvider =
    Arc<dyn Fn() -> Pin<Box<dyn Future<Output = Result<String, WireError>> + Send>> + Send + Sync>;

/// Connection pooling mode governing session-state assumptions (e.g. direct PG vs PgBouncer).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PoolMode {
    /// Direct PostgreSQL connection (startup `options`, `ON COMMIT DELETE ROWS`, and `LISTEN` allowed).
    #[default]
    Direct,
    /// Session-level pooler (e.g. PgBouncer `pool_mode = session`): allows `LISTEN`/`NOTIFY` when a
    /// pooler sits between client and PostgreSQL (`BackendKeyData.pid != pg_backend_pid()`).
    Session,
    /// Transaction-level pooler (e.g. PgBouncer `pool_mode = transaction`): omits auto-injected
    /// `search_path` startup `options` and disallows cross-transaction temp-table caching.
    Transaction,
}

impl PoolMode {
    pub const fn as_str(self) -> &'static str {
        match self {
            PoolMode::Direct => "direct",
            PoolMode::Session => "session",
            PoolMode::Transaction => "transaction",
        }
    }
}

/// PostgreSQL `sslmode` parameter (matches libpq semantics; defaults to `prefer`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SslMode {
    Disable,
    Allow,
    #[default]
    Prefer,
    Require,
    VerifyCa,
    VerifyFull,
}

/// PostgreSQL `sslrootcert` trust source (default OS trust store, explicit `system`, or PEM file).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub enum SslRootCert {
    #[default]
    Default,
    System,
    File(String),
}

/// PostgreSQL 17/18 `sslnegotiation` parameter (`postgres` SSLRequest vs `direct` ALPN TLS).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SslNegotiation {
    #[default]
    Postgres,
    Direct,
}

/// PostgreSQL `channel_binding` parameter for `SCRAM-SHA-256-PLUS` (`tls-server-end-point`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ChannelBindingMode {
    Disable,
    #[default]
    Prefer,
    Require,
}

/// Multi-host session attribute selector (`target_session_attrs`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum TargetSessionAttrs {
    #[default]
    Any,
    ReadWrite,
    ReadOnly,
    Primary,
    Standby,
    PreferStandby,
}

/// Multi-host selection policy (`load_balance_hosts`, libpq 16+).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum LoadBalanceHosts {
    #[default]
    Disable,
    Random,
}

/// Default per-connection prepared-statement LRU cache capacity.
pub const DEFAULT_STMT_CACHE_CAPACITY: usize = 256;
/// Upper bound for per-connection prepared-statement LRU cache capacity.
pub const MAX_STMT_CACHE_CAPACITY: usize = 4096;

/// Single parsed connection endpoint (TCP host:port or Unix domain socket directory + port).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PgHost {
    Tcp { host: String, port: u16 },
    Unix { dir: String, port: u16 },
}

#[derive(Clone)]
pub struct PgConfig {
    pub hosts: Vec<PgHost>,
    pub user: String,
    pub password: String,
    pub password_provider: Option<PasswordProvider>,
    pub oauth_token: Option<String>,
    pub oauth_token_provider: Option<PasswordProvider>,
    pub database: String,
    pub search_path: Option<String>,
    pub search_path_schemas: Vec<String>,
    pub options: Option<String>,
    pub application_name: Option<String>,
    pub sslmode: SslMode,
    pub sslrootcert: SslRootCert,
    pub sslcert: Option<String>,
    pub sslkey: Option<String>,
    pub sslnegotiation: SslNegotiation,
    pub channel_binding: ChannelBindingMode,
    pub target_session_attrs: TargetSessionAttrs,
    pub load_balance_hosts: LoadBalanceHosts,
    pub keepalives: bool,
    pub keepalives_idle: Option<Duration>,
    pub keepalives_interval: Option<Duration>,
    pub keepalives_count: Option<u32>,
    pub tcp_user_timeout: Option<Duration>,
    pub pool_mode: PoolMode,
    pub prepared_statements: bool,
    pub prepare_threshold: u32,
    pub stmt_cache_capacity: usize,
    pub connect_timeout: Option<Duration>,
    pub acquire_timeout: Option<Duration>,
    pub max_waiting: Option<usize>,
    pub max_queries: Option<u64>,
    pub max_lifetime: Option<Duration>,
    pub idle_timeout: Option<Duration>,
    pub test_before_acquire: bool,
}

impl fmt::Debug for PgConfig {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("PgConfig")
            .field("hosts", &self.hosts)
            .field("user", &self.user)
            .field("password", &"<redacted>")
            .field("password_provider", &self.password_provider.is_some())
            .field(
                "oauth_token",
                &self.oauth_token.as_ref().map(|_| "<redacted>"),
            )
            .field("oauth_token_provider", &self.oauth_token_provider.is_some())
            .field("database", &self.database)
            .field("search_path", &self.search_path)
            .field("options", &self.options)
            .field("application_name", &self.application_name)
            .field("sslmode", &self.sslmode)
            .field("sslrootcert", &self.sslrootcert)
            .field("sslcert", &self.sslcert)
            .field("sslkey", &self.sslkey.as_ref().map(|_| "<redacted>"))
            .field("sslnegotiation", &self.sslnegotiation)
            .field("channel_binding", &self.channel_binding)
            .field("target_session_attrs", &self.target_session_attrs)
            .field("load_balance_hosts", &self.load_balance_hosts)
            .field("keepalives", &self.keepalives)
            .field("keepalives_idle", &self.keepalives_idle)
            .field("keepalives_interval", &self.keepalives_interval)
            .field("keepalives_count", &self.keepalives_count)
            .field("tcp_user_timeout", &self.tcp_user_timeout)
            .field("pool_mode", &self.pool_mode)
            .field("prepared_statements", &self.prepared_statements)
            .field("prepare_threshold", &self.prepare_threshold)
            .field("stmt_cache_capacity", &self.stmt_cache_capacity)
            .field("connect_timeout", &self.connect_timeout)
            .field("acquire_timeout", &self.acquire_timeout)
            .field("max_waiting", &self.max_waiting)
            .field("max_queries", &self.max_queries)
            .field("max_lifetime", &self.max_lifetime)
            .field("idle_timeout", &self.idle_timeout)
            .field("test_before_acquire", &self.test_before_acquire)
            .finish()
    }
}

macro_rules! config_setters {
    ($(pub const fn $fn:ident($field:ident: $ty:ty);)*) => {
        $(pub const fn $fn(mut self, val: $ty) -> Self {
            self.$field = val;
            self
        })*
    };
}

impl PgConfig {
    pub fn with_password(mut self, password: String) -> Self {
        self.password = password;
        self
    }

    pub fn with_password_provider(mut self, provider: Option<PasswordProvider>) -> Self {
        self.password_provider = provider;
        self
    }

    pub fn with_oauth_token(mut self, token: Option<String>) -> Self {
        self.oauth_token = token;
        self
    }

    pub fn with_oauth_token_provider(mut self, provider: Option<PasswordProvider>) -> Self {
        self.oauth_token_provider = provider;
        self
    }

    pub const fn with_prepare_threshold(mut self, threshold: u32) -> Self {
        self.prepare_threshold = threshold;
        self
    }

    pub fn with_application_name(mut self, app_name: Option<String>) -> Self {
        if let Some(name) = app_name {
            self.application_name = Some(name);
        }
        self
    }

    config_setters! {
        pub const fn with_load_balance_hosts(load_balance_hosts: LoadBalanceHosts);
        pub const fn with_keepalives(keepalives: bool);
        pub const fn with_keepalives_idle(keepalives_idle: Option<Duration>);
        pub const fn with_keepalives_interval(keepalives_interval: Option<Duration>);
        pub const fn with_keepalives_count(keepalives_count: Option<u32>);
        pub const fn with_pool_mode(pool_mode: PoolMode);
        pub const fn with_prepared_statements(prepared_statements: bool);
        pub const fn with_stmt_cache_capacity(stmt_cache_capacity: usize);
        pub const fn with_connect_timeout(connect_timeout: Option<Duration>);
        pub const fn with_acquire_timeout(acquire_timeout: Option<Duration>);
        pub const fn with_max_waiting(max_waiting: Option<usize>);
        pub const fn with_max_queries(max_queries: Option<u64>);
        pub const fn with_max_lifetime(max_lifetime: Option<Duration>);
        pub const fn with_idle_timeout(idle_timeout: Option<Duration>);
        pub const fn with_test_before_acquire(test_before_acquire: bool);
    }

    pub fn endpoint_summary(&self) -> String {
        let hosts: Vec<String> = self
            .hosts
            .iter()
            .map(|h| match h {
                PgHost::Tcp { host, port } => format!("{host}:{port}"),
                PgHost::Unix { dir, port } => format_unix_socket_addr(dir, *port),
            })
            .collect();
        format!("{}/{}", hosts.join(","), self.database)
    }

    pub fn primary_addr(&self) -> String {
        match &self.hosts[0] {
            PgHost::Tcp { host, port } => format!("{host}:{port}"),
            PgHost::Unix { dir, port } => format_unix_socket_addr(dir, *port),
        }
    }
}

pub(crate) fn format_unix_socket_addr(dir: &str, port: u16) -> String {
    let base = match dir {
        "/" => "",
        "@" | "@/" => "@",
        other => {
            let trimmed = other.trim_end_matches('/');
            if trimmed.is_empty() {
                ""
            } else {
                trimmed
            }
        }
    };
    format!("{base}/.s.PGSQL.{port}")
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

pub(super) fn percent_decode(raw: &str) -> Result<String, WireError> {
    let bytes = raw.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            if i + 2 >= bytes.len() {
                return Err(WireError::InvalidDsn(format!(
                    "truncated percent-encoding in {raw:?}"
                )));
            }
            let hi = hex_val(bytes[i + 1]).ok_or_else(|| {
                WireError::InvalidDsn(format!("invalid percent-encoding in {raw:?}"))
            })?;
            let lo = hex_val(bytes[i + 2]).ok_or_else(|| {
                WireError::InvalidDsn(format!("invalid percent-encoding in {raw:?}"))
            })?;
            out.push((hi << 4) | lo);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out)
        .map_err(|e| WireError::InvalidDsn(format!("invalid UTF-8 after percent-decoding: {e}")))
}

pub(super) fn parse_single_host_port(
    host_port: &str,
    default_port: u16,
) -> Result<PgHost, WireError> {
    if host_port.starts_with('[') {
        let end = host_port
            .find(']')
            .ok_or_else(|| WireError::InvalidDsn("unclosed IPv6 bracket in host".into()))?;
        let host = host_port[..=end].to_string();
        let rest = &host_port[end + 1..];
        if rest.is_empty() {
            return Ok(PgHost::Tcp {
                host,
                port: default_port,
            });
        }
        let port_str = rest
            .strip_prefix(':')
            .ok_or_else(|| WireError::InvalidDsn(format!("unexpected host suffix: {rest:?}")))?;
        let port = port_str
            .parse::<u16>()
            .map_err(|_| WireError::InvalidDsn(format!("invalid port: {port_str}")))?;
        return Ok(PgHost::Tcp { host, port });
    }

    let (raw_h, port) = match host_port.rsplit_once(':') {
        Some((h, p)) => (
            percent_decode(h)?,
            p.parse::<u16>()
                .map_err(|_| WireError::InvalidDsn(format!("invalid port: {p}")))?,
        ),
        None => (percent_decode(host_port)?, default_port),
    };
    if raw_h.starts_with('/') || raw_h.starts_with('@') {
        Ok(PgHost::Unix { dir: raw_h, port })
    } else {
        Ok(PgHost::Tcp { host: raw_h, port })
    }
}
