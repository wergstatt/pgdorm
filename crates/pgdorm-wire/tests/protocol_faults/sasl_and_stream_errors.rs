//! Protocol-fault tests for SCRAM-SHA-256 exchanges, channel binding guards, SASL state errors,
//! OAUTHBEARER error-detail merging, and streaming `ErrorResponse` query metadata attribution.

use std::sync::Arc;
use std::time::Duration;

use pgdorm_wire::{ChannelBindingMode, PgConfig, PgConn, PgPool, WireError};
use sha2::{Digest, Sha256};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

use crate::harness::*;

fn b64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let a = chunk[0];
        let b = chunk.get(1).copied().unwrap_or(0);
        let c = chunk.get(2).copied().unwrap_or(0);
        out.push(TABLE[(a >> 2) as usize] as char);
        out.push(TABLE[(((a & 0x03) << 4) | (b >> 4)) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[(((b & 0x0f) << 2) | (c >> 6)) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(c & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

fn hmac_sha256(key: &[u8], msg: &[u8]) -> [u8; 32] {
    let mut block = [0u8; 64];
    if key.len() > 64 {
        let hashed = Sha256::digest(key);
        block[..32].copy_from_slice(&hashed);
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0u8; 64];
    let mut opad = [0u8; 64];
    for i in 0..64 {
        ipad[i] = block[i] ^ 0x36;
        opad[i] = block[i] ^ 0x5c;
    }
    let mut inner = Sha256::new();
    inner.update(ipad);
    inner.update(msg);
    let inner_digest = inner.finalize();

    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(inner_digest);
    let mut out = [0u8; 32];
    out.copy_from_slice(&outer.finalize());
    out
}

fn pbkdf2_hmac_sha256(password: &[u8], salt: &[u8], iterations: u32) -> [u8; 32] {
    let mut first_msg = Vec::with_capacity(salt.len() + 4);
    first_msg.extend_from_slice(salt);
    first_msg.extend_from_slice(&1u32.to_be_bytes());
    let mut u = hmac_sha256(password, &first_msg);
    let mut out = u;
    for _ in 1..iterations {
        u = hmac_sha256(password, &u);
        for (dst, src) in out.iter_mut().zip(u.iter()) {
            *dst ^= *src;
        }
    }
    out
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

fn error_frame_rich(
    sqlstate: &str,
    message: &str,
    detail: Option<&str>,
    position: Option<u32>,
) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.push(b'S');
    payload.extend_from_slice(b"ERROR\0");
    payload.push(b'C');
    payload.extend_from_slice(sqlstate.as_bytes());
    payload.push(0);
    payload.push(b'M');
    payload.extend_from_slice(message.as_bytes());
    payload.push(0);
    if let Some(d) = detail {
        payload.push(b'D');
        payload.extend_from_slice(d.as_bytes());
        payload.push(0);
    }
    if let Some(pos) = position {
        payload.push(b'P');
        payload.extend_from_slice(pos.to_string().as_bytes());
        payload.push(0);
    }
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'E', &payload);
    out
}

async fn read_sasl_msg(s: &mut TcpStream) -> Vec<u8> {
    let mut hdr = [0u8; 5];
    s.read_exact(&mut hdr).await.unwrap();
    assert_eq!(hdr[0], b'p');
    let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
    let mut body = vec![0u8; len - 4];
    s.read_exact(&mut body).await.unwrap();
    body
}

#[test]
fn scram_full_handshake_with_password_provider_and_disabled_channel_binding() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let password = "dorm-scram-password";
        let salt = b"pgdorm-salt-1234";
        let iterations = 4096u32;

        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            s.write_all(&sasl_offer(&[
                "SCRAM-SHA-256-PLUS",
                "SCRAM-SHA-256",
                "EXTERNAL",
            ]))
            .await
            .unwrap();

            let init = read_sasl_msg(&mut s).await;
            let nul_pos = init.iter().position(|&b| b == 0).unwrap();
            assert_eq!(&init[..nul_pos], b"SCRAM-SHA-256");
            let msg_len = i32::from_be_bytes([
                init[nul_pos + 1],
                init[nul_pos + 2],
                init[nul_pos + 3],
                init[nul_pos + 4],
            ]) as usize;
            let client_first = std::str::from_utf8(&init[nul_pos + 5..nul_pos + 5 + msg_len])
                .unwrap()
                .to_owned();
            // ChannelBindingMode::Disable sends RFC 5802 `n,,` GS2 header.
            let client_first_bare = client_first.strip_prefix("n,,").unwrap();
            let client_nonce = client_first_bare
                .split(',')
                .find_map(|part| part.strip_prefix("r="))
                .unwrap();

            let combined_nonce = format!("{client_nonce}ServerNonce42");
            let server_first = format!("r={combined_nonce},s={},i={iterations}", b64_encode(salt));
            s.write_all(&sasl_continue(server_first.as_bytes()))
                .await
                .unwrap();

            let client_final_bytes = read_sasl_msg(&mut s).await;
            let client_final = std::str::from_utf8(&client_final_bytes).unwrap();
            let (client_final_without_proof, _proof) = client_final.rsplit_once(",p=").unwrap();
            assert!(client_final_without_proof.contains(&format!("r={combined_nonce}")));

            let auth_message =
                format!("{client_first_bare},{server_first},{client_final_without_proof}");
            let salted = pbkdf2_hmac_sha256(password.as_bytes(), salt, iterations);
            let server_key = hmac_sha256(&salted, b"Server Key");
            let server_sig = hmac_sha256(&server_key, auth_message.as_bytes());
            let server_final = format!("v={}", b64_encode(&server_sig));
            s.write_all(&sasl_final(server_final.as_bytes()))
                .await
                .unwrap();

            write_handshake(&mut s, "19.0").await;
        });

        let mut cfg = PgConfig::from_dsn(
            &format!("postgresql://u@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        cfg.channel_binding = ChannelBindingMode::Disable;
        cfg = cfg.with_password_provider(Some(Arc::new(move || {
            Box::pin(async move { Ok(password.to_owned()) })
        })));

        let conn = PgConn::connect(&cfg).await.unwrap();
        assert!(conn.is_idle());
        srv.await.unwrap();
    });
}

