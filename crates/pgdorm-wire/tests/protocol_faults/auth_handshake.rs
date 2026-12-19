//! Authentication, handshake version gating, multi-host routing, and SASL tests.

use std::sync::Arc;
use std::time::Duration;

use pgdorm_wire::{PgConfig, PgConn, TargetSessionAttrs, WireError};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

use crate::harness::*;

#[test]
fn handshake_auth_failure_and_pg17_version_rejection() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            s.write_all(&error_frame("28P01", "password authentication failed"))
                .await
                .unwrap();
        });
        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let err = PgConn::connect(&cfg).await.err().unwrap();
        assert!(matches!(err, WireError::Postgres(ref pg) if pg.sqlstate == "28P01"));
        srv.await.unwrap();

        let listener17 = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port17 = listener17.local_addr().unwrap().port();
        let srv17 = tokio::spawn(async move {
            let (mut s, _) = listener17.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "17.4").await;
        });
        let cfg17 =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port17}/db"), None).unwrap();
        let err17 = PgConn::connect(&cfg17).await.err().unwrap();
        assert!(matches!(err17, WireError::Ir(_)));
        let err17_msg = err17.to_string();
        assert!(err17_msg.contains("PostgreSQL 17.4"), "{err17_msg}");
        assert!(err17_msg.contains("postgres:19-alpine"), "{err17_msg}");
        srv17.await.unwrap();
    });
}

#[test]
fn multi_host_target_session_attrs_skips_readonly_standby() {
    block_on(async {
        let ro_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let rw_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let ro_port = ro_listener.local_addr().unwrap().port();
        let rw_port = rw_listener.local_addr().unwrap().port();

        let spawn_node = |listener: TcpListener, ro_val: &'static str| {
            tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                write_handshake(&mut s, "18.1").await;
                let _ = read_until_sync(&mut s).await;
                let mut resp = Vec::new();
                resp.extend_from_slice(&data_row_single_text(ro_val));
                resp.extend_from_slice(&command_complete_frame("SHOW"));
                resp.extend_from_slice(&ready_frame(b'I'));
                s.write_all(&resp).await.unwrap();
            })
        };

        let h1 = spawn_node(ro_listener, "on");
        let h2 = spawn_node(rw_listener, "off");

        let mut cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{ro_port},127.0.0.1:{rw_port}/db"),
            None,
        )
        .unwrap();
        cfg.target_session_attrs = TargetSessionAttrs::ReadWrite;

        let conn = PgConn::connect(&cfg).await.unwrap();
        assert!(conn.is_idle());
        h1.await.unwrap();
        h2.await.unwrap();
    });
}

#[test]
fn unsupported_auth_methods_fail_fast_without_deadlock() {
    block_on(async {
        for (auth_code, extra, expected_label) in [
            (2i32, &[][..], "KerberosV5"),
            (6i32, &[][..], "SCM credential"),
            (7i32, &[][..], "GSSAPI"),
            (8i32, b"gss-token".as_slice(), "GSSAPI continue"),
            (9i32, &[][..], "SSPI"),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let extra_owned = extra.to_vec();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                let mut payload = auth_code.to_be_bytes().to_vec();
                payload.extend_from_slice(&extra_owned);
                let mut frame = Vec::new();
                put_msg(&mut frame, b'R', &payload);
                s.write_all(&frame).await.unwrap();
                // Keep socket open briefly to prove client fails fast instead of hanging until EOF.
                let mut buf = [0u8; 1];
                let _ = tokio::time::timeout(Duration::from_secs(2), s.read(&mut buf)).await;
            });

            let cfg = PgConfig::from_dsn(
                &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap();
            let res = tokio::time::timeout(Duration::from_secs(1), PgConn::connect(&cfg))
                .await
                .unwrap();
            let err = res.err().unwrap();
            assert!(
                matches!(err, WireError::Protocol(ref msg) if msg.contains(expected_label) && msg.contains("SCRAM-SHA-256")),
                "unexpected error for auth code {auth_code}: {err:?}"
            );
            srv.await.unwrap();
        }
    });
}

#[cfg(all(unix, not(any(target_os = "linux", target_os = "android"))))]
#[test]
fn abstract_unix_socket_fails_fast_on_non_linux() {
    block_on(async {
        let cfg = PgConfig::from_dsn("postgresql://app@/db?host=@/tmp/pg&port=5432", None).unwrap();
        let err = PgConn::connect(&cfg).await.err().unwrap();
        assert!(
            matches!(err, WireError::Protocol(ref m) if m.contains("only supported on Linux")),
            "unexpected error: {err:?}"
        );
    });
}

