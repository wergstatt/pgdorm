//! PostgreSQL DSN parser (`postgresql://user:pass@host1:port1,host2:port2/db[?params]`).

use std::fmt;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;

use crate::error::WireError;

/// Default connection-pool acquire timeout (prevents silent deadlocks on nested checkout).
pub const DEFAULT_ACQUIRE_TIMEOUT: Duration = Duration::from_secs(30);

/// Default per-host TCP + TLS connect timeout (prevents 60–120s blackhole stalls on cloud failover).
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

/// PostgreSQL `sslrootcert` trust source (bundled WebPKI roots, OS `system` store, or PEM file).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub enum SslRootCert {
    #[default]
    WebPki,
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

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn percent_decode(raw: &str) -> Result<String, WireError> {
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

fn parse_single_host_port(host_port: &str, default_port: u16) -> Result<PgHost, WireError> {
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

struct ParsedQueryParams {
    sslmode: SslMode,
    sslrootcert: SslRootCert,
    sslcert: Option<String>,
    sslkey: Option<String>,
    sslnegotiation: SslNegotiation,
    channel_binding: ChannelBindingMode,
    target_session_attrs: TargetSessionAttrs,
    application_name: Option<String>,
    options: Option<String>,
    connect_timeout: Option<Duration>,
    host_override: Option<String>,
    port_override: Option<u16>,
}

impl Default for ParsedQueryParams {
    fn default() -> Self {
        Self {
            sslmode: SslMode::Prefer,
            sslrootcert: SslRootCert::WebPki,
            sslcert: None,
            sslkey: None,
            sslnegotiation: SslNegotiation::Postgres,
            channel_binding: ChannelBindingMode::Prefer,
            target_session_attrs: TargetSessionAttrs::Any,
            application_name: None,
            options: None,
            connect_timeout: Some(DEFAULT_CONNECT_TIMEOUT),
            host_override: None,
            port_override: None,
        }
    }
}

fn parse_query_params(query: &str) -> Result<ParsedQueryParams, WireError> {
    let mut parsed = ParsedQueryParams::default();
    for pair in query.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (raw_k, raw_v) = pair.split_once('=').ok_or_else(|| {
            WireError::InvalidDsn(format!("malformed DSN query parameter: {pair:?}"))
        })?;
        let key = percent_decode(raw_k)?;
        let val = percent_decode(raw_v)?;
        match key.as_str() {
            "sslmode" => {
                parsed.sslmode = match val.as_str() {
                    "disable" => SslMode::Disable,
                    "allow" => SslMode::Allow,
                    "prefer" => SslMode::Prefer,
                    "require" => SslMode::Require,
                    "verify-ca" => SslMode::VerifyCa,
                    "verify-full" => SslMode::VerifyFull,
                    _ => {
                        return Err(WireError::InvalidDsn(format!(
                            "unknown sslmode value: {val:?}"
                        )));
                    }
                };
            }
            "sslrootcert" => {
                if val.is_empty() {
                    return Err(WireError::InvalidDsn(
                        "sslrootcert must be 'system' or a non-empty file path".into(),
                    ));
                }
                parsed.sslrootcert = if val == "system" {
                    SslRootCert::System
                } else {
                    SslRootCert::File(val)
                };
            }
            "sslcert" => {
                if val.is_empty() {
                    return Err(WireError::InvalidDsn(
                        "sslcert must be a non-empty file path".into(),
                    ));
                }
                parsed.sslcert = Some(val);
            }
            "sslkey" => {
                if val.is_empty() {
                    return Err(WireError::InvalidDsn(
                        "sslkey must be a non-empty file path".into(),
                    ));
                }
                parsed.sslkey = Some(val);
            }
            "sslnegotiation" => {
                parsed.sslnegotiation = match val.as_str() {
                    "postgres" => SslNegotiation::Postgres,
                    "direct" => SslNegotiation::Direct,
                    _ => {
                        return Err(WireError::InvalidDsn(format!(
                            "unknown sslnegotiation value: {val:?} (expected 'postgres' or 'direct')"
                        )));
                    }
                };
            }
            "channel_binding" => {
                parsed.channel_binding = match val.as_str() {
                    "disable" => ChannelBindingMode::Disable,
                    "prefer" => ChannelBindingMode::Prefer,
                    "require" => ChannelBindingMode::Require,
                    _ => {
                        return Err(WireError::InvalidDsn(format!(
                            "unknown channel_binding value: {val:?} (expected 'disable', 'prefer', or 'require')"
                        )));
                    }
                };
            }
            "target_session_attrs" => {
                parsed.target_session_attrs = match val.as_str() {
                    "any" => TargetSessionAttrs::Any,
                    "read-write" => TargetSessionAttrs::ReadWrite,
                    "read-only" => TargetSessionAttrs::ReadOnly,
                    "prefer-standby" => TargetSessionAttrs::PreferStandby,
                    _ => {
                        return Err(WireError::InvalidDsn(format!(
                            "unknown target_session_attrs value: {val:?}"
                        )));
                    }
                };
            }
            "application_name" => {
                parsed.application_name = Some(val);
            }
            "options" => {
                if !val.is_empty() {
                    parsed.options = Some(val);
                }
            }
            "connect_timeout" => {
                let secs = val.parse::<u64>().map_err(|_| {
                    WireError::InvalidDsn(format!(
                        "invalid connect_timeout value: {val:?} (expected non-negative integer seconds)"
                    ))
                })?;
                parsed.connect_timeout = if secs == 0 {
                    None
                } else {
                    Some(Duration::from_secs(secs))
                };
            }
            "host" => {
                if val.is_empty() {
                    return Err(WireError::InvalidDsn(
                        "DSN host query parameter must be non-empty".into(),
                    ));
                }
                parsed.host_override = Some(val);
            }
            "port" => {
                let p = val
                    .parse::<u16>()
                    .map_err(|_| WireError::InvalidDsn(format!("invalid port: {val}")))?;
                parsed.port_override = Some(p);
            }
            _ => {
                return Err(WireError::InvalidDsn(format!(
                    "unsupported DSN query parameter: {key:?}"
                )));
            }
        }
    }
    if parsed.sslnegotiation == SslNegotiation::Direct
        && matches!(parsed.sslmode, SslMode::Disable | SslMode::Allow)
    {
        return Err(WireError::InvalidDsn(
            "sslnegotiation=direct requires sslmode=prefer|require|verify-ca|verify-full".into(),
        ));
    }
    if parsed.channel_binding == ChannelBindingMode::Require && parsed.sslmode == SslMode::Disable {
        return Err(WireError::InvalidDsn(
            "channel_binding=require requires TLS (cannot be combined with sslmode=disable)".into(),
        ));
    }
    if parsed.sslcert.is_some() != parsed.sslkey.is_some() {
        return Err(WireError::InvalidDsn(
            "sslcert and sslkey must both be specified together for mTLS client authentication"
                .into(),
        ));
    }
    Ok(parsed)
}

impl PgConfig {
    pub fn from_dsn(dsn: &str, search_path: Option<String>) -> Result<Self, WireError> {
        let rest = dsn
            .strip_prefix("postgresql://")
            .or_else(|| dsn.strip_prefix("postgres://"))
            .ok_or_else(|| {
                WireError::InvalidDsn("DSN must start with postgresql:// or postgres://".into())
            })?;

        let (creds_and_host, db_and_query) = rest
            .split_once('/')
            .ok_or_else(|| WireError::InvalidDsn("DSN missing /database".into()))?;
        let (db_raw, query_opt) = match db_and_query.split_once('?') {
            Some((d, q)) => (d, Some(q)),
            None => (db_and_query, None),
        };
        let qp = match query_opt {
            Some(q) => parse_query_params(q)?,
            None => ParsedQueryParams::default(),
        };
        let database = percent_decode(db_raw.trim())?;
        if database.is_empty() {
            return Err(WireError::InvalidDsn("DSN has empty database name".into()));
        }

        let (creds, host_part) = creds_and_host
            .rsplit_once('@')
            .ok_or_else(|| WireError::InvalidDsn("DSN missing user@host".into()))?;
        let (user, password) = match creds.split_once(':') {
            Some((u, p)) => (percent_decode(u)?, percent_decode(p)?),
            None => (percent_decode(creds)?, String::new()),
        };

        let default_port = qp.port_override.unwrap_or(5432);
        let hosts: Vec<PgHost> = if let Some(h_override) = qp.host_override {
            h_override
                .split(',')
                .map(|part| parse_single_host_port(part.trim(), default_port))
                .collect::<Result<Vec<_>, _>>()?
        } else {
            if host_part.is_empty() {
                return Err(WireError::InvalidDsn(
                    "DSN missing host (provide host in authority or ?host=/socket/dir)".into(),
                ));
            }
            host_part
                .split(',')
                .map(|part| parse_single_host_port(part.trim(), default_port))
                .collect::<Result<Vec<_>, _>>()?
        };
        if hosts.is_empty() {
            return Err(WireError::InvalidDsn("DSN has no hosts".into()));
        }

        Ok(Self {
            hosts,
            user,
            password,
            password_provider: None,
            database,
            search_path,
            options: qp.options,
            application_name: qp.application_name,
            sslmode: qp.sslmode,
            sslrootcert: qp.sslrootcert,
            sslcert: qp.sslcert,
            sslkey: qp.sslkey,
            sslnegotiation: qp.sslnegotiation,
            channel_binding: qp.channel_binding,
            target_session_attrs: qp.target_session_attrs,
            pool_mode: PoolMode::Direct,
            prepared_statements: true,
            prepare_threshold: 1,
            connect_timeout: qp.connect_timeout,
            acquire_timeout: Some(DEFAULT_ACQUIRE_TIMEOUT),
            max_waiting: None,
            max_queries: None,
            max_lifetime: None,
            idle_timeout: None,
            test_before_acquire: false,
        })
    }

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

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::{
        ChannelBindingMode, PgConfig, PgHost, SslMode, SslNegotiation, SslRootCert,
        TargetSessionAttrs, DEFAULT_CONNECT_TIMEOUT,
    };

    #[test]
    fn percent_encoded_credentials_and_defaults() {
        let cfg = PgConfig::from_dsn(
            "postgresql://app%2Duser:p%40ss%3Aword@db.internal:5432/app%5Fdb",
            None,
        )
        .expect("valid DSN");
        assert_eq!(cfg.user, "app-user");
        assert_eq!(cfg.password, "p@ss:word");
        assert_eq!(cfg.database, "app_db");
        assert_eq!(cfg.sslmode, SslMode::Prefer);
        assert_eq!(cfg.sslrootcert, SslRootCert::WebPki);
        assert_eq!(cfg.channel_binding, ChannelBindingMode::Prefer);
        assert_eq!(cfg.connect_timeout, Some(DEFAULT_CONNECT_TIMEOUT));
    }

    #[test]
    fn cloud_dsn_parameters_parse_cleanly() {
        let neon = PgConfig::from_dsn(
            "postgresql://alex:secret@ep-cool-pooler.us-east-2.aws.neon.tech/neondb\
             ?sslmode=require&channel_binding=require&options=endpoint%3Dep-cool&connect_timeout=5",
            None,
        )
        .expect("valid Neon DSN");
        assert_eq!(neon.sslmode, SslMode::Require);
        assert_eq!(neon.channel_binding, ChannelBindingMode::Require);
        assert_eq!(neon.options.as_deref(), Some("endpoint=ep-cool"));
        assert_eq!(neon.connect_timeout, Some(Duration::from_secs(5)));

        let mtls = PgConfig::from_dsn(
            "postgresql://app:pw@pg.cloud:5432/app\
             ?sslmode=verify-full&sslrootcert=system&sslcert=/tmp/c.crt&sslkey=/tmp/c.key\
             &sslnegotiation=direct&connect_timeout=0",
            None,
        )
        .expect("valid mTLS system-cert DSN");
        assert_eq!(mtls.sslmode, SslMode::VerifyFull);
        assert_eq!(mtls.sslrootcert, SslRootCert::System);
        assert_eq!(mtls.sslcert.as_deref(), Some("/tmp/c.crt"));
        assert_eq!(mtls.sslkey.as_deref(), Some("/tmp/c.key"));
        assert_eq!(mtls.sslnegotiation, SslNegotiation::Direct);
        assert_eq!(mtls.connect_timeout, None);
    }

    #[test]
    fn unsupported_or_conflicting_query_parameters_are_rejected() {
        for bad in [
            "postgresql://app:secret@db.internal/app?sslmode=bogus",
            "postgresql://app:secret@db.internal/app?sslnegotiation=direct&sslmode=disable",
            "postgresql://app:secret@db.internal/app?channel_binding=require&sslmode=disable",
            "postgresql://app:secret@db.internal/app?channel_binding=bogus",
            "postgresql://app:secret@db.internal/app?sslcert=/tmp/only.crt",
            "postgresql://app:secret@db.internal/app?sslkey=/tmp/only.key",
            "postgresql://app:secret@db.internal/app?connect_timeout=abc",
            "postgresql://app:secret@db.internal/app?target_session_attrs=bogus",
            "postgresql://app:secret@db.internal/app?unknown_param=1",
            "postgresql://app:secret@db.internal/app?malformed",
        ] {
            assert!(
                PgConfig::from_dsn(bad, None).is_err(),
                "expected DSN to be rejected: {bad}"
            );
        }
        let ok = PgConfig::from_dsn(
            "postgresql://app:secret@db.internal/app?sslmode=verify-full&sslnegotiation=direct&sslrootcert=/tmp/ca.pem&application_name=svc",
            None,
        )
        .expect("valid TLS DSN");
        assert_eq!(ok.sslmode, SslMode::VerifyFull);
        assert_eq!(ok.sslnegotiation, SslNegotiation::Direct);
        assert_eq!(ok.sslrootcert, SslRootCert::File("/tmp/ca.pem".into()));
        assert_eq!(ok.application_name.as_deref(), Some("svc"));
    }

    #[test]
    fn multi_host_and_unix_socket_dsns_parse_cleanly() {
        let multi = PgConfig::from_dsn(
            "postgresql://app:pw@primary.db:5432,replica.db:5433/app?target_session_attrs=prefer-standby",
            None,
        )
        .expect("valid multi-host DSN");
        assert_eq!(
            multi.hosts,
            vec![
                PgHost::Tcp {
                    host: "primary.db".into(),
                    port: 5432,
                },
                PgHost::Tcp {
                    host: "replica.db".into(),
                    port: 5433,
                },
            ]
        );
        assert_eq!(
            multi.target_session_attrs,
            TargetSessionAttrs::PreferStandby
        );

        let unix = PgConfig::from_dsn(
            "postgresql://app@/app?host=/var/run/postgresql&port=5434",
            None,
        )
        .expect("valid unix socket DSN");
        assert_eq!(
            unix.hosts,
            vec![PgHost::Unix {
                dir: "/var/run/postgresql".into(),
                port: 5434,
            }]
        );
        assert_eq!(unix.primary_addr(), "/var/run/postgresql/.s.PGSQL.5434");
    }

    #[test]
    fn bracketed_ipv6_host_without_port_uses_default_port() {
        let cfg = PgConfig::from_dsn("postgresql://app@[::1]/app", None).expect("valid DSN");
        assert_eq!(cfg.primary_addr(), "[::1]:5432");

        let cfg_port =
            PgConfig::from_dsn("postgresql://app@[::1]:5433/app", None).expect("valid IPv6+port");
        assert_eq!(cfg_port.primary_addr(), "[::1]:5433");
    }

    #[test]
    fn malformed_percent_encoding_is_rejected() {
        assert!(PgConfig::from_dsn("postgresql://app:bad%ZZ@localhost/db", None).is_err());
        assert!(PgConfig::from_dsn("postgresql://app:bad%2@localhost/db", None).is_err());
    }
}
