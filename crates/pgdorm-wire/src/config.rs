//! Minimal PostgreSQL DSN parser (`postgresql://user:pass@host:port/db`).

use crate::error::WireError;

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
}

impl PgConfig {
    pub fn from_dsn(dsn: &str, search_path: Option<String>) -> Result<Self, WireError> {
        let rest = dsn
            .strip_prefix("postgresql://")
            .or_else(|| dsn.strip_prefix("postgres://"))
            .ok_or_else(|| {
                WireError::InvalidDsn("DSN must start with postgresql:// or postgres://".into())
            })?;

        let (creds_and_host, db_part) = rest
            .split_once('/')
            .ok_or_else(|| WireError::InvalidDsn("DSN missing /database".into()))?;
        let database = db_part.split('?').next().unwrap_or("").trim().to_string();
        if database.is_empty() {
            return Err(WireError::InvalidDsn("DSN has empty database name".into()));
        }

        let (creds, host_port) = creds_and_host
            .rsplit_once('@')
            .ok_or_else(|| WireError::InvalidDsn("DSN missing user@host".into()))?;
        let (user, password) = match creds.split_once(':') {
            Some((u, p)) => (u.to_string(), p.to_string()),
            None => (creds.to_string(), String::new()),
        };

        let (host, port) = match host_port.rsplit_once(':') {
            Some((h, p)) => (
                h.to_string(),
                p.parse::<u16>()
                    .map_err(|_| WireError::InvalidDsn(format!("invalid port: {p}")))?,
            ),
            None => (host_port.to_string(), 5432),
        };

        Ok(Self {
            host,
            port,
            user,
            password,
            database,
            search_path,
            pool_mode: PoolMode::Direct,
            prepared_statements: true,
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

    pub fn addr(&self) -> String {
        format!("{}:{}", self.host, self.port)
    }
}

#[cfg(test)]
mod tests {
    use super::PgConfig;

    #[test]
    #[ignore = "F20: percent-decoding not yet implemented"]
    fn percent_encoded_credentials_are_decoded() {
        let cfg = PgConfig::from_dsn(
            "postgresql://app%2Duser:p%40ss%3Aword@db.internal:5432/app",
            None,
        )
        .expect("valid DSN");
        assert_eq!(cfg.user, "app-user");
        assert_eq!(cfg.password, "p@ss:word");
    }

    #[test]
    #[ignore = "F3: unsupported DSN query params are currently discarded"]
    fn unsupported_query_parameters_are_not_silently_dropped() {
        let res = PgConfig::from_dsn(
            "postgresql://app:secret@db.internal/app?sslmode=require",
            None,
        );
        assert!(
            res.is_err(),
            "sslmode=require was accepted although the connection will be unencrypted"
        );
    }

    #[test]
    #[ignore = "F20: bracketed IPv6 host without port splits inside address"]
    fn bracketed_ipv6_host_without_port_uses_default_port() {
        let cfg = PgConfig::from_dsn("postgresql://app@[::1]/app", None).expect("valid DSN");
        assert_eq!(cfg.port, 5432);
        assert_eq!(cfg.addr(), "[::1]:5432");
    }
}