#[test]
fn scram_rejects_auth_ok_and_ready_for_query_without_sasl_final() {
    block_on(async {
        for send_auth_ok in [true, false] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;

                // Offer SCRAM-SHA-256
                let mut sasl_init = 10i32.to_be_bytes().to_vec();
                sasl_init.extend_from_slice(b"SCRAM-SHA-256\0\0");
                let mut frame = Vec::new();
                put_msg(&mut frame, b'R', &sasl_init);
                s.write_all(&frame).await.unwrap();

                // Read client SASLInitialResponse ('p')
                let mut hdr = [0u8; 5];
                s.read_exact(&mut hdr).await.unwrap();
                assert_eq!(hdr[0], b'p');
                let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                let mut body = vec![0u8; len - 4];
                s.read_exact(&mut body).await.unwrap();

                // Skip AuthenticationSaslFinal and send AuthenticationOk or ReadyForQuery directly!
                let mut reply = Vec::new();
                if send_auth_ok {
                    reply.extend_from_slice(&auth_ok_frame());
                }
                reply.extend_from_slice(&param_status_frame("server_version", "19.0"));
                reply.extend_from_slice(&ready_frame(b'I'));
                s.write_all(&reply).await.unwrap();
            });

            let cfg = PgConfig::from_dsn(
                &format!("postgresql://u:secret@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap();
            let err = PgConn::connect(&cfg).await.err().unwrap();
            assert!(
                matches!(err, WireError::Protocol(ref m) if m.contains("before completing SASL")),
                "send_auth_ok={send_auth_ok}: unexpected error {err:?}"
            );
            srv.await.unwrap();
        }
    });
}

