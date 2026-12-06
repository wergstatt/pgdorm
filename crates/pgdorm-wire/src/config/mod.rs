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

/// Dynamic async password/token factory invoked on each new connection (e.g. cloud IAM tokens).
pub type PasswordProvider =
    Arc<dyn Fn() -> Pin<Box<dyn Future<Output = Result<String, WireError>> + Send>> + Send + Sync>;

/// Connection pooling mode governing session-state assumptions (e.g. direct PG vs PgBouncer).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PoolMode {
    /// Direct PostgreSQL or session-level pooling (startup `options` & `ON COMMIT DELETE ROWS` allowed).
    #[default]
    Direct,
    /// Transaction-level pooler (e.g. PgBouncer `pool_mode = transaction`): omits auto-injected
    /// `search_path` startup `options` and disallows cross-transaction temp-table caching.
    Transaction,
}

impl PoolMode {
    pub const fn as_str(self) -> &'static str {
        match self {
            PoolMode::Direct => "direct",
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
    PreferStandby,
}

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
    pub pool_mode: PoolMode,
    pub prepared_statements: bool,
    pub prepare_threshold: u32,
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
            .field("pool_mode", &self.pool_mode)
            .field("prepared_statements", &self.prepared_statements)
            .field("prepare_threshold", &self.prepare_threshold)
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

impl PgConfig {
    pub fn with_password(mut self, password: String) -> Self {
        self.password = password;
        self
    }

    pub fn with_password_provider(mut self, provider: Option<PasswordProvider>) -> Self {
        self.password_provider = provider;
        self
    }

    pub const fn with_pool_mode(mut self, pool_mode: PoolMode) -> Self {
        self.pool_mode = pool_mode;
        self
    }

    pub const fn with_prepared_statements(mut self, enabled: bool) -> Self {
        self.prepared_statements = enabled;
        self
    }

    pub const fn with_prepare_threshold(mut self, threshold: u32) -> Self {
        self.prepare_threshold = if threshold == 0 { 1 } else { threshold };
        self
    }

    pub const fn with_connect_timeout(mut self, timeout: Option<Duration>) -> Self {
        self.connect_timeout = timeout;
        self
    }

    pub const fn with_acquire_timeout(mut self, timeout: Option<Duration>) -> Self {
        self.acquire_timeout = timeout;
        self
    }

    pub const fn with_max_waiting(mut self, max_waiting: Option<usize>) -> Self {
        self.max_waiting = max_waiting;
        self
    }

    pub const fn with_max_queries(mut self, max_queries: Option<u64>) -> Self {
        self.max_queries = max_queries;
        self
    }

    pub const fn with_max_lifetime(mut self, max_lifetime: Option<Duration>) -> Self {
        self.max_lifetime = max_lifetime;
        self
    }

    pub const fn with_idle_timeout(mut self, idle_timeout: Option<Duration>) -> Self {
        self.idle_timeout = idle_timeout;
        self
    }

    pub const fn with_test_before_acquire(mut self, enabled: bool) -> Self {
        self.test_before_acquire = enabled;
        self
    }

    pub fn with_application_name(mut self, app_name: Option<String>) -> Self {
        if let Some(name) = app_name {
            self.application_name = Some(name);
        }
        self
    }

    pub fn primary_addr(&self) -> String {
        match &self.hosts[0] {
            PgHost::Tcp { host, port } => format!("{host}:{port}"),
            PgHost::Unix { dir, port } => format!("{dir}/.s.PGSQL.{port}"),
        }
    }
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
    if raw_h.starts_with('/') {
        Ok(PgHost::Unix { dir: raw_h, port })
    } else {
        Ok(PgHost::Tcp { host: raw_h, port })
    }
}
