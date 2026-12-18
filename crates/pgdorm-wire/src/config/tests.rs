use std::time::Duration;

use super::{
    ChannelBindingMode, LoadBalanceHosts, PgConfig, PgHost, SslMode, SslNegotiation, SslRootCert,
    TargetSessionAttrs, DEFAULT_CONNECT_TIMEOUT, DEFAULT_KEEPALIVES_COUNT, DEFAULT_KEEPALIVES_IDLE,
    DEFAULT_KEEPALIVES_INTERVAL,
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

    // Trailing slash normalization & Linux abstract Unix socket prefixes (@...)
    let unix_slash = PgConfig::from_dsn(
        "postgresql://app@/app?host=/var/run/postgresql/&port=5434",
        None,
    )
    .expect("valid unix socket DSN with trailing slash");
    assert_eq!(
        unix_slash.primary_addr(),
        "/var/run/postgresql/.s.PGSQL.5434"
    );

    let root_unix = PgConfig::from_dsn("postgresql://app@/app?host=/&port=5432", None)
        .expect("bare root unix socket");
    assert_eq!(root_unix.primary_addr(), "/.s.PGSQL.5432");

    let abs_bare = PgConfig::from_dsn("postgresql://app@/app?host=@&port=5432", None)
        .expect("bare abstract unix socket");
    assert_eq!(
        abs_bare.hosts,
        vec![PgHost::Unix {
            dir: "@".into(),
            port: 5432,
        }]
    );
    assert_eq!(abs_bare.primary_addr(), "@/.s.PGSQL.5432");

    let abs_root = PgConfig::from_dsn("postgresql://app@/app?host=@/&port=5432", None)
        .expect("root abstract unix socket");
    assert_eq!(abs_root.primary_addr(), "@/.s.PGSQL.5432");

    let abs_dir = PgConfig::from_dsn("postgresql://app@/app?host=@/tmp/pg/&port=5435", None)
        .expect("named abstract unix socket with trailing slash");
    assert_eq!(abs_dir.primary_addr(), "@/tmp/pg/.s.PGSQL.5435");

    let abs_encoded =
        PgConfig::from_dsn("postgresql://app@%40pgsock:5436/app", None).expect("percent-encoded @");
    assert_eq!(
        abs_encoded.hosts,
        vec![PgHost::Unix {
            dir: "@pgsock".into(),
            port: 5436,
        }]
    );
    assert_eq!(abs_encoded.primary_addr(), "@pgsock/.s.PGSQL.5436");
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

#[test]
fn keepalives_and_load_balance_hosts_dsn_params_and_validation() {
    let def = PgConfig::from_dsn("postgresql://app:pw@localhost/db", None).expect("default DSN");
    assert_eq!(def.load_balance_hosts, LoadBalanceHosts::Disable);
    assert!(def.keepalives);
    assert_eq!(def.keepalives_idle, Some(DEFAULT_KEEPALIVES_IDLE));
    assert_eq!(def.keepalives_interval, Some(DEFAULT_KEEPALIVES_INTERVAL));
    assert_eq!(def.keepalives_count, Some(DEFAULT_KEEPALIVES_COUNT));

    let custom = PgConfig::from_dsn(
        "postgresql://app:pw@h1:5432,h2:5432/db\
         ?load_balance_hosts=random&keepalives=1&keepalives_idle=30&keepalives_interval=5&keepalives_count=3",
        None,
    )
    .expect("custom keepalive + load_balance DSN");
    assert_eq!(custom.load_balance_hosts, LoadBalanceHosts::Random);
    assert!(custom.keepalives);
    assert_eq!(custom.keepalives_idle, Some(Duration::from_secs(30)));
    assert_eq!(custom.keepalives_interval, Some(Duration::from_secs(5)));
    assert_eq!(custom.keepalives_count, Some(3));

    let disabled = PgConfig::from_dsn(
        "postgresql://app:pw@localhost/db\
         ?load_balance_hosts=disable&keepalives=0&keepalives_idle=0&keepalives_interval=0&keepalives_count=0",
        None,
    )
    .expect("disabled keepalive DSN");
    assert_eq!(disabled.load_balance_hosts, LoadBalanceHosts::Disable);
    assert!(!disabled.keepalives);
    assert_eq!(disabled.keepalives_idle, None);
    assert_eq!(disabled.keepalives_interval, None);
    assert_eq!(disabled.keepalives_count, None);

    let built = def
        .with_load_balance_hosts(LoadBalanceHosts::Random)
        .with_keepalives(false)
        .with_keepalives_idle(Some(Duration::from_secs(15)))
        .with_keepalives_interval(Some(Duration::from_secs(3)))
        .with_keepalives_count(Some(2));
    assert_eq!(built.load_balance_hosts, LoadBalanceHosts::Random);
    assert!(!built.keepalives);
    assert!(format!("{built:?}").contains("load_balance_hosts: Random"));

    for bad in [
        "postgresql://app:pw@localhost/db?load_balance_hosts=roundrobin",
        "postgresql://app:pw@localhost/db?keepalives=2",
        "postgresql://app:pw@localhost/db?keepalives_idle=abc",
        "postgresql://app:pw@localhost/db?keepalives_interval=-1",
        "postgresql://app:pw@localhost/db?keepalives_count=xyz",
    ] {
        assert!(
            PgConfig::from_dsn(bad, None).is_err(),
            "expected DSN to be rejected: {bad}"
        );
    }
}

#[test]
fn cloud_libpq_compat_params_allowlist_and_actionable_rejections() {
    let ok = PgConfig::from_dsn(
        "postgresql://app:pw@db.cloud.internal:5432/app\
         ?sslmode=require&gssencmode=disable&sslcompression=0&tcp_user_timeout=15000\
         &keepalives=1&keepalives_idle=30&keepalives_interval=10&keepalives_count=3",
        None,
    )
    .expect("benign cloud/libpq params should parse cleanly");
    assert_eq!(ok.sslmode, SslMode::Require);
    assert!(ok.keepalives);

    let gss_req = PgConfig::from_dsn(
        "postgresql://app:pw@db.cloud.internal/app?gssencmode=require",
        None,
    )
    .expect_err("gssencmode=require must be rejected");
    assert!(gss_req.to_string().contains("GSSAPI"));

    let gss_other = PgConfig::from_dsn(
        "postgresql://app:pw@db.cloud.internal/app?gssencmode=prefer",
        None,
    )
    .expect_err("gssencmode=prefer must be rejected");
    assert!(gss_other.to_string().contains("gssencmode"));

    let ssl_comp = PgConfig::from_dsn(
        "postgresql://app:pw@db.cloud.internal/app?sslcompression=1",
        None,
    )
    .expect_err("sslcompression=1 must be rejected");
    assert!(ssl_comp.to_string().contains("sslcompression"));

    let bad_timeout = PgConfig::from_dsn(
        "postgresql://app:pw@db.cloud.internal/app?tcp_user_timeout=nope",
        None,
    )
    .expect_err("non-numeric tcp_user_timeout must be rejected");
    assert!(bad_timeout.to_string().contains("tcp_user_timeout"));

    let krb = PgConfig::from_dsn(
        "postgresql://app:pw@db.cloud.internal/app?krbsrvname=postgres",
        None,
    )
    .expect_err("krbsrvname must be rejected");
    assert!(krb.to_string().contains("Kerberos"));

    let pgbouncer = PgConfig::from_dsn(
        "postgresql://app:pw@pooler.supabase.com:6543/postgres?pgbouncer=true",
        None,
    )
    .expect_err("pgbouncer=true must fail with PoolMode.TRANSACTION hint");
    assert!(pgbouncer
        .to_string()
        .contains("pool_mode=PoolMode.TRANSACTION"));

    let oauth_param = PgConfig::from_dsn(
        "postgresql://app@db.cloud.internal/app?oauth_issuer=https://idp.example",
        None,
    )
    .expect_err("oauth_* DSN params must fail with oauth_token hint");
    assert!(oauth_param.to_string().contains("oauth_token"));

    let with_token = ok.with_oauth_token(Some("super-secret-jwt".into()));
    let dbg = format!("{with_token:?}");
    assert!(!dbg.contains("super-secret-jwt"));
    assert!(dbg.contains("oauth_token: Some(\"<redacted>\")"));
}