#[test]
fn sasl_channel_binding_guards_missing_mechanism_unexpected_steps_and_oauth_detail_merge() {
    block_on(async {
        // 1. ChannelBindingMode::Require without TLS, and missing SCRAM-SHA-256 under Prefer/Disable.
        for (mode, mechs, expected_substr) in [
            (
                ChannelBindingMode::Require,
                &["SCRAM-SHA-256-PLUS", "SCRAM-SHA-256"][..],
                "channel_binding=require cannot be satisfied without TLS",
            ),
            (
                ChannelBindingMode::Prefer,
                &["EXTERNAL"][..],
                "server does not offer SCRAM-SHA-256",
            ),
            (
                ChannelBindingMode::Disable,
                &["EXTERNAL"][..],
                "server does not offer SCRAM-SHA-256",
            ),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let offered: Vec<&'static str> = mechs.to_vec();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                s.write_all(&sasl_offer(&offered)).await.unwrap();
                let mut buf = [0u8; 1];
                let _ = tokio::time::timeout(Duration::from_millis(200), s.read(&mut buf)).await;
            });
            let mut cfg = PgConfig::from_dsn(
                &format!("postgresql://u:secret@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap();
            cfg.channel_binding = mode;
            let err = PgConn::connect(&cfg).await.err().unwrap();
            assert!(
                matches!(err, WireError::Protocol(ref m) if m.contains(expected_substr)),
                "mode={mode:?} unexpected err={err:?}"
            );
            srv.await.unwrap();
        }

        // 2. Unexpected AuthenticationSaslContinue / AuthenticationSaslFinal before AuthenticationSasl.
        for (frame, expected_substr) in [
            (sasl_continue(b"r=bogus"), "unexpected SASL continue"),
            (sasl_final(b"v=bogus"), "unexpected SASL final"),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                let _ = read_startup(&mut s).await;
                s.write_all(&frame).await.unwrap();
            });
            let cfg = PgConfig::from_dsn(
                &format!("postgresql://u:secret@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap();
            let err = PgConn::connect(&cfg).await.err().unwrap();
            assert!(
                matches!(err, WireError::Protocol(ref m) if m.contains(expected_substr)),
                "unexpected err={err:?}"
            );
            srv.await.unwrap();
        }

        // 3. OAUTHBEARER error discovery payload appends to existing non-empty ErrorResponse detail.
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let discovery = r#"{"status":"invalid_token"}"#;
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
            s.write_all(&error_frame_rich(
                "28000",
                "OAuth bearer auth failed",
                Some("token expired"),
                None,
            ))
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
            matches!(
                err,
                WireError::Postgres(ref pg)
                    if pg.sqlstate == "28000"
                        && pg.detail.as_deref() == Some(r#"token expired; {"status":"invalid_token"}"#)
            ),
            "unexpected err={err:?}"
        );
        srv.await.unwrap();
    });
}

