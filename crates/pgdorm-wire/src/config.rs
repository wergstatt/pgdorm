//! PostgreSQL DSN parser (`postgresql://user:pass@host:port/db[?params]`).

use std::time::Duration;

use crate::error::WireError;

/// Default connection-pool acquire timeout (prevents silent deadlocks on nested checkout).
pub const DEFAULT_ACQUIRE_TIMEOUT: Duration = Duration::from_secs(30);

/// Connection pooling mode governing session-state assumptions (e.g. direct PG vs PgBouncer).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PoolMode {
    /// Direct PostgreSQL or session-level pooling (startup `options` & `ON COMMIT DELETE ROWS` allowed).
    #[default]
    Direct,
    /// Transaction-level pooler (e.g. PgBouncer `pool_mode = transaction`): omits startup `options`
    /// and disallows cross-transaction temp-table caching.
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

#[derive(Debug, Clone)]
pub struct PgConfig {
    pub host: String,
    pub port: u16,
    pub user: String,
    pub password: String,
    pub database: String,
    pub search_path: Option<String>,
    pub pool_mode: PoolMode,
    pub prepared_statements: bool,
    pub acquire_timeout: Option<Duration>,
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

fn parse_host_port(host_port: &str) -> Result<(String, u16), WireError> {
    if host_port.starts_with('[') {
        let end = host_port
            .find(']')
            .ok_or_else(|| WireError::InvalidDsn("unclosed IPv6 bracket in host".into()))?;
        let host = host_port[..=end].to_string();
        let rest = &host_port[end + 1..];
        if rest.is_empty() {
            return Ok((host, 5432));
        }
        let port_str = rest
            .strip_prefix(':')
            .ok_or_else(|| WireError::InvalidDsn(format!("unexpected host suffix: {rest:?}")))?;
        let port = port_str
            .parse::<u16>()
            .map_err(|_| WireError::InvalidDsn(format!("invalid port: {port_str}")))?;
        return Ok((host, port));
    }

    match host_port.rsplit_once(':') {
        Some((h, p)) => Ok((
            percent_decode(h)?,
            p.parse::<u16>()
                .map_err(|_| WireError::InvalidDsn(format!("invalid port: {p}")))?,
        )),
        None => Ok((percent_decode(host_port)?, 5432)),
    }
}

fn validate_query_params(query: &str) -> Result<(), WireError> {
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
                if val != "disable" {
                    return Err(WireError::InvalidDsn(format!(
                        "sslmode={val:?} is not supported yet; refusing plaintext downgrade"
                    )));
                }
            }
            _ => {
                return Err(WireError::InvalidDsn(format!(
                    "unsupported DSN query parameter: {key:?}"
                )));
            }
        }
    }
    Ok(())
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
        if let Some(q) = query_opt {
            validate_query_params(q)?;
        }
        let database = percent_decode(db_raw.trim())?;
        if database.is_empty() {
            return Err(WireError::InvalidDsn("DSN has empty database name".into()));
        }

        let (creds, host_port) = creds_and_host
            .rsplit_once('@')
            .ok_or_else(|| WireError::InvalidDsn("DSN missing user@host".into()))?;
        let (user, password) = match creds.split_once(':') {
            Some((u, p)) => (percent_decode(u)?, percent_decode(p)?),
            None => (percent_decode(creds)?, String::new()),
        };

        let (host, port) = parse_host_port(host_port)?;

        Ok(Self {
            host,
            port,
            user,
            password,
            database,
            search_path,
            pool_mode: PoolMode::Direct,
            prepared_statements: true,
            acquire_timeout: Some(DEFAULT_ACQUIRE_TIMEOUT),
        })
    }

    pub const fn with_pool_mode(mut self, pool_mode: PoolMode) -> Self {
        self.pool_mode = pool_mode;
        self
    }

    pub const fn with_prepared_statements(mut self, enabled: bool) -> Self {
        self.prepared_statements = enabled;
        self
    }

    pub const fn with_acquire_timeout(mut self, timeout: Option<Duration>) -> Self {
        self.acquire_timeout = timeout;
        self
    }

    pub fn addr(&self) -> String {
        format!("{}:{}", self.host, self.port)
    }
}

#[cfg(test)]
mod tests {
    use super::PgConfig;

    #[test]
    fn percent_encoded_credentials_are_decoded() {
        let cfg = PgConfig::from_dsn(
            "postgresql://app%2Duser:p%40ss%3Aword@db.internal:5432/app%5Fdb",
            None,
        )
        .expect("valid DSN");
        assert_eq!(cfg.user, "app-user");
        assert_eq!(cfg.password, "p@ss:word");
        assert_eq!(cfg.database, "app_db");
    }

    #[test]
    fn unsupported_query_parameters_are_not_silently_dropped() {
        for bad in [
            "postgresql://app:secret@db.internal/app?sslmode=require",
            "postgresql://app:secret@db.internal/app?sslmode=verify-full",
            "postgresql://app:secret@db.internal/app?unknown_param=1",
            "postgresql://app:secret@db.internal/app?malformed",
        ] {
            assert!(
                PgConfig::from_dsn(bad, None).is_err(),
                "expected DSN to be rejected: {bad}"
            );
        }
        let ok = PgConfig::from_dsn(
            "postgresql://app:secret@db.internal/app?sslmode=disable",
            None,
        );
        assert!(ok.is_ok());
    }

    #[test]
    fn bracketed_ipv6_host_without_port_uses_default_port() {
        let cfg = PgConfig::from_dsn("postgresql://app@[::1]/app", None).expect("valid DSN");
        assert_eq!(cfg.port, 5432);
        assert_eq!(cfg.addr(), "[::1]:5432");

        let cfg_port =
            PgConfig::from_dsn("postgresql://app@[::1]:5433/app", None).expect("valid IPv6+port");
        assert_eq!(cfg_port.port, 5433);
        assert_eq!(cfg_port.addr(), "[::1]:5433");
    }

    #[test]
    fn malformed_percent_encoding_is_rejected() {
        assert!(PgConfig::from_dsn("postgresql://app:bad%ZZ@localhost/db", None).is_err());
        assert!(PgConfig::from_dsn("postgresql://app:bad%2@localhost/db", None).is_err());
    }
}
