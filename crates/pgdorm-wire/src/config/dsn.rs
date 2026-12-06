//! PostgreSQL DSN parser (`postgresql://user:pass@host1:port1,host2:port2/db[?params]`).

use std::time::Duration;

use super::{
    parse_single_host_port, percent_decode, ChannelBindingMode, PgConfig, PgHost, PoolMode,
    SslMode, SslNegotiation, SslRootCert, TargetSessionAttrs, DEFAULT_ACQUIRE_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
};
use crate::error::WireError;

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
            sslrootcert: SslRootCert::Default,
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

fn parse_sslmode(val: &str) -> Result<SslMode, WireError> {
    match val {
        "disable" => Ok(SslMode::Disable),
        "allow" => Ok(SslMode::Allow),
        "prefer" => Ok(SslMode::Prefer),
        "require" => Ok(SslMode::Require),
        "verify-ca" => Ok(SslMode::VerifyCa),
        "verify-full" => Ok(SslMode::VerifyFull),
        _ => Err(WireError::InvalidDsn(format!(
            "unknown sslmode value: {val:?}"
        ))),
    }
}

fn require_non_empty(val: String, msg: &str) -> Result<String, WireError> {
    if val.is_empty() {
        Err(WireError::InvalidDsn(msg.into()))
    } else {
        Ok(val)
    }
}

fn apply_query_param(
    parsed: &mut ParsedQueryParams,
    key: &str,
    val: String,
) -> Result<(), WireError> {
    match key {
        "sslmode" => parsed.sslmode = parse_sslmode(&val)?,
        "sslrootcert" => {
            let v =
                require_non_empty(val, "sslrootcert must be 'system' or a non-empty file path")?;
            parsed.sslrootcert = if v == "system" {
                SslRootCert::System
            } else {
                SslRootCert::File(v)
            };
        }
        "sslcert" => {
            parsed.sslcert = Some(require_non_empty(
                val,
                "sslcert must be a non-empty file path",
            )?)
        }
        "sslkey" => {
            parsed.sslkey = Some(require_non_empty(
                val,
                "sslkey must be a non-empty file path",
            )?)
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
        "application_name" => parsed.application_name = Some(val),
        "options" if !val.is_empty() => parsed.options = Some(val),
        "options" => {}
        "connect_timeout" => {
            let secs = val.parse::<u64>().map_err(|_| {
                WireError::InvalidDsn(format!(
                    "invalid connect_timeout value: {val:?} (expected non-negative integer seconds)"
                ))
            })?;
            parsed.connect_timeout = (secs > 0).then(|| Duration::from_secs(secs));
        }
        "host" => {
            parsed.host_override = Some(require_non_empty(
                val,
                "DSN host query parameter must be non-empty",
            )?);
        }
        "port" => {
            parsed.port_override = Some(
                val.parse::<u16>()
                    .map_err(|_| WireError::InvalidDsn(format!("invalid port: {val}")))?,
            );
        }
        _ => {
            return Err(WireError::InvalidDsn(format!(
                "unsupported DSN query parameter: {key:?}"
            )))
        }
    }
    Ok(())
}

fn validate_query_params(parsed: &ParsedQueryParams) -> Result<(), WireError> {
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
    Ok(())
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
        apply_query_param(&mut parsed, &key, val)?;
    }
    validate_query_params(&parsed)?;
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
        let raw_hosts = qp.host_override.as_deref().unwrap_or(host_part);
        if raw_hosts.is_empty() {
            return Err(WireError::InvalidDsn(
                "DSN missing host (provide host in authority or ?host=/socket/dir)".into(),
            ));
        }
        let hosts: Vec<PgHost> = raw_hosts
            .split(',')
            .map(|part| parse_single_host_port(part.trim(), default_port))
            .collect::<Result<Vec<_>, _>>()?;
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
            search_path_schemas: Vec::new(),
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
}