#[test]
fn oauthbearer_sasl_happy_path_provider_discovery_and_protocol_rejections() {
    block_on(async {
        // Helper to read one framed frontend message ('p')
        async fn read_sasl_msg(s: &mut TcpStream) -> Vec<u8> {
            let mut hdr = [0u8; 5];
            s.read_exact(&mut hdr).await.unwrap();
            assert_eq!(hdr[0], b'p');
            let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
            let mut body = vec![0u8; len - 4];
            s.read_exact(&mut body).await.unwrap();
            body
        }
        fn sasl_offer(mechs: &[&str]) -> Vec<u8> {
            let mut p = 10i32.to_be_bytes().to_vec();
            for m in mechs {
                p.extend_from_slice(m.as_bytes());
                p.push(0);
            }
            p.push(0);
            let mut out = Vec::new();
            put_msg(&mut out, b'R', &p);
            out
        }
        fn sasl_continue(data: &[u8]) -> Vec<u8> {
            let mut p = 11i32.to_be_bytes().to_vec();
            p.extend_from_slice(data);
            let mut out = Vec::new();
            put_msg(&mut out, b'R', &p);
            out
        }
        fn sasl_final(data: &[u8]) -> Vec<u8> {
            let mut p = 12i32.to_be_bytes().to_vec();
            p.extend_from_slice(data);
            let mut out = Vec::new();
            put_msg(&mut out, b'R', &p);
            out
        }

        // 1. Happy path with static token + dynamic async provider
        for use_provider in [false, true] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let expected_tok = if use_provider {
                "dyn.jwt.token"
            } else {
                "static.jwt.token"
            };
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                s.write_all(&sasl_offer(&["SCRAM-SHA-256", "OAUTHBEARER"]))
                    .await
                    .unwrap();
                let init = read_sasl_msg(&mut s).await;
                let expected_payload = format!("n,,\x01auth=Bearer {expected_tok}\x01\x01");
                let mut expected_body = b"OAUTHBEARER\0".to_vec();
                expected_body.extend_from_slice(&(expected_payload.len() as i32).to_be_bytes());
                expected_body.extend_from_slice(expected_payload.as_bytes());
                assert_eq!(init, expected_body);
                write_handshake(&mut s, "19.0").await;
            });
            let mut cfg = PgConfig::from_dsn(
                &format!("postgresql://u@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap();
            if use_provider {
                cfg = cfg.with_oauth_token_provider(Some(Arc::new(|| {
                    Box::pin(async { Ok("dyn.jwt.token".to_owned()) })
                })));
            } else {
                cfg = cfg.with_oauth_token(Some("static.jwt.token".to_owned()));
            }
            let conn = PgConn::connect(&cfg).await.unwrap();
            assert!(conn.is_idle());
            srv.await.unwrap();
        }

        // 2. Error challenge preserves discovery JSON payload after sending single \x01 ack
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let discovery = r#"{"status":"invalid_token","scope":"pg:read"}"#;
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            s.write_all(&sasl_offer(&["OAUTHBEARER"])).await.unwrap();
            let _ = read_sasl_msg(&mut s).await;
            s.write_all(&sasl_continue(discovery.as_bytes()))
                .await
                .unwrap();
            let ack = read_sasl_msg(&mut s).await;
            assert_eq!(ack, b"\x01");
            s.write_all(&error_frame("28000", "OAuth bearer auth failed"))
                .await
                .unwrap();
        });
        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap()
        .with_oauth_token(Some("expired.jwt".to_owned()));
        let err = PgConn::connect(&cfg).await.err().unwrap();
        assert!(
            matches!(err, WireError::Postgres(ref pg) if pg.sqlstate == "28000" && pg.detail.as_deref() == Some(discovery)),
            "unexpected error: {err:?}"
        );
        srv.await.unwrap();

        // 3. Reject duplicate continue, AuthOk after error ack, and AuthenticationSaslFinal
        for fault in ["dup_continue", "ok_after_ack", "sasl_final"] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                s.write_all(&sasl_offer(&["OAUTHBEARER"])).await.unwrap();
                let _ = read_sasl_msg(&mut s).await;
                match fault {
                    "dup_continue" => {
                        s.write_all(&sasl_continue(b"{\"status\":\"err1\"}"))
                            .await
                            .unwrap();
                        let _ = read_sasl_msg(&mut s).await;
                        s.write_all(&sasl_continue(b"{\"status\":\"err2\"}"))
                            .await
                            .unwrap();
                    }
                    "ok_after_ack" => {
                        s.write_all(&sasl_continue(b"{\"status\":\"err1\"}"))
                            .await
                            .unwrap();
                        let _ = read_sasl_msg(&mut s).await;
                        write_handshake(&mut s, "19.0").await;
                    }
                    _ => {
                        s.write_all(&sasl_final(b"v=bogus")).await.unwrap();
                    }
                }
            });
            let cfg = PgConfig::from_dsn(
                &format!("postgresql://u@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap()
            .with_oauth_token(Some("tok".to_owned()));
            let err = PgConn::connect(&cfg).await.err().unwrap();
            assert!(
                matches!(err, WireError::Protocol(_)),
                "fault={fault}: expected Protocol error, got {err:?}"
            );
            srv.await.unwrap();
        }

        // 4. Reject missing token, channel_binding=require, and malformed tokens
        for bad_case in [
            None,
            Some(""),
            Some("a b"),
            Some("a\x01b"),
            Some("a\0b"),
            Some("a\nb"),
            Some("a\rb"),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                s.write_all(&sasl_offer(&["OAUTHBEARER"])).await.unwrap();
                let mut buf = [0u8; 1];
                let _ = tokio::time::timeout(Duration::from_millis(200), s.read(&mut buf)).await;
            });
            let cfg = PgConfig::from_dsn(
                &format!("postgresql://u@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap()
            .with_oauth_token(bad_case.map(str::to_owned));
            let err = PgConn::connect(&cfg).await.err().unwrap();
            assert!(
                matches!(err, WireError::Protocol(_)),
                "{bad_case:?}: {err:?}"
            );
            srv.await.unwrap();
        }

        // ChannelBindingMode::Require rejected for OAUTHBEARER
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            s.write_all(&sasl_offer(&["OAUTHBEARER"])).await.unwrap();
            let mut buf = [0u8; 1];
            let _ = tokio::time::timeout(Duration::from_millis(200), s.read(&mut buf)).await;
        });
        let mut cb_cfg = PgConfig::from_dsn(
            &format!("postgresql://u@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap()
        .with_oauth_token(Some("tok".to_owned()));
        cb_cfg.channel_binding = pgdorm_wire::ChannelBindingMode::Require;
        let cb_err = PgConn::connect(&cb_cfg).await.err().unwrap();
        assert!(
            matches!(cb_err, WireError::Protocol(ref m) if m.contains("channel_binding=require"))
        );
        srv.await.unwrap();
    });
}
