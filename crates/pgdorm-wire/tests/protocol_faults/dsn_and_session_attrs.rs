//! DSN parsing diagnostics, multi-host error aggregation, `tcp_user_timeout`, and
//! `target_session_attrs=primary|standby` tests.

use std::time::Duration;

use pgdorm_wire::{PgConfig, PgConn, TargetSessionAttrs};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::harness::*;

#[test]
fn dsn_diagnostics_multi_host_errors_and_primary_standby_session_attrs() {
    block_on(async {
        let slash_err =
            PgConfig::from_dsn("postgresql://u:p/w@127.0.0.1:5432/db", None).unwrap_err();
        assert!(slash_err.to_string().contains("%2F"), "{slash_err}");
        let at_slash_err =
            PgConfig::from_dsn("postgresql://u:a@b/c@127.0.0.1:5432/db", None).unwrap_err();
        assert!(at_slash_err.to_string().contains("%2F"), "{at_slash_err}");

        let tcfg = PgConfig::from_dsn(
            "postgresql://u:p@127.0.0.1:5432/db?tcp_user_timeout=2500",
            None,
        )
        .unwrap();
        assert_eq!(tcfg.tcp_user_timeout, Some(Duration::from_millis(2500)));

        let p_cfg = PgConfig::from_dsn(
            "postgresql://u:p@127.0.0.1:5432/db?target_session_attrs=primary",
            None,
        )
        .unwrap();
        assert_eq!(p_cfg.target_session_attrs, TargetSessionAttrs::Primary);
        let s_cfg = PgConfig::from_dsn(
            "postgresql://u:p@127.0.0.1:5432/db?target_session_attrs=standby",
            None,
        )
        .unwrap();
        assert_eq!(s_cfg.target_session_attrs, TargetSessionAttrs::Standby);

        let l1 = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let l2 = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let p1 = l1.local_addr().unwrap().port();
        let p2 = l2.local_addr().unwrap().port();
        drop(l1);
        drop(l2);
        let multi = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{p1},127.0.0.1:{p2}/db"),
            None,
        )
        .unwrap();
        let err = PgConn::connect(&multi).await.err().unwrap().to_string();
        assert!(err.contains(&format!("127.0.0.1:{p1}")), "{err}");
        assert!(err.contains(&format!("127.0.0.1:{p2}")), "{err}");

        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            for reply in ["on", "off"] {
                let mut s = accept_and_handshake(&tcp).await;
                let (tag, body) = read_pg_msg(&mut s).await.unwrap();
                assert_eq!(tag, b'Q');
                assert!(String::from_utf8_lossy(&body).contains("in_hot_standby"));
                let mut r = Vec::new();
                r.extend_from_slice(&row_desc_single("in_hot_standby", 25, 0));
                r.extend_from_slice(&data_row_single_text(reply));
                r.extend_from_slice(&command_complete_frame("SHOW"));
                r.extend_from_slice(&ready_frame(b'I'));
                s.write_all(&r).await.unwrap();
                let _ = read_pg_msg(&mut s).await;
            }
        });
        let standby_dsn = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?target_session_attrs=standby"),
            None,
        )
        .unwrap();
        assert!(PgConn::connect(&standby_dsn).await.is_ok());
        let primary_dsn = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?target_session_attrs=primary"),
            None,
        )
        .unwrap();
        assert!(PgConn::connect(&primary_dsn).await.is_ok());
        srv.await.unwrap();
    });
}