#[test]
fn stream_error_response_attaches_op_tag_sql_and_caret_snippet_only_for_user_query() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: Direct user stream (no preamble) -> ErrorResponse with position=8.
            let _w1 = read_wave_sqls(&mut s).await;
            let mut r1 = Vec::new();
            r1.extend_from_slice(&error_frame_rich(
                "42703",
                "column \"bad_col\" does not exist",
                None,
                Some(8),
            ));
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Stream with preamble (BEGIN + SET LOCAL statement_timeout) -> preamble fails.
            let _w2 = read_wave_sqls(&mut s).await;
            let mut r2 = Vec::new();
            r2.extend_from_slice(&error_frame_rich(
                "25006",
                "cannot execute BEGIN in a read-only transaction",
                None,
                None,
            ));
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: Stream with preamble -> preamble succeeds, user stream query fails.
            let _w3 = read_wave_sqls(&mut s).await;
            let mut r3 = Vec::new();
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "SET");
            r3.extend_from_slice(&error_frame_rich("22012", "division by zero", None, None));
            r3.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r3).await.unwrap();

            // Implicit tx ROLLBACK after wave 3 error.
            let rb = read_wave_sqls(&mut s).await;
            assert_eq!(rb, vec!["ROLLBACK"]);
            let mut rrb = Vec::new();
            rrb.extend_from_slice(&command_complete_frame("ROLLBACK"));
            rrb.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rrb).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        // 1. Direct stream error carries op_tag, sql, position, and rendered caret snippet.
        let mut q1 = simple_select_query("SELECT bad_col FROM invoice");
        q1.op_tag = Some("billing.export".into());
        let mut s1 = pool.open_stream_with_traces(&q1, 10, &[]).await.unwrap();
        let err1 = s1.next_batch().await.err().unwrap();
        let msg1 = err1.to_string();
        assert!(
            matches!(
                err1,
                WireError::Postgres(ref pg)
                    if pg.sqlstate == "42703"
                        && pg.op_tag.as_deref() == Some("billing.export")
                        && pg.sql.as_deref() == Some("SELECT bad_col FROM invoice")
                        && pg.position == Some(8)
            ),
            "unexpected err1={err1:?}"
        );
        assert!(msg1.contains("(op:billing.export)"), "{msg1}");
        assert!(msg1.contains("at line 1, column 8:"), "{msg1}");
        assert!(msg1.contains("       ^"), "{msg1}");

        // 2. Preamble error does NOT mis-attribute the user query's op_tag or SQL.
        let mut q2 = simple_select_query("SELECT 1 / 0");
        q2.op_tag = Some("billing.export".into());
        q2.statement_timeout_ms = Some(500);
        let mut s2 = pool.open_stream_with_traces(&q2, 10, &[]).await.unwrap();
        let err2 = s2.next_batch().await.err().unwrap();
        assert!(
            matches!(
                err2,
                WireError::Postgres(ref pg)
                    if pg.sqlstate == "25006" && pg.op_tag.is_none() && pg.sql.is_none()
            ),
            "preamble error mis-attributed: {err2:?}"
        );

        // 3. After preamble commands succeed, user query error DOES attach op_tag and SQL.
        let mut s3 = pool.open_stream_with_traces(&q2, 10, &[]).await.unwrap();
        let err3 = s3.next_batch().await.err().unwrap();
        assert!(
            matches!(
                err3,
                WireError::Postgres(ref pg)
                    if pg.sqlstate == "22012"
                        && pg.op_tag.as_deref() == Some("billing.export")
                        && pg.sql.as_deref() == Some("SELECT 1 / 0")
            ),
            "user stream error missing metadata: {err3:?}"
        );

        srv.await.unwrap();
    });
}
