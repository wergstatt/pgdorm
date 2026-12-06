use std::time::Duration;

use super::{
    ChannelBindingMode, PgConfig, PgHost, SslMode, SslNegotiation, SslRootCert, TargetSessionAttrs,
    DEFAULT_CONNECT_TIMEOUT,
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
    assert_eq!(cfg.sslrootcert, SslRootCert::Default);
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
