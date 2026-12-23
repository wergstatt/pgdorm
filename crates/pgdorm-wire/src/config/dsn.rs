//! PostgreSQL DSN parser (`postgresql://user:pass@host1:port1,host2:port2/db[?params]`).

use std::time::Duration;

use super::{
    parse_single_host_port, percent_decode, ChannelBindingMode, LoadBalanceHosts, PgConfig, PgHost,
    PoolMode, SslMode, SslNegotiation, SslRootCert, TargetSessionAttrs, DEFAULT_ACQUIRE_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT, DEFAULT_KEEPALIVES_COUNT, DEFAULT_KEEPALIVES_IDLE,
    DEFAULT_KEEPALIVES_INTERVAL,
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
    load_balance_hosts: LoadBalanceHosts,
    keepalives: bool,
    keepalives_idle: Option<Duration>,
    keepalives_interval: Option<Duration>,
    keepalives_count: Option<u32>,
    tcp_user_timeout: Option<Duration>,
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
            load_balance_hosts: LoadBalanceHosts::Disable,
            keepalives: true,
            keepalives_idle: Some(DEFAULT_KEEPALIVES_IDLE),
            keepalives_interval: Some(DEFAULT_KEEPALIVES_INTERVAL),
            keepalives_count: Some(DEFAULT_KEEPALIVES_COUNT),
            tcp_user_timeout: None,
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

fn parse_opt_secs(key: &str, val: &str) -> Result<Option<Duration>, WireError> {
    let secs = val.parse::<u64>().map_err(|_| {
        WireError::InvalidDsn(format!(
            "invalid {key} value: {val:?} (expected non-negative integer seconds)"
        ))
    })?;
    Ok((secs > 0).then(|| Duration::from_secs(secs)))
}

fn parse_keepalive_param(
    parsed: &mut ParsedQueryParams,
    key: &str,
    val: &str,
) -> Result<bool, WireError> {
    match key {
        "keepalives" => {
            parsed.keepalives = match val {
                "1" => true,
                "0" => false,
                _ => {
                    return Err(WireError::InvalidDsn(format!(
                        "invalid keepalives value: {val:?} (expected '0' or '1')"
                    )));
                }
            };
            Ok(true)
        }
        "keepalives_idle" => {
            parsed.keepalives_idle = parse_opt_secs("keepalives_idle", val)?;
            Ok(true)
        }
        "keepalives_interval" => {
            parsed.keepalives_interval = parse_opt_secs("keepalives_interval", val)?;
            Ok(true)
        }
        "keepalives_count" => {
            let cnt = val.parse::<u32>().map_err(|_| {
                WireError::InvalidDsn(format!(
                    "invalid keepalives_count value: {val:?} (expected non-negative integer)"
                ))
            })?;
            parsed.keepalives_count = (cnt > 0).then_some(cnt);
            Ok(true)
        }
        "tcp_user_timeout" => {
            let ms = val.parse::<u64>().map_err(|_| {
                WireError::InvalidDsn(format!(
                    "invalid tcp_user_timeout value: {val:?} (expected non-negative integer milliseconds)"
                ))
            })?;
            parsed.tcp_user_timeout = (ms > 0).then(|| Duration::from_millis(ms));
            Ok(true)
        }
        _ => Ok(false),
    }
}

fn parse_compat_param(key: &str, val: &str) -> Result<bool, WireError> {
    match key {
        "gssencmode" => match val {
            "disable" => Ok(true),
            "require" => Err(WireError::InvalidDsn(
                "gssencmode=require is not supported (pgdorm does not implement GSSAPI encryption; use TLS via sslmode=require or sslmode=verify-full)".into(),
            )),
            _ => Err(WireError::InvalidDsn(format!(
                "unsupported gssencmode value: {val:?} (only 'disable' is supported; pgdorm uses TLS instead of GSSAPI)"
            ))),
        },
        "sslcompression" => match val {
            "0" => Ok(true),
            _ => Err(WireError::InvalidDsn(format!(
                "unsupported sslcompression value: {val:?} (only '0' is supported)"
            ))),
        },
        "krbsrvname" => Err(WireError::InvalidDsn(
            "krbsrvname is not supported (pgdorm does not implement Kerberos/GSSAPI authentication; use SCRAM-SHA-256 or TLS client certificates)".into(),
        )),
        "pgbouncer" => Err(WireError::InvalidDsn(
            "pgbouncer DSN query parameter is not supported; pass pool_mode=PoolMode.TRANSACTION to Pool.connect(...) instead".into(),
        )),
        k if k.starts_with("oauth_") => Err(WireError::InvalidDsn(format!(
            "{k} DSN query parameter is not supported; pass oauth_token=... via PoolConfig(...) to Pool.connect(...) instead"
        ))),
        _ => Ok(false),
    }
}

fn apply_query_param(
    parsed: &mut ParsedQueryParams,
    key: &str,
    val: String,
) -> Result<(), WireError> {
    if parse_keepalive_param(parsed, key, &val)? || parse_compat_param(key, &val)? {
        return Ok(());
    }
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
                "primary" => TargetSessionAttrs::Primary,
                "standby" => TargetSessionAttrs::Standby,
                "prefer-standby" => TargetSessionAttrs::PreferStandby,
                _ => {
                    return Err(WireError::InvalidDsn(format!(
                        "unknown target_session_attrs value: {val:?}"
                    )));
                }
            };
        }
        "load_balance_hosts" => {
            parsed.load_balance_hosts = match val.as_str() {
                "disable" => LoadBalanceHosts::Disable,
                "random" => LoadBalanceHosts::Random,
                _ => {
                    return Err(WireError::InvalidDsn(format!(
                        "unknown load_balance_hosts value: {val:?} (expected 'disable' or 'random')"
                    )));
                }
            };
        }
        "application_name" => parsed.application_name = Some(val),
        "options" if !val.is_empty() => parsed.options = Some(val),
        "options" => {}
        "connect_timeout" => {
            parsed.connect_timeout = parse_opt_secs("connect_timeout", &val)?;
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
        if db_raw.contains('/') && db_raw.contains('@') {
            return Err(WireError::InvalidDsn(
                "invalid DSN authority/path: if your username or password contains '/' or '@', \
                 percent-encode it as '%2F' or '%40'"
                    .into(),
            ));
        }
        let qp = match query_opt {
            Some(q) => parse_query_params(q)?,
            None => ParsedQueryParams::default(),
        };
        let database = percent_decode(db_raw.trim())?;
        if database.is_empty() {
            return Err(WireError::InvalidDsn("DSN has empty database name".into()));
        }

        let (creds, host_part) = creds_and_host.rsplit_once('@').ok_or_else(|| {
            if db_raw.contains('@') {
                WireError::InvalidDsn(
                    "DSN missing user@host (if your username or password contains '/', \
                     percent-encode it as '%2F')"
                        .into(),
                )
            } else {
                WireError::InvalidDsn("DSN missing user@host".into())
            }
        })?;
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
            oauth_token: None,
            oauth_token_provider: None,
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
            load_balance_hosts: qp.load_balance_hosts,
            keepalives: qp.keepalives,
            keepalives_idle: qp.keepalives_idle,
            keepalives_interval: qp.keepalives_interval,
            keepalives_count: qp.keepalives_count,
            tcp_user_timeout: qp.tcp_user_timeout,
            pool_mode: PoolMode::Direct,
            prepared_statements: true,
            prepare_threshold: 1,
            stmt_cache_capacity: super::DEFAULT_STMT_CACHE_CAPACITY,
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
