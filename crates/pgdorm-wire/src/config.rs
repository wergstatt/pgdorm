//! Minimal PostgreSQL DSN parser (`postgresql://user:pass@host:port/db`).

use crate::error::WireError;

#[derive(Debug, Clone)]
pub struct PgConfig {
    pub host: String,
    pub port: u16,
    pub user: String,
    pub password: String,
    pub database: String,
    pub search_path: Option<String>,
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
        })
    }

    pub fn addr(&self) -> String {
        format!("{}:{}", self.host, self.port)
    }
}
