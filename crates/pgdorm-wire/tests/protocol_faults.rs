//! Deterministic loopback TCP fault-injector tests for `pgdorm-wire`.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]
//!
//! Real PostgreSQL cannot deterministically inject 1-byte TCP splits, mid-pipeline EOF,
//! async future cancellation mid-flight, or synthetic `26000`/`0A000` retry responses.
//! These tests spin up an ephemeral `tokio::net::TcpListener` on `127.0.0.1:0` strictly
//! for wire-level fault injection.

use std::future::Future;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use pgdorm_compiler::{compile_raw, CompiledQuery, ProbeTiming};
use pgdorm_ir::Value;
use pgdorm_wire::{
    FlushHooks, PgConfig, PgConn, PgPool, PoolMode, ProbeSpec, ProbedQuery, TargetSessionAttrs,
    TraceRecorder, TxOptions, WireError, WireProbeOutcome,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

fn block_on<F: Future>(f: F) -> F::Output {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
        .block_on(f)
}

fn put_msg(buf: &mut Vec<u8>, tag: u8, payload: &[u8]) {
    buf.push(tag);
    buf.extend_from_slice(&((payload.len() + 4) as i32).to_be_bytes());
    buf.extend_from_slice(payload);
}

fn auth_ok_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &0i32.to_be_bytes());
    out
}

fn param_status_frame(k: &str, v: &str) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(k.as_bytes());
    payload.push(0);
    payload.extend_from_slice(v.as_bytes());
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'S', &payload);
    out
}

fn backend_key_frame(pid: i32, key: i32) -> Vec<u8> {
    let mut payload = Vec::with_capacity(8);
    payload.extend_from_slice(&pid.to_be_bytes());
    payload.extend_from_slice(&key.to_be_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'K', &payload);
    out
}

fn ready_frame(status: u8) -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'Z', &[status]);
    out
}

fn error_frame(sqlstate: &str, message: &str) -> Vec<u8> {
    error_frame_opt_routine(sqlstate, message, None)
}

fn error_frame_with_routine(sqlstate: &str, message: &str, routine: &str) -> Vec<u8> {
    error_frame_opt_routine(sqlstate, message, Some(routine))
}

fn error_frame_opt_routine(sqlstate: &str, message: &str, routine: Option<&str>) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.push(b'S');
    payload.extend_from_slice(b"ERROR\0");
    payload.push(b'C');
    payload.extend_from_slice(sqlstate.as_bytes());
    payload.push(0);
    payload.push(b'M');
    payload.extend_from_slice(message.as_bytes());
    payload.push(0);
    if let Some(r) = routine {
        payload.push(b'R');
        payload.extend_from_slice(r.as_bytes());
        payload.push(0);
    }
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'E', &payload);
    out
}

fn row_desc_int8_text() -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(&2i16.to_be_bytes());
    payload.extend_from_slice(b"id\0");
    payload.extend_from_slice(&0i32.to_be_bytes());
    payload.extend_from_slice(&0i16.to_be_bytes());
    payload.extend_from_slice(&20i32.to_be_bytes()); // int8 oid
    payload.extend_from_slice(&8i16.to_be_bytes());
    payload.extend_from_slice(&(-1i32).to_be_bytes());
    payload.extend_from_slice(&1i16.to_be_bytes()); // binary
    payload.extend_from_slice(b"name\0");
    payload.extend_from_slice(&0i32.to_be_bytes());
    payload.extend_from_slice(&0i16.to_be_bytes());
    payload.extend_from_slice(&25i32.to_be_bytes()); // text oid
    payload.extend_from_slice(&(-1i16).to_be_bytes());
    payload.extend_from_slice(&(-1i32).to_be_bytes());
    payload.extend_from_slice(&1i16.to_be_bytes()); // binary
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &payload);
    out
}

fn data_row_int8_text(id: i64, name: &str) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(&2i16.to_be_bytes());
    payload.extend_from_slice(&8i32.to_be_bytes());
    payload.extend_from_slice(&id.to_be_bytes());
    payload.extend_from_slice(&(name.len() as i32).to_be_bytes());
    payload.extend_from_slice(name.as_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &payload);
    out
}

fn data_row_single_text(val: &str) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(&1i16.to_be_bytes());
    payload.extend_from_slice(&(val.len() as i32).to_be_bytes());
    payload.extend_from_slice(val.as_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &payload);
    out
}

fn command_complete_frame(tag: &str) -> Vec<u8> {
    let mut payload = tag.as_bytes().to_vec();
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'C', &payload);
    out
}

async fn read_startup(stream: &mut TcpStream) -> Vec<u8> {
    loop {
        let mut len_buf = [0u8; 4];
        stream.read_exact(&mut len_buf).await.unwrap();
        let len = i32::from_be_bytes(len_buf) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        // Decline PostgreSQL SSLRequest (code 80877103) like a non-TLS server so
        // default `sslmode=prefer` connections proceed cleanly with StartupMessage.
        if body == 80_877_103i32.to_be_bytes() {
            stream.write_all(b"N").await.unwrap();
            continue;
        }
        return body;
    }
}

async fn read_until_sync(stream: &mut TcpStream) -> Vec<u8> {
    let mut tags = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        tags.push(tag);
        if tag == b'S' || tag == b'Q' {
            break;
        }
    }
    tags
}

async fn write_handshake(stream: &mut TcpStream, version: &str) {
    let mut bytes = Vec::new();
    bytes.extend_from_slice(&auth_ok_frame());
    bytes.extend_from_slice(&param_status_frame("server_version", version));
    bytes.extend_from_slice(&backend_key_frame(4242, 9999));
    bytes.extend_from_slice(&ready_frame(b'I'));
    stream.write_all(&bytes).await.unwrap();
}

fn simple_select_query(sql: &str) -> CompiledQuery {
    compile_raw(sql.to_string(), vec![], vec![], true)
}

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
fn one_byte_tcp_fragmentation_reassembles_binary_rows() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            let tags = read_until_sync(&mut s).await;
            assert!(tags.contains(&b'P') && tags.contains(&b'B') && tags.contains(&b'E'));

            let mut resp = Vec::new();
            put_msg(&mut resp, b'1', &[]); // ParseComplete
            put_msg(&mut resp, b't', &0i16.to_be_bytes()); // ParameterDescription
            resp.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut resp, b'2', &[]); // BindComplete
            resp.extend_from_slice(&data_row_int8_text(7, "Jumbo"));
            resp.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut resp, b'3', &[]); // CloseComplete
            resp.extend_from_slice(&ready_frame(b'I'));

            for b in resp {
                s.write_all(&[b]).await.unwrap();
                s.flush().await.unwrap();
            }
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let q = simple_select_query("SELECT 7, 'Jumbo'");
        let res = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(res.rows.len(), 1);
        assert_eq!(res.rows[0].decode_col(0).unwrap(), Value::Int8(7));
        assert_eq!(
            res.rows[0].decode_col(1).unwrap(),
            Value::Text("Jumbo".into())
        );
        assert!(conn.is_idle());
        srv.await.unwrap();
    });
}

#[test]
fn pipelined_error_recovery_and_mid_stream_eof() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            let _ = read_until_sync(&mut s).await;
            let mut err_resp = Vec::new();
            err_resp.extend_from_slice(&error_frame("23505", "duplicate key value"));
            err_resp.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&err_resp).await.unwrap();

            let _ = read_until_sync(&mut s).await;
            s.write_all(&[b'1', 0, 0]).await.unwrap();
            drop(s);
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let q1 = simple_select_query("INSERT INTO t VALUES (1)");
        let q2 = simple_select_query("INSERT INTO t VALUES (1)");

        let err = conn
            .query_pipeline(&[q1.clone(), q2], &FlushHooks::default())
            .await
            .err()
            .unwrap();
        assert!(matches!(err, WireError::Postgres(ref pg) if pg.sqlstate == "23505"));
        assert!(conn.is_idle());

        let eof_err = conn
            .query_compiled(&q1, &FlushHooks::default())
            .await
            .err()
            .unwrap();
        assert!(matches!(eof_err, WireError::Io(_) | WireError::Protocol(_)));
        srv.await.unwrap();
    });
}

#[test]
fn stale_plan_0a000_pins_unnamed_and_retries_cleanly() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            let _ = read_until_sync(&mut s).await;
            let mut ok1 = Vec::new();
            put_msg(&mut ok1, b'1', &[]);
            put_msg(&mut ok1, b't', &0i16.to_be_bytes());
            ok1.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut ok1, b'2', &[]);
            ok1.extend_from_slice(&data_row_int8_text(1, "first"));
            ok1.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut ok1, b'3', &[]);
            ok1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&ok1).await.unwrap();

            let _ = read_until_sync(&mut s).await;
            let mut stale = Vec::new();
            stale.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "cached plan must not change result type",
                "RevalidateCachedQuery",
            ));
            stale.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&stale).await.unwrap();

            let _ = read_until_sync(&mut s).await;
            let mut ok2 = Vec::new();
            put_msg(&mut ok2, b'3', &[]); // CloseComplete for queued evicted statement
            put_msg(&mut ok2, b'1', &[]);
            put_msg(&mut ok2, b't', &0i16.to_be_bytes());
            ok2.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut ok2, b'2', &[]);
            ok2.extend_from_slice(&data_row_int8_text(2, "retried"));
            ok2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut ok2, b'3', &[]);
            ok2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&ok2).await.unwrap();
        });

        let mut cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        cfg.pool_mode = PoolMode::Transaction;
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let q = simple_select_query("SELECT id, name FROM guest");

        let r1 = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r1.rows[0].decode_col(0).unwrap(), Value::Int8(1));
        let r2 = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r2.rows[0].decode_col(0).unwrap(), Value::Int8(2));
        srv.await.unwrap();
    });
}

#[test]
fn cancelled_in_flight_future_evicts_conn_and_sends_cancel_request() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let saw_cancel = Arc::new(AtomicBool::new(false));
        let accepted = Arc::new(AtomicUsize::new(0));
        let saw_cancel_srv = Arc::clone(&saw_cancel);
        let accepted_srv = Arc::clone(&accepted);

        let srv = tokio::spawn(async move {
            while accepted_srv.load(Ordering::SeqCst) < 3 {
                let Ok((mut s, _)) = listener.accept().await else {
                    break;
                };
                accepted_srv.fetch_add(1, Ordering::SeqCst);
                let saw_cancel_c = Arc::clone(&saw_cancel_srv);
                tokio::spawn(async move {
                    let startup = read_startup(&mut s).await;
                    if startup.len() >= 12
                        && i32::from_be_bytes(startup[0..4].try_into().unwrap()) == 80877102
                    {
                        let pid = i32::from_be_bytes(startup[4..8].try_into().unwrap());
                        let key = i32::from_be_bytes(startup[8..12].try_into().unwrap());
                        if pid == 4242 && key == 9999 {
                            saw_cancel_c.store(true, Ordering::SeqCst);
                        }
                        return;
                    }
                    write_handshake(&mut s, "18.1").await;
                    let _ = read_until_sync(&mut s).await;
                    if !saw_cancel_c.load(Ordering::SeqCst) {
                        tokio::time::sleep(Duration::from_secs(5)).await;
                    } else {
                        let mut ok = Vec::new();
                        put_msg(&mut ok, b'1', &[]);
                        put_msg(&mut ok, b't', &0i16.to_be_bytes());
                        ok.extend_from_slice(&row_desc_int8_text());
                        put_msg(&mut ok, b'2', &[]);
                        ok.extend_from_slice(&data_row_int8_text(99, "fresh"));
                        ok.extend_from_slice(&command_complete_frame("SELECT 1"));
                        put_msg(&mut ok, b'3', &[]);
                        ok.extend_from_slice(&ready_frame(b'I'));
                        let _ = s.write_all(&ok).await;
                    }
                });
            }
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();
        let q = simple_select_query("SELECT 99, 'fresh'");

        let res = tokio::time::timeout(
            Duration::from_millis(30),
            pool.query_compiled_with_traces(&q, &[]),
        )
        .await;
        assert!(res.is_err());

        for _ in 0..20 {
            if saw_cancel.load(Ordering::SeqCst) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        assert!(saw_cancel.load(Ordering::SeqCst));
        assert!(pool.stats().connections_closed >= 1);

        let fresh = pool.query_compiled_with_traces(&q, &[]).await.unwrap();
        assert_eq!(fresh.rows[0].decode_col(0).unwrap(), Value::Int8(99));
        pool.close();
        let _ = tokio::time::timeout(Duration::from_millis(200), srv).await;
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
fn malformed_data_row_column_count_returns_protocol_error() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            let _ = read_until_sync(&mut s).await;
            let mut resp = Vec::new();
            put_msg(&mut resp, b'1', &[]); // ParseComplete
            put_msg(&mut resp, b't', &0i16.to_be_bytes()); // ParameterDescription
            resp.extend_from_slice(&row_desc_int8_text()); // declares 2 columns
            put_msg(&mut resp, b'2', &[]); // BindComplete
            resp.extend_from_slice(&data_row_single_text("only-one")); // sends 1 column
            resp.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut resp, b'3', &[]); // CloseComplete
            resp.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let q = simple_select_query("SELECT 7, 'Jumbo'");
        let err = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .err()
            .unwrap();
        assert!(matches!(err, WireError::Protocol(_)));
        srv.await.unwrap();
    });
}

fn notification_frame(pid: i32, channel: &str, payload: &str) -> Vec<u8> {
    let mut body = Vec::new();
    body.extend_from_slice(&pid.to_be_bytes());
    body.extend_from_slice(channel.as_bytes());
    body.push(0);
    body.extend_from_slice(payload.as_bytes());
    body.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'A', &body);
    out
}

fn row_desc_single(name: &str, oid: i32, fmt: i16) -> Vec<u8> {
    let mut p = Vec::new();
    p.extend_from_slice(&1i16.to_be_bytes());
    p.extend_from_slice(name.as_bytes());
    p.push(0);
    p.extend_from_slice(&0i32.to_be_bytes());
    p.extend_from_slice(&0i16.to_be_bytes());
    p.extend_from_slice(&oid.to_be_bytes());
    p.extend_from_slice(&(-1i16).to_be_bytes());
    p.extend_from_slice(&(-1i32).to_be_bytes());
    p.extend_from_slice(&fmt.to_be_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &p);
    out
}

#[test]
fn listener_buffers_notifications_received_during_listen_and_unlisten() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // LISTEN ch1 -> server delivers an async NotificationResponse BEFORE CommandComplete!
            let _ = read_until_sync(&mut s).await;
            let mut resp = Vec::new();
            resp.extend_from_slice(&notification_frame(77, "ch1", "early-msg"));
            resp.extend_from_slice(&command_complete_frame("LISTEN"));
            resp.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp).await.unwrap();

            // UNLISTEN ch1 -> another async notification before CommandComplete
            let _ = read_until_sync(&mut s).await;
            let mut resp2 = Vec::new();
            resp2.extend_from_slice(&notification_frame(78, "ch1", "second-msg"));
            resp2.extend_from_slice(&command_complete_frame("UNLISTEN"));
            resp2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp2).await.unwrap();

            // LISTEN bad_ch -> ErrorResponse
            let _ = read_until_sync(&mut s).await;
            let mut resp3 = Vec::new();
            resp3.extend_from_slice(&error_frame("42601", "bad channel"));
            resp3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp3).await.unwrap();

            // Live async notification delivered directly to recv(), then keep socket open until drop
            s.write_all(&notification_frame(79, "ch1", "live-msg"))
                .await
                .unwrap();
            let mut eof = [0u8; 1];
            let _ = s.read(&mut eof).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        assert!(pgdorm_wire::PgListener::connect(
            &cfg.clone().with_pool_mode(PoolMode::Transaction),
            &["ch1".into()]
        )
        .await
        .is_err());
        let mut pg_l = pgdorm_wire::PgListener::connect(&cfg, &["ch1".into()])
            .await
            .unwrap();
        pg_l.unlisten("ch1").await.unwrap();
        assert!(pg_l.listen("bad_ch").await.is_err());
        let n1 = pg_l.recv(Some(1000)).await.unwrap().unwrap();
        assert_eq!(n1.payload, "early-msg");
        let n2 = pg_l.recv(Some(1000)).await.unwrap().unwrap();
        assert_eq!(n2.payload, "second-msg");
        let n3 = pg_l.recv(Some(1000)).await.unwrap().unwrap();
        assert_eq!(n3.payload, "live-msg");
        assert!(pg_l.recv(Some(20)).await.unwrap().is_none());
        drop(pg_l);
        srv.await.unwrap();
    });
}

#[test]
fn unknown_oid_text_fallback_retries_select_and_skips_dml() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Wave 1: SELECT returning unknown OID 99999 in binary format -> triggers retry
            let _ = read_until_sync(&mut s).await;
            let mut r1 = Vec::new();
            put_msg(&mut r1, b'1', &[]);
            put_msg(&mut r1, b't', &0i16.to_be_bytes());
            r1.extend_from_slice(&row_desc_single("x", 99_999, 1));
            put_msg(&mut r1, b'2', &[]);
            r1.extend_from_slice(&data_row_single_text("raw"));
            r1.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r1, b'3', &[]);
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Retry of SELECT with text format (prepared hit -> no ParseComplete)
            let _ = read_until_sync(&mut s).await;
            let mut r2 = Vec::new();
            put_msg(&mut r2, b'2', &[]);
            r2.extend_from_slice(&data_row_single_text("clean-text"));
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: Writable CTE / INSERT RETURNING unknown OID -> must NOT retry
            let _ = read_until_sync(&mut s).await;
            let mut r3 = Vec::new();
            put_msg(&mut r3, b'1', &[]);
            put_msg(&mut r3, b't', &0i16.to_be_bytes());
            r3.extend_from_slice(&row_desc_single("x", 99_999, 1));
            put_msg(&mut r3, b'2', &[]);
            r3.extend_from_slice(&data_row_single_text("once"));
            r3.extend_from_slice(&command_complete_frame("INSERT 0 1"));
            put_msg(&mut r3, b'3', &[]);
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let res = conn
            .query_compiled(
                &simple_select_query("SELECT x FROM t"),
                &FlushHooks::default(),
            )
            .await
            .unwrap();
        assert_eq!(
            res.rows[0].decode_col(0).unwrap(),
            Value::Text("clean-text".into())
        );

        let dml =
            simple_select_query("WITH w AS (INSERT INTO t VALUES (1) RETURNING x) SELECT x FROM w");
        let res2 = conn
            .query_compiled(&dml, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(
            res2.rows[0].decode_col(0).unwrap(),
            Value::Text("once".into())
        );
        srv.await.unwrap();
    });
}

#[test]
fn pool_simple_exec_modes_explain_streams_and_tx_timeout_and_savepoint_temp_rollback() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            while let Ok((mut s, _)) = listener.accept().await {
                tokio::spawn(async move {
                    let _ = read_startup(&mut s).await;
                    write_handshake(&mut s, "19.0").await;
                    let mut in_tx = false;
                    let mut stale_once = false;

                    loop {
                        let mut hdr = [0u8; 5];
                        if s.read_exact(&mut hdr).await.is_err() {
                            break;
                        }
                        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                        let mut body = vec![0u8; len - 4];
                        if s.read_exact(&mut body).await.is_err() {
                            break;
                        }
                        // Collect every frontend message up to Sync ('S') or Flush ('H')
                        let mut msgs: Vec<(u8, Vec<u8>)> = vec![(hdr[0], body)];
                        if hdr[0] != b'Q' && hdr[0] != b'S' && hdr[0] != b'H' {
                            loop {
                                let mut h2 = [0u8; 5];
                                if s.read_exact(&mut h2).await.is_err() {
                                    return;
                                }
                                let l2 = i32::from_be_bytes([h2[1], h2[2], h2[3], h2[4]]) as usize;
                                let mut b2 = vec![0u8; l2 - 4];
                                if s.read_exact(&mut b2).await.is_err() {
                                    return;
                                }
                                let tag = h2[0];
                                msgs.push((tag, b2));
                                if tag == b'S' || tag == b'H' {
                                    break;
                                }
                            }
                        }
                        let mut resp = Vec::new();
                        let mut failed = false;
                        let mut cur_sql = String::new();
                        let mut last_tag = 0u8;
                        for (tag, payload) in &msgs {
                            last_tag = *tag;
                            match *tag {
                                b'Q' => {
                                    let q_str = String::from_utf8_lossy(payload);
                                    if q_str.contains("FAIL_SET_SP") {
                                        resp.extend_from_slice(&error_frame("42000", "set sp err"));
                                        resp.extend_from_slice(&ready_frame(if in_tx {
                                            b'E'
                                        } else {
                                            b'I'
                                        }));
                                        continue;
                                    }
                                    if q_str.starts_with("BEGIN") {
                                        in_tx = true;
                                    } else if q_str.starts_with("COMMIT")
                                        || (q_str.starts_with("ROLLBACK")
                                            && !q_str.starts_with("ROLLBACK TO SAVEPOINT"))
                                    {
                                        in_tx = false;
                                    }
                                    if q_str.contains("COPY") && q_str.contains("TO STDOUT") {
                                        if q_str.contains("FAIL_COPY") {
                                            resp.extend_from_slice(&error_frame(
                                                "42000",
                                                "copy out err",
                                            ));
                                            resp.extend_from_slice(&ready_frame(if in_tx {
                                                b'E'
                                            } else {
                                                b'I'
                                            }));
                                        } else {
                                            put_msg(&mut resp, b'H', &[1, 0, 1, 0, 1]);
                                            let mut body = Vec::new();
                                            body.extend_from_slice(b"PGCOPY\n\xff\r\n\0");
                                            body.extend_from_slice(&0i32.to_be_bytes());
                                            body.extend_from_slice(&0i32.to_be_bytes());
                                            body.extend_from_slice(&1i16.to_be_bytes());
                                            body.extend_from_slice(&4i32.to_be_bytes());
                                            body.extend_from_slice(&42i32.to_be_bytes());
                                            body.extend_from_slice(&(-1i16).to_be_bytes());
                                            put_msg(&mut resp, b'd', &body);
                                            put_msg(&mut resp, b'c', &[]);
                                            resp.extend_from_slice(&command_complete_frame(
                                                "COPY 1",
                                            ));
                                            resp.extend_from_slice(&ready_frame(if in_tx {
                                                b'T'
                                            } else {
                                                b'I'
                                            }));
                                        }
                                        continue;
                                    }
                                    if q_str.contains("COPY") && q_str.contains("FROM STDIN") {
                                        if q_str.contains("FAIL_COPY") {
                                            resp.extend_from_slice(&error_frame(
                                                "42000",
                                                "copy in err",
                                            ));
                                            resp.extend_from_slice(&ready_frame(if in_tx {
                                                b'E'
                                            } else {
                                                b'I'
                                            }));
                                            continue;
                                        }
                                        let mut cin = Vec::new();
                                        put_msg(&mut cin, b'G', &[1, 0, 1, 0, 1]);
                                        if s.write_all(&cin).await.is_err() {
                                            return;
                                        }
                                        loop {
                                            let mut h3 = [0u8; 5];
                                            if s.read_exact(&mut h3).await.is_err() {
                                                return;
                                            }
                                            let l3 =
                                                u32::from_be_bytes([h3[1], h3[2], h3[3], h3[4]])
                                                    as usize;
                                            let mut b3 = vec![0u8; l3.saturating_sub(4)];
                                            if !b3.is_empty()
                                                && s.read_exact(&mut b3).await.is_err()
                                            {
                                                return;
                                            }
                                            if h3[0] == b'c' || h3[0] == b'f' {
                                                break;
                                            }
                                        }
                                        resp.extend_from_slice(&command_complete_frame("COPY 1"));
                                        resp.extend_from_slice(&ready_frame(if in_tx {
                                            b'T'
                                        } else {
                                            b'I'
                                        }));
                                        continue;
                                    }
                                    if q_str.contains("FAIL_EXPLAIN") {
                                        resp.extend_from_slice(&error_frame(
                                            "42601",
                                            "bad explain",
                                        ));
                                        resp.extend_from_slice(&ready_frame(b'E'));
                                        continue;
                                    }
                                    if q_str.contains("EXPLAIN") {
                                        resp.extend_from_slice(&data_row_single_text("Seq Scan"));
                                    }
                                    for _ in 0..q_str.matches(';').count().max(1) {
                                        resp.extend_from_slice(&command_complete_frame("OK"));
                                    }
                                    resp.extend_from_slice(&ready_frame(if in_tx {
                                        b'T'
                                    } else {
                                        b'I'
                                    }));
                                }
                                b'P' => {
                                    cur_sql = String::from_utf8_lossy(payload).into_owned();
                                    if !failed {
                                        if cur_sql.contains("FAIL_START_STREAM") {
                                            resp.extend_from_slice(&error_frame(
                                                "42601",
                                                "parse err",
                                            ));
                                            failed = true;
                                        } else {
                                            put_msg(&mut resp, b'1', &[]);
                                        }
                                    }
                                }
                                b'D' => {
                                    if !failed {
                                        put_msg(&mut resp, b't', &0i16.to_be_bytes());
                                        if cur_sql.contains("UNK_OID") {
                                            resp.extend_from_slice(&row_desc_single(
                                                "col", 99_999, 1,
                                            ));
                                        } else {
                                            resp.extend_from_slice(&row_desc_single("col", 25, 0));
                                        }
                                    }
                                }
                                b'B' => {
                                    if !failed {
                                        if payload.windows(11).any(|w| w == b"FAIL_SET_SP") {
                                            resp.extend_from_slice(&error_frame(
                                                "42000",
                                                "bad sp param",
                                            ));
                                            failed = true;
                                        } else {
                                            put_msg(&mut resp, b'2', &[]);
                                        }
                                    }
                                }
                                b'E' => {
                                    if !failed {
                                        if cur_sql.contains("STALE_0A000") && !stale_once {
                                            stale_once = true;
                                            resp.extend_from_slice(&error_frame_with_routine(
                                                "0A000",
                                                "cached plan must not change result type",
                                                "RevalidateCachedQuery",
                                            ));
                                            failed = true;
                                        } else if cur_sql.contains("FAIL_TX") {
                                            resp.extend_from_slice(&error_frame("42000", "boom"));
                                            failed = true;
                                        } else if cur_sql.contains("SUSPEND_STREAM") {
                                            resp.extend_from_slice(&data_row_single_text("row1"));
                                            put_msg(&mut resp, b's', &[]);
                                        } else {
                                            if cur_sql.contains("BEGIN") {
                                                in_tx = true;
                                            } else if cur_sql.contains("COMMIT")
                                                || (cur_sql.contains("ROLLBACK")
                                                    && !cur_sql.contains("SAVEPOINT"))
                                            {
                                                in_tx = false;
                                            }
                                            if cur_sql.contains("EXPLAIN") {
                                                resp.extend_from_slice(&data_row_single_text(
                                                    "Seq Scan",
                                                ));
                                            } else if cur_sql.contains("ONE_ROW_STREAM") {
                                                resp.extend_from_slice(&data_row_single_text(
                                                    "done",
                                                ));
                                            }
                                            resp.extend_from_slice(&command_complete_frame(
                                                "SELECT 1",
                                            ));
                                        }
                                    }
                                }
                                b'C' => {
                                    if !failed {
                                        put_msg(&mut resp, b'3', &[]);
                                    }
                                }
                                b'S' => {
                                    resp.extend_from_slice(&ready_frame(if failed {
                                        b'E'
                                    } else if in_tx {
                                        b'T'
                                    } else {
                                        b'I'
                                    }));
                                }
                                _ => {}
                            }
                        }
                        let _ = last_tag;
                        if s.write_all(&resp).await.is_err() {
                            break;
                        }
                    }
                });
            }
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("my schema".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let pool = PgPool::connect(cfg, 2).await.unwrap();
        // Warm 2 connections so one sits idle during DROP TABLE
        let tx_hold = pool.begin(pgdorm_wire::TxOptions::default()).await.unwrap();
        let _ = pool
            .query_compiled_with_traces(&simple_select_query("SELECT 2"), &[])
            .await
            .unwrap();
        drop(tx_hold);

        // Simple exec modes: Normal, Bare (CONCURRENTLY, REPACK & CREATE DATABASE), DROP TABLE
        pool.execute_simple("CREATE TABLE t (id int)")
            .await
            .unwrap();
        pool.execute_simple("CREATE INDEX CONCURRENTLY ix ON my_schema.t (id)")
            .await
            .unwrap();
        pool.execute_simple("REPACK (CONCURRENTLY) my_schema.t")
            .await
            .unwrap();
        pool.execute_simple("CREATE DATABASE scratch")
            .await
            .unwrap();
        pool.execute_simple("DROP TABLE t").await.unwrap();

        // PoolMode::Transaction CONCURRENTLY runs Bare (no SET search_path leak even with FAIL_SET_SP),
        // while open_stream preamble still enforces transaction-local set_config('search_path', ...).
        let bad_sp_cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("FAIL_SET_SP".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let bad_sp_pool = PgPool::connect(bad_sp_cfg, 1).await.unwrap();
        bad_sp_pool
            .execute_simple("CREATE INDEX CONCURRENTLY ix ON my_schema.t (id)")
            .await
            .unwrap();
        // open_stream fuses preamble into start_stream; server preamble failure arrives on next_batch() and rolls back
        let mut bad_st = bad_sp_pool
            .open_stream_with_traces(&simple_select_query("SELECT 1"), 10, &[])
            .await
            .unwrap();
        assert!(bad_st.next_batch().await.is_err());
        bad_sp_pool.close();

        // Stale plan 0A000 retry inside PoolMode::Transaction implicit batch
        let _ = pool
            .query_compiled_with_traces(&simple_select_query("SELECT 'STALE_0A000'"), &[])
            .await
            .unwrap();

        // EXPLAIN with search_path + per-query statement_timeout_ms
        let mut q = simple_select_query("SELECT 1");
        q.statement_timeout_ms = Some(500);
        let plan = pool
            .explain_compiled(&q, true, false, false, false)
            .await
            .unwrap();
        assert!(plan.contains("Seq Scan"));
        let gplan = pool
            .explain_compiled(&q, true, false, false, true)
            .await
            .unwrap();
        assert!(gplan.contains("Seq Scan"));
        assert!(pool
            .explain_compiled(
                &simple_select_query("FAIL_EXPLAIN"),
                true,
                false,
                false,
                true
            )
            .await
            .is_err());

        // PgTx::explain_compiled runs inside a savepoint and fails cleanly after finish
        let mut ex_tx = pool.begin(TxOptions::default()).await.unwrap();
        let tx_plan = ex_tx
            .explain_compiled_with_traces(
                &q,
                pgdorm_wire::ExplainOptions {
                    disable_seqscan: true,
                    analyze: false,
                    buffers: false,
                    generic_plan: false,
                },
                &[],
            )
            .await
            .unwrap();
        assert!(tx_plan.contains("Seq Scan"));
        let tx_gplan = ex_tx
            .explain_compiled_with_traces(
                &q,
                pgdorm_wire::ExplainOptions {
                    disable_seqscan: false,
                    analyze: false,
                    buffers: false,
                    generic_plan: true,
                },
                &[],
            )
            .await
            .unwrap();
        assert!(tx_gplan.contains("Seq Scan"));
        assert!(ex_tx
            .explain_compiled_with_traces(
                &simple_select_query("FAIL_EXPLAIN"),
                pgdorm_wire::ExplainOptions {
                    disable_seqscan: true,
                    analyze: false,
                    buffers: false,
                    generic_plan: true,
                },
                &[]
            )
            .await
            .is_err());
        ex_tx.rollback_with_traces(&[]).await.unwrap();
        assert!(ex_tx
            .explain_compiled_with_traces(
                &q,
                pgdorm_wire::ExplainOptions {
                    disable_seqscan: false,
                    analyze: false,
                    buffers: false,
                    generic_plan: false,
                },
                &[]
            )
            .await
            .is_err());

        // Pool query & multi-query pipeline with statement_timeout_ms + pooler search_path
        let _ = pool.query_compiled_with_traces(&q, &[]).await.unwrap();
        let _ = pool
            .query_pipeline_with_traces(&[q.clone(), simple_select_query("SELECT 2")], &[])
            .await
            .unwrap();
        // Unknown-OID read-only text fallback through PoolMode::Transaction (SELECT + WITH)
        let _ = pool
            .query_compiled_with_traces(&simple_select_query("SELECT 'UNK_OID'"), &[])
            .await
            .unwrap();
        let _ = pool
            .query_compiled_with_traces(
                &simple_select_query("WITH cte AS (SELECT 1) SELECT 'UNK_OID' FROM cte"),
                &[],
            )
            .await
            .unwrap();
        // Error inside implicit pooler tx triggers ROLLBACK recovery
        assert!(pool
            .query_compiled_with_traces(&simple_select_query("SELECT 'FAIL_TX'"), &[])
            .await
            .is_err());

        // Pool open_stream with statement_timeout_ms + pooler search_path (finished, err, suspended, start err)
        let mut st = pool.open_stream_with_traces(&q, 10, &[]).await.unwrap();
        let _ = st.next_batch().await.unwrap();
        let _ = st.next_batch().await.unwrap();
        st.close();
        let mut one_row_q = simple_select_query("SELECT 'ONE_ROW_STREAM'");
        one_row_q.statement_timeout_ms = Some(250);
        let mut st_one = pool
            .open_stream_with_traces(&one_row_q, 10, &[])
            .await
            .unwrap();
        assert!(st_one.next_batch().await.unwrap().is_some());
        assert!(st_one.next_batch().await.unwrap().is_none());
        let mut st_err = pool
            .open_stream_with_traces(&simple_select_query("SELECT 'FAIL_TX_STREAM'"), 10, &[])
            .await
            .unwrap();
        assert!(st_err.next_batch().await.is_err());
        let mut bad_start_q = simple_select_query("SELECT $1");
        bad_start_q.params = vec![Value::Record(vec![Value::Int4(1)])];
        bad_start_q.param_types = vec![pgdorm_ir::PgType::Text];
        assert!(pool
            .open_stream_with_traces(&bad_start_q, 10, &[])
            .await
            .is_err());
        let mut st2 = pool
            .open_stream_with_traces(&simple_select_query("SELECT 'SUSPEND_STREAM'"), 1, &[])
            .await
            .unwrap();
        let b = st2.next_batch().await.unwrap();
        assert!(b.is_some());
        st2.close();

        // Pinned Tx in transaction mode: savepoint + timeout + stream drain + DROP TABLE
        let mut tx = pool.begin(pgdorm_wire::TxOptions::default()).await.unwrap();
        let _ = tx.query_compiled_with_traces(&q, &[]).await.unwrap();
        let sp = tx.savepoint_with_traces(&[]).await.unwrap();
        let temp_q = CompiledQuery::from_ddl_sql(
            "CREATE TEMP TABLE stg (id int)".into(),
            Some("stg".into()),
        );
        assert!(tx.query_compiled_with_traces(&temp_q, &[]).await.is_err());
        tx.rollback_to_savepoint_with_traces(&sp, &[])
            .await
            .unwrap();
        tx.start_stream_with_traces(&q, &[]).await.unwrap();
        let _ = tx.next_stream_batch(10).await.unwrap();
        tx.start_stream_with_traces(&simple_select_query("SELECT 'SUSPEND_STREAM'"), &[])
            .await
            .unwrap();
        tx.drain_active_stream().await.unwrap();
        let _ = tx
            .query_compiled_with_traces(
                &CompiledQuery::from_ddl_sql("DROP TABLE stg".into(), None),
                &[],
            )
            .await
            .unwrap();
        tx.commit_with_traces(&[]).await.unwrap();
        pool.close();
        drop(pool);

        // Direct pool: savepoint temp init rollback + DROP TABLE clears temp cache
        let direct_cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("my schema".into()),
        )
        .unwrap();
        let direct_pool = PgPool::connect(direct_cfg, 1).await.unwrap();
        let _ = direct_pool
            .query_compiled_with_traces(&q, &[])
            .await
            .unwrap();
        let mut dtx = direct_pool
            .begin(pgdorm_wire::TxOptions::default())
            .await
            .unwrap();
        let sp2 = dtx.savepoint_with_traces(&[]).await.unwrap();
        let _ = dtx.query_compiled_with_traces(&temp_q, &[]).await.unwrap();
        dtx.rollback_to_savepoint_with_traces(&sp2, &[])
            .await
            .unwrap();
        let sp3 = dtx.savepoint_with_traces(&[]).await.unwrap();
        let _ = dtx.query_compiled_with_traces(&temp_q, &[]).await.unwrap();
        dtx.release_savepoint_with_traces(&sp3, &[]).await.unwrap();
        dtx.commit_with_traces(&[]).await.unwrap();
        direct_pool.execute_simple("DROP TABLE stg").await.unwrap();
        // Fill prepared-statement LRU cache (256) and trigger both in-batch & post-close evictions
        let q_first = simple_select_query("SELECT 10000");
        let _ = direct_pool
            .query_compiled_with_traces(&q_first, &[])
            .await
            .unwrap();
        let fill: Vec<CompiledQuery> = (10001..10260)
            .map(|i| simple_select_query(&format!("SELECT {i}")))
            .collect();
        let _ = direct_pool
            .query_pipeline_with_traces(&fill, &[])
            .await
            .unwrap();
        let mut in_batch_evict = vec![simple_select_query("SELECT 10005")];
        for i in 10260..10265 {
            in_batch_evict.push(simple_select_query(&format!("SELECT {i}")));
        }
        let _ = direct_pool
            .query_pipeline_with_traces(&in_batch_evict, &[])
            .await
            .unwrap();
        direct_pool.close();
        drop(direct_pool);
        srv.abort();
    });
}

#[test]
fn cancelled_in_flight_tx_query_drains_pending_reply_cleanly() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let send_late = Arc::new(tokio::sync::Notify::new());
        let send_late_srv = Arc::clone(&send_late);
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Wave 1 (cancelled by client while awaiting response)
            let _ = read_until_sync(&mut s).await;
            send_late_srv.notified().await;
            let mut late = Vec::new();
            put_msg(&mut late, b'1', &[]);
            put_msg(&mut late, b't', &0i16.to_be_bytes());
            late.extend_from_slice(&row_desc_single("v", 25, 0));
            put_msg(&mut late, b'2', &[]);
            late.extend_from_slice(&data_row_single_text("STALE_ROW"));
            late.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut late, b'3', &[]);
            late.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&late).await.unwrap();

            // Wave 2 (fresh query after cancellation — must get FRESH_ROW, not STALE_ROW!)
            let _ = read_until_sync(&mut s).await;
            let mut fresh = Vec::new();
            put_msg(&mut fresh, b'1', &[]);
            put_msg(&mut fresh, b't', &0i16.to_be_bytes());
            fresh.extend_from_slice(&row_desc_single("v", 25, 0));
            put_msg(&mut fresh, b'2', &[]);
            fresh.extend_from_slice(&data_row_single_text("FRESH_ROW"));
            fresh.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut fresh, b'3', &[]);
            fresh.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&fresh).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let q1 = simple_select_query("SELECT 'STALE_ROW'");
        let _ = tokio::time::timeout(
            Duration::from_millis(40),
            conn.query_compiled(&q1, &FlushHooks::default()),
        )
        .await;
        // Release the delayed response, then run a fresh query on the same connection
        send_late.notify_one();
        let q2 = simple_select_query("SELECT 'FRESH_ROW'");
        let res = conn
            .query_compiled(&q2, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(
            res.rows[0].decode_col(0).unwrap(),
            Value::Text("FRESH_ROW".into())
        );
        srv.await.unwrap();
    });
}

fn encode_bool_array_bin(bools: &[bool]) -> Vec<u8> {
    let mut b = Vec::new();
    b.extend_from_slice(&1i32.to_be_bytes()); // ndim
    b.extend_from_slice(&0i32.to_be_bytes()); // has_null
    b.extend_from_slice(&16i32.to_be_bytes()); // BOOL oid
    b.extend_from_slice(&(bools.len() as i32).to_be_bytes()); // dim len
    b.extend_from_slice(&1i32.to_be_bytes()); // lower bound
    for &v in bools {
        b.extend_from_slice(&1i32.to_be_bytes());
        b.push(u8::from(v));
    }
    b
}

fn row_desc_probe(with_count: bool) -> Vec<u8> {
    let mut payload = Vec::new();
    let ncols: i16 = if with_count { 2 } else { 1 };
    payload.extend_from_slice(&ncols.to_be_bytes());
    payload.extend_from_slice(b"b\0");
    payload.extend_from_slice(&0i32.to_be_bytes());
    payload.extend_from_slice(&0i16.to_be_bytes());
    payload.extend_from_slice(&1000i32.to_be_bytes()); // BOOL_ARRAY oid
    payload.extend_from_slice(&(-1i16).to_be_bytes());
    payload.extend_from_slice(&(-1i32).to_be_bytes());
    payload.extend_from_slice(&1i16.to_be_bytes());
    if with_count {
        payload.extend_from_slice(b"n\0");
        payload.extend_from_slice(&0i32.to_be_bytes());
        payload.extend_from_slice(&0i16.to_be_bytes());
        payload.extend_from_slice(&20i32.to_be_bytes()); // INT8 oid
        payload.extend_from_slice(&8i16.to_be_bytes());
        payload.extend_from_slice(&(-1i32).to_be_bytes());
        payload.extend_from_slice(&1i16.to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &payload);
    out
}

fn data_row_probe(bools: &[bool], attempted: Option<i64>) -> Vec<u8> {
    let mut payload = Vec::new();
    let ncols: i16 = if attempted.is_some() { 2 } else { 1 };
    payload.extend_from_slice(&ncols.to_be_bytes());
    let arr = encode_bool_array_bin(bools);
    payload.extend_from_slice(&(arr.len() as i32).to_be_bytes());
    payload.extend_from_slice(&arr);
    if let Some(n) = attempted {
        payload.extend_from_slice(&8i32.to_be_bytes());
        payload.extend_from_slice(&n.to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &payload);
    out
}

async fn read_wave_sqls(stream: &mut TcpStream) -> Vec<String> {
    let mut sqls = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        if tag == b'P' {
            // Parse: stmt_name\0sql\0...
            let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
            if parts.len() >= 2 {
                sqls.push(String::from_utf8_lossy(parts[1]).into_owned());
            }
        } else if tag == b'Q' {
            let trimmed = body.split(|&b| b == 0).next().unwrap_or(&[]);
            sqls.push(String::from_utf8_lossy(trimmed).into_owned());
            break;
        } else if tag == b'S' {
            break;
        }
    }
    sqls
}

fn push_cmd_ok(buf: &mut Vec<u8>, tag: &str) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    put_msg(buf, b'n', &[]);
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&command_complete_frame(tag));
    put_msg(buf, b'3', &[]);
}

fn push_select_text_ok(buf: &mut Vec<u8>, val: &str) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    buf.extend_from_slice(&row_desc_single("v", 25, 1));
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&data_row_single_text(val));
    buf.extend_from_slice(&command_complete_frame("SELECT 1"));
    put_msg(buf, b'3', &[]);
}

fn push_probe_ok(buf: &mut Vec<u8>, bools: &[bool], attempted: Option<i64>) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    buf.extend_from_slice(&row_desc_probe(attempted.is_some()));
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&data_row_probe(bools, attempted));
    buf.extend_from_slice(&command_complete_frame("SELECT 1"));
    put_msg(buf, b'3', &[]);
}

#[test]
fn probed_pool_pipeline_is_1rtt_and_invisible_to_trace_and_counters() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Wave 1: ReadOnly SELECT wrapped in REPEATABLE READ READ ONLY
            let sqls1 = read_wave_sqls(&mut s).await;
            assert_eq!(sqls1[0], "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
            assert_eq!(sqls1[1], "SELECT 'ok'");
            assert_eq!(sqls1[2], "SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls1[3], "SELECT ARRAY[true, false]");
            assert_eq!(sqls1[4], "RELEASE SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls1[5], "COMMIT");
            let mut resp = Vec::new();
            push_cmd_ok(&mut resp, "BEGIN");
            push_select_text_ok(&mut resp, "ok");
            push_cmd_ok(&mut resp, "SAVEPOINT");
            push_probe_ok(&mut resp, &[true, false], None);
            push_cmd_ok(&mut resp, "RELEASE");
            push_cmd_ok(&mut resp, "COMMIT");
            resp.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp).await.unwrap();

            // Wave 2: BeforeMain INSERT ... SELECT with attempted_rows (uses plain BEGIN!)
            let sqls2 = read_wave_sqls(&mut s).await;
            assert_eq!(sqls2[0], "BEGIN");
            assert_eq!(sqls2[1], "SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls2[2], "SELECT ARRAY[true], 5::int8");
            assert_eq!(sqls2[3], "RELEASE SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls2[4], "INSERT INTO t VALUES (1)");
            assert_eq!(sqls2[5], "COMMIT");
            let mut resp2 = Vec::new();
            push_cmd_ok(&mut resp2, "BEGIN");
            push_cmd_ok(&mut resp2, "SAVEPOINT");
            push_probe_ok(&mut resp2, &[true], Some(5));
            push_cmd_ok(&mut resp2, "RELEASE");
            push_cmd_ok(&mut resp2, "INSERT 0 3");
            push_cmd_ok(&mut resp2, "COMMIT");
            resp2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp2).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        let ro_item = ProbedQuery {
            query: simple_select_query("SELECT 'ok'"),
            probe: Some(ProbeSpec {
                probe_query: compile_raw("SELECT ARRAY[true, false]".into(), vec![], vec![], false),
                timing: ProbeTiming::ReadOnly,
                needs_attempted_count: false,
                has_row_lock: false,
            }),
        };
        let out1 = pool
            .query_pipeline_with_probes_and_traces(&[ro_item], &[])
            .await
            .unwrap();
        assert_eq!(out1.len(), 1);
        assert_eq!(
            out1[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true, false],
                attempted_rows: None,
            }
        );

        let dml_item = ProbedQuery {
            query: compile_raw("INSERT INTO t VALUES (1)".into(), vec![], vec![], false),
            probe: Some(ProbeSpec {
                probe_query: compile_raw(
                    "SELECT ARRAY[true], 5::int8".into(),
                    vec![],
                    vec![],
                    false,
                ),
                timing: ProbeTiming::BeforeMain,
                needs_attempted_count: true,
                has_row_lock: false,
            }),
        };
        let out2 = pool
            .query_pipeline_with_probes_and_traces(&[dml_item], &[])
            .await
            .unwrap();
        assert_eq!(out2[0].0.rows_affected, 3);
        assert_eq!(
            out2[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: Some(5),
            }
        );

        // Verify 100% invisibility in TraceRecorder & PoolCounters!
        let events = tr.snapshot();
        assert_eq!(events.len(), 2);
        assert_eq!(events[0].statements.len(), 1);
        assert_eq!(events[0].statements[0].sql, "SELECT 'ok'");
        assert_eq!(events[1].statements.len(), 1);
        assert_eq!(events[1].statements[0].sql, "INSERT INTO t VALUES (1)");
        let stats = pool.stats();
        assert_eq!(stats.queries_executed, 2);
        assert_eq!(stats.rtts_total, 2);
        srv.await.unwrap();
    });
}

#[test]
fn probe_error_suffix_recovery_for_before_main_and_read_only_and_user_error() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Test 1: PgTx 3-query pipeline where query 1's BeforeMain probe fails (22012)!
            // Wave 1a: [BEGIN, U0, SP, P0, REL, SP, P1(FAILS!), REL, U1, U2, SP, P2, REL, COMMIT]
            let sqls_1a = read_wave_sqls(&mut s).await;
            assert_eq!(sqls_1a[0], "BEGIN");
            let mut r1a = Vec::new();
            push_cmd_ok(&mut r1a, "BEGIN");
            push_select_text_ok(&mut r1a, "u0");
            push_cmd_ok(&mut r1a, "SAVEPOINT");
            push_probe_ok(&mut r1a, &[true], None);
            push_cmd_ok(&mut r1a, "RELEASE");
            push_cmd_ok(&mut r1a, "SAVEPOINT");
            // Probe 1 errors!
            r1a.extend_from_slice(&error_frame("22012", "division by zero"));
            r1a.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r1a).await.unwrap();

            // Wave 1b: Silent savepoint recovery
            let sqls_1b = read_wave_sqls(&mut s).await;
            assert_eq!(
                sqls_1b,
                vec![
                    "ROLLBACK TO SAVEPOINT _pgdorm_cov",
                    "RELEASE SAVEPOINT _pgdorm_cov",
                ]
            );
            let mut r1b = Vec::new();
            push_cmd_ok(&mut r1b, "ROLLBACK");
            push_cmd_ok(&mut r1b, "RELEASE");
            r1b.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r1b).await.unwrap();

            // Wave 1c: Resumed suffix [U1 (no probe!), U2, SP, P2, REL, COMMIT] — U0 is NOT re-run!
            let sqls_1c = read_wave_sqls(&mut s).await;
            assert_eq!(sqls_1c[0], "UPDATE t SET x = 1");
            assert_eq!(sqls_1c[1], "SELECT 'u2'");
            assert_eq!(sqls_1c[2], "SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls_1c[3], "SELECT ARRAY[false, true]");
            assert_eq!(sqls_1c[4], "RELEASE SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls_1c[5], "COMMIT");
            let mut r1c = Vec::new();
            push_cmd_ok(&mut r1c, "UPDATE 2");
            push_select_text_ok(&mut r1c, "u2");
            push_cmd_ok(&mut r1c, "SAVEPOINT");
            push_probe_ok(&mut r1c, &[false, true], None);
            push_cmd_ok(&mut r1c, "RELEASE");
            push_cmd_ok(&mut r1c, "COMMIT");
            r1c.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1c).await.unwrap();

            // Test 2: ReadOnly probe failure (is_before = false) on query 0 of 2-query pool batch
            let _sqls_2a = read_wave_sqls(&mut s).await;
            let mut r2a = Vec::new();
            push_cmd_ok(&mut r2a, "BEGIN");
            push_select_text_ok(&mut r2a, "q0");
            push_cmd_ok(&mut r2a, "SAVEPOINT");
            r2a.extend_from_slice(&error_frame("42P01", "synthetic probe err"));
            r2a.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r2a).await.unwrap();

            let _sqls_2b = read_wave_sqls(&mut s).await;
            let mut r2b = Vec::new();
            push_cmd_ok(&mut r2b, "ROLLBACK");
            push_cmd_ok(&mut r2b, "RELEASE");
            r2b.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r2b).await.unwrap();

            // Resumed suffix starts at q1 + COMMIT (q0 NOT re-executed!)
            let sqls_2c = read_wave_sqls(&mut s).await;
            assert_eq!(sqls_2c[0], "SELECT 'q1'");
            assert_eq!(sqls_2c[1], "COMMIT");
            let mut r2c = Vec::new();
            push_select_text_ok(&mut r2c, "q1");
            push_cmd_ok(&mut r2c, "COMMIT");
            r2c.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2c).await.unwrap();

            // Test 3: UserExec error at user_idx=1 remaps stmt_index=Some(1) & rolls back wrapper tx
            let _sqls_3a = read_wave_sqls(&mut s).await;
            let mut r3a = Vec::new();
            push_cmd_ok(&mut r3a, "BEGIN");
            push_select_text_ok(&mut r3a, "ok0");
            r3a.extend_from_slice(&error_frame("23505", "duplicate key"));
            r3a.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r3a).await.unwrap();

            // Silent ROLLBACK of standalone wrapper tx
            let sqls_3b = read_wave_sqls(&mut s).await;
            assert_eq!(sqls_3b, vec!["ROLLBACK"]);
            let mut r3b = Vec::new();
            r3b.extend_from_slice(&command_complete_frame("ROLLBACK"));
            r3b.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3b).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        // Test 1: PgTx with 3 queries, query 1's BeforeMain probe fails
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let items1 = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'u0'"),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
            ProbedQuery {
                query: compile_raw("UPDATE t SET x = 1".into(), vec![], vec![], false),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw("SELECT ARRAY[1/0 > 0]".into(), vec![], vec![], false),
                    timing: ProbeTiming::BeforeMain,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
            ProbedQuery {
                query: simple_select_query("SELECT 'u2'"),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw(
                        "SELECT ARRAY[false, true]".into(),
                        vec![],
                        vec![],
                        false,
                    ),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
        ];
        let res1 = tx
            .query_pipeline_with_probes_and_traces(&items1, true, &[])
            .await
            .unwrap();
        assert_eq!(res1.len(), 3);
        assert_eq!(
            res1[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None
            }
        );
        assert_eq!(res1[1].0.rows_affected, 2);
        assert!(matches!(res1[1].1, WireProbeOutcome::Error(ref m) if m.contains("division")));
        assert_eq!(
            res1[2].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![false, true],
                attempted_rows: None
            }
        );

        // Test 2: ReadOnly probe failure preserves q0 result and completes q1
        let items2 = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'q0'"),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw("SELECT broken".into(), vec![], vec![], false),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
            ProbedQuery {
                query: simple_select_query("SELECT 'q1'"),
                probe: None,
            },
        ];
        let res2 = pool
            .query_pipeline_with_probes_and_traces(&items2, &[])
            .await
            .unwrap();
        assert_eq!(
            res2[0].0.rows[0].decode_col(0).unwrap(),
            Value::Text("q0".into())
        );
        assert!(matches!(res2[0].1, WireProbeOutcome::Error(_)));
        assert_eq!(
            res2[1].0.rows[0].decode_col(0).unwrap(),
            Value::Text("q1".into())
        );

        // Test 3: UserExec error at index 1 remaps stmt_index to Some(1) and preserves stmt 0
        let items3 = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'ok0'"),
                probe: None,
            },
            ProbedQuery {
                query: compile_raw("INSERT INTO dup VALUES (1)".into(), vec![], vec![], false),
                probe: None,
            },
        ];
        let pe = pool
            .query_pipeline_with_probes_and_traces(&items3, &[])
            .await
            .unwrap_err();
        assert!(
            matches!(pe.error, WireError::Postgres(ref pg) if pg.sqlstate == "23505" && pg.stmt_index == Some(1))
        );
        assert_eq!(pe.completed_probes.len(), 1);
        assert_eq!(pe.completed_probes[0].user_idx, 0);
        assert_eq!(pe.completed_probes[0].rows_affected, Some(1));
        srv.await.unwrap();
    });
}

#[test]
fn probed_pool_and_tx_streams_run_silent_probe_and_stream_rows() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Pool open_stream_with_probe: 1) Fused BEGIN + silent probe triplet [SAVEPOINT, probe, RELEASE]
            let b1 = read_wave_sqls(&mut s).await;
            assert_eq!(
                b1,
                vec![
                    "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY",
                    "SAVEPOINT _pgdorm_cov",
                    "SELECT ARRAY[true, false]",
                    "RELEASE SAVEPOINT _pgdorm_cov",
                ]
            );
            let mut rb1 = Vec::new();
            push_cmd_ok(&mut rb1, "BEGIN");
            push_cmd_ok(&mut rb1, "SAVEPOINT");
            push_probe_ok(&mut rb1, &[true, false], None);
            push_cmd_ok(&mut rb1, "RELEASE");
            rb1.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rb1).await.unwrap();

            // 3) Stream query
            let _st1 = read_wave_sqls(&mut s).await;
            let mut rs1 = Vec::new();
            push_select_text_ok(&mut rs1, "streamed");
            rs1.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rs1).await.unwrap();

            // 4) Implicit tx COMMIT on stream finish
            let c1 = read_wave_sqls(&mut s).await;
            assert_eq!(c1, vec!["COMMIT"]);
            let mut rc1 = Vec::new();
            rc1.extend_from_slice(&command_complete_frame("COMMIT"));
            rc1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rc1).await.unwrap();

            // Tx start_stream_with_probe: 1) Fused BEGIN + silent probe (errors -> recovered!), 2) stream, 3) COMMIT
            let tb = read_wave_sqls(&mut s).await;
            assert_eq!(tb[0], "BEGIN");
            assert_eq!(tb[1], "SAVEPOINT _pgdorm_cov");
            let mut rtb = Vec::new();
            push_cmd_ok(&mut rtb, "BEGIN");
            push_cmd_ok(&mut rtb, "SAVEPOINT");
            rtb.extend_from_slice(&error_frame("22012", "probe div0"));
            rtb.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&rtb).await.unwrap();

            let _trec = read_wave_sqls(&mut s).await;
            let mut rtrec = Vec::new();
            push_cmd_ok(&mut rtrec, "ROLLBACK");
            push_cmd_ok(&mut rtrec, "RELEASE");
            rtrec.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rtrec).await.unwrap();

            let _tst = read_wave_sqls(&mut s).await;
            let mut rtst = Vec::new();
            push_select_text_ok(&mut rtst, "tx_streamed");
            rtst.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rtst).await.unwrap();

            let _tc = read_wave_sqls(&mut s).await;
            let mut rtc = Vec::new();
            push_cmd_ok(&mut rtc, "COMMIT");
            rtc.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rtc).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true, false]".into(), vec![], vec![], false),
            timing: ProbeTiming::ReadOnly,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let q = simple_select_query("SELECT 'streamed'");
        let (mut stream, outcome) = pool
            .open_stream_with_probe_and_traces(&q, &probe, 10, &[])
            .await
            .unwrap();
        assert_eq!(
            outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![true, false],
                attempted_rows: None,
            }
        );
        let batch = stream.next_batch().await.unwrap().unwrap();
        assert_eq!(
            batch.rows[0].decode_col(0).unwrap(),
            Value::Text("streamed".into())
        );
        assert!(stream.next_batch().await.unwrap().is_none());

        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let tx_out = tx
            .start_stream_with_probe_and_traces(&q, &probe, &[])
            .await
            .unwrap();
        assert!(matches!(tx_out, WireProbeOutcome::Error(ref m) if m.contains("probe div0")));
        let b2 = tx.next_stream_batch(10).await.unwrap().unwrap();
        assert_eq!(
            b2.rows[0].decode_col(0).unwrap(),
            Value::Text("tx_streamed".into())
        );
        tx.commit_with_traces(&[]).await.unwrap();
        srv.await.unwrap();
    });
}

#[test]
fn probed_timeout_search_path_temp_skip_and_empty_probe_decode() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Wave 1: Pool query with search_path + statement_timeout_ms + probe returning 0 rows
            let sqls1 = read_wave_sqls(&mut s).await;
            assert_eq!(sqls1[0], "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
            assert!(sqls1[1].contains("set_config"));
            assert!(sqls1[2].contains("statement_timeout"));
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1"); // search_path
            push_cmd_ok(&mut r1, "SELECT 1"); // save timeout
            push_select_text_ok(&mut r1, "val");
            push_cmd_ok(&mut r1, "SAVEPOINT");
            // Probe returns 0 rows -> decoded as WireProbeOutcome::Error("coverage probe returned 0 rows")
            put_msg(&mut r1, b'1', &[]);
            put_msg(&mut r1, b't', &0i16.to_be_bytes());
            r1.extend_from_slice(&row_desc_probe(false));
            put_msg(&mut r1, b'2', &[]);
            r1.extend_from_slice(&command_complete_frame("SELECT 0"));
            put_msg(&mut r1, b'3', &[]);
            push_cmd_ok(&mut r1, "RELEASE");
            push_cmd_ok(&mut r1, "SELECT 1"); // restore timeout
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: PgTx temp_init_key (first runs, second skipped) + commit
            let sqls2 = read_wave_sqls(&mut s).await;
            assert_eq!(sqls2[0], "BEGIN");
            assert_eq!(sqls2[1], "CREATE TEMP TABLE t (id INT)");
            assert_eq!(sqls2[2], "COMMIT");
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_cmd_ok(&mut r2, "CREATE TABLE");
            push_cmd_ok(&mut r2, "COMMIT");
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: Pool open_stream_with_probe fuses BEGIN + search_path + timeout + probe triplet
            let b3 = read_wave_sqls(&mut s).await;
            assert_eq!(b3[0], "BEGIN");
            assert_eq!(b3[3], "SAVEPOINT _pgdorm_cov");
            let mut rb3 = Vec::new();
            push_cmd_ok(&mut rb3, "BEGIN");
            push_cmd_ok(&mut rb3, "SELECT 1");
            push_cmd_ok(&mut rb3, "SELECT 1");
            push_cmd_ok(&mut rb3, "SAVEPOINT");
            push_probe_ok(&mut rb3, &[true], None);
            push_cmd_ok(&mut rb3, "RELEASE");
            rb3.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rb3).await.unwrap();

            let _st3 = read_wave_sqls(&mut s).await;
            let mut rs3 = Vec::new();
            push_select_text_ok(&mut rs3, "locked");
            rs3.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rs3).await.unwrap();

            let _c3 = read_wave_sqls(&mut s).await;
            let mut rc3 = Vec::new();
            rc3.extend_from_slice(&command_complete_frame("COMMIT"));
            rc3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rc3).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("app".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let mut q1 = simple_select_query("SELECT 'val'");
        q1.statement_timeout_ms = Some(500);
        let item1 = ProbedQuery {
            query: q1,
            probe: Some(ProbeSpec {
                probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                timing: ProbeTiming::ReadOnly,
                needs_attempted_count: false,
                has_row_lock: false,
            }),
        };
        let out1 = pool
            .query_pipeline_with_probes_and_traces(&[item1], &[])
            .await
            .unwrap();
        assert!(matches!(out1[0].1, WireProbeOutcome::Error(ref m) if m.contains("0 rows")));

        // Verify PoolMode::Transaction rejects temp_init_key in PgTx::query_pipeline_with_probes
        let mut tx_bad = pool.begin(TxOptions::default()).await.unwrap();
        let mut temp_q = CompiledQuery::from_ddl_sql(
            "CREATE TEMP TABLE t (id INT)".into(),
            Some("temp_t".into()),
        );
        let pe = tx_bad
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: temp_q.clone(),
                    probe: None,
                }],
                false,
                &[],
            )
            .await
            .unwrap_err();
        assert!(pe.error.to_string().contains("ON COMMIT DELETE ROWS"));
        drop(tx_bad);

        // Run a plain DDL inside PgTx::query_pipeline_with_probes(..., commit=true)
        temp_q.temp_init_key = None;
        let mut tx_ok = pool.begin(TxOptions::default()).await.unwrap();
        let res_tx = tx_ok
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: temp_q,
                    probe: None,
                }],
                true,
                &[],
            )
            .await
            .unwrap();
        assert_eq!(res_tx.len(), 1);

        let mut ql = simple_select_query("SELECT 'locked'");
        ql.statement_timeout_ms = Some(250);
        let lock_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
            timing: ProbeTiming::ReadOnly,
            needs_attempted_count: false,
            has_row_lock: true,
        };
        let (mut st, out_s) = pool
            .open_stream_with_probe_and_traces(&ql, &lock_probe, 10, &[])
            .await
            .unwrap();
        assert_eq!(
            out_s,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );
        let _ = st.next_batch().await.unwrap();
        assert!(st.next_batch().await.unwrap().is_none());
        srv.await.unwrap();
    });
}

async fn read_wave_parses(stream: &mut TcpStream) -> Vec<(String, String)> {
    let mut parses = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        if tag == b'P' {
            let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
            if parts.len() >= 2 {
                parses.push((
                    String::from_utf8_lossy(parts[0]).into_owned(),
                    String::from_utf8_lossy(parts[1]).into_owned(),
                ));
            }
        } else if tag == b'Q' {
            let trimmed = body.split(|&b| b == 0).next().unwrap_or(&[]);
            parses.push((String::new(), String::from_utf8_lossy(trimmed).into_owned()));
            break;
        } else if tag == b'S' {
            break;
        }
    }
    parses
}

#[test]
fn probed_mixed_begin_deferred_commit_partial_probes_and_observability() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: Mixed [probed ReadOnly SELECT, probe=None SELECT FOR UPDATE] -> plain BEGIN!
            let sqls1 = read_wave_sqls(&mut s).await;
            assert_eq!(sqls1[0], "BEGIN");
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_select_text_ok(&mut r1, "a");
            push_cmd_ok(&mut r1, "SAVEPOINT");
            push_probe_ok(&mut r1, &[true, false], None);
            push_cmd_ok(&mut r1, "RELEASE");
            push_select_text_ok(&mut r1, "b");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: PgTx deferred COMMIT failure -> VisibleControl stmt_index=None + completed_probes
            let _sqls2 = read_wave_sqls(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_select_text_ok(&mut r2, "sel");
            push_cmd_ok(&mut r2, "SAVEPOINT");
            push_probe_ok(&mut r2, &[true], None);
            push_cmd_ok(&mut r2, "RELEASE");
            push_cmd_ok(&mut r2, "INSERT 0 1");
            r2.extend_from_slice(&error_frame("23503", "deferred fk violation"));
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: WrapperControl failure (BEGIN fails on standalone pool) -> stmt_index=None
            let _sqls3 = read_wave_sqls(&mut s).await;
            let mut r3 = Vec::new();
            r3.extend_from_slice(&error_frame("25006", "wrapper begin failed"));
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();

            // Wave 4: Direct pool query with statement_timeout_ms isolated to UserExec only + ReadOnly probe error recovery
            let sqls4a = read_wave_sqls(&mut s).await;
            assert_eq!(sqls4a[0], "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
            assert!(sqls4a[1].contains("statement_timeout"));
            assert_eq!(sqls4a[2], "SELECT 'to_ok'");
            assert!(sqls4a[3].contains("pgdorm._prev_st"));
            assert_eq!(sqls4a[4], "SAVEPOINT _pgdorm_cov");
            let mut r4a = Vec::new();
            push_cmd_ok(&mut r4a, "BEGIN");
            push_cmd_ok(&mut r4a, "SELECT 1"); // save timeout
            push_select_text_ok(&mut r4a, "to_ok");
            push_cmd_ok(&mut r4a, "SELECT 1"); // restore timeout before shadow probe!
            push_cmd_ok(&mut r4a, "SAVEPOINT");
            r4a.extend_from_slice(&error_frame("22012", "probe timeout err"));
            r4a.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r4a).await.unwrap();

            let _sqls4b = read_wave_sqls(&mut s).await;
            let mut r4b = Vec::new();
            push_cmd_ok(&mut r4b, "ROLLBACK");
            push_cmd_ok(&mut r4b, "RELEASE");
            r4b.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r4b).await.unwrap();

            // Wave 4c emits COMMIT only (restore timeout already ran before SAVEPOINT!)
            let sqls4c = read_wave_sqls(&mut s).await;
            assert_eq!(sqls4c, vec!["COMMIT"]);
            let mut r4c = Vec::new();
            push_cmd_ok(&mut r4c, "COMMIT");
            r4c.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r4c).await.unwrap();

            // Wave 5: PgTx partial failure with skipped temp_init_key at index 0 remaps user_idx
            // First tx initializes temp_k and commits.
            let _sqls5a = read_wave_sqls(&mut s).await;
            let mut r5a = Vec::new();
            push_cmd_ok(&mut r5a, "BEGIN");
            push_cmd_ok(&mut r5a, "CREATE TABLE");
            push_cmd_ok(&mut r5a, "COMMIT");
            r5a.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r5a).await.unwrap();

            // Second tx skips idx 0 (temp_k), runs idx 1 (probed SELECT), fails at idx 2 (dup INSERT)
            let _sqls5b = read_wave_sqls(&mut s).await;
            let mut r5b = Vec::new();
            push_cmd_ok(&mut r5b, "BEGIN");
            push_select_text_ok(&mut r5b, "kept");
            push_cmd_ok(&mut r5b, "SAVEPOINT");
            push_probe_ok(&mut r5b, &[false, true], None);
            push_cmd_ok(&mut r5b, "RELEASE");
            r5b.extend_from_slice(&error_frame("23505", "dup key"));
            r5b.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r5b).await.unwrap();

            // Tx rollback on drop/explicit rollback
            let _sqls5c = read_wave_sqls(&mut s).await;
            let mut r5c = Vec::new();
            push_cmd_ok(&mut r5c, "ROLLBACK");
            r5c.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r5c).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        let ro_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true, false]".into(), vec![], vec![], false),
            timing: ProbeTiming::ReadOnly,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let mixed = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'a'"),
                probe: Some(ro_probe.clone()),
            },
            ProbedQuery {
                query: simple_select_query("SELECT 'b' FOR UPDATE"),
                probe: None,
            },
        ];
        let res1 = pool
            .query_pipeline_with_probes_and_traces(&mixed, &[])
            .await
            .unwrap();
        assert_eq!(res1.len(), 2);

        // Deferred COMMIT failure in PgTx: stmt_index == None and completed_probes preserved
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let deferred_items = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'sel'"),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
            ProbedQuery {
                query: compile_raw("INSERT INTO r VALUES (1)".into(), vec![], vec![], false),
                probe: None,
            },
        ];
        let pe = tx
            .query_pipeline_with_probes_and_traces(&deferred_items, true, &[])
            .await
            .unwrap_err();
        assert!(
            matches!(pe.error, WireError::Postgres(ref pg) if pg.sqlstate == "23503" && pg.stmt_index.is_none())
        );
        assert_eq!(pe.completed_probes.len(), 2);
        assert_eq!(pe.completed_probes[0].user_idx, 0);
        assert_eq!(
            pe.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );
        assert_eq!(pe.completed_probes[1].user_idx, 1);
        assert_eq!(pe.completed_probes[1].rows_affected, Some(1));
        drop(tx);

        // WrapperControl failure -> stmt_index == None
        let pe_wrap = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: simple_select_query("SELECT 'x'"),
                    probe: Some(ro_probe.clone()),
                }],
                &[],
            )
            .await
            .unwrap_err();
        assert!(matches!(pe_wrap.error, WireError::Postgres(ref pg) if pg.stmt_index.is_none()));

        // Direct pool query with statement_timeout_ms: 5 visible statements (BEGIN, save, SELECT, restore, COMMIT)
        let before_events = tr.snapshot().len();
        let before_q = pool.stats().queries_executed;
        let mut q_to = simple_select_query("SELECT 'to_ok'");
        q_to.statement_timeout_ms = Some(500);
        let out_to = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: q_to,
                    probe: Some(ro_probe),
                }],
                &[],
            )
            .await
            .unwrap();
        assert!(matches!(out_to[0].1, WireProbeOutcome::Error(_)));
        let after_events = tr.snapshot();
        assert_eq!(after_events.len(), before_events + 1);
        assert_eq!(after_events.last().unwrap().statements.len(), 5);
        assert_eq!(pool.stats().queries_executed - before_q, 5);

        // PgTx partial failure with skipped temp_init_key at index 0 remaps completed user_idx to 1
        let temp_q = CompiledQuery::from_ddl_sql(
            "CREATE TEMP TABLE stg (id INT) ON COMMIT DELETE ROWS".into(),
            Some("temp_k".into()),
        );
        let mut tx_init = pool.begin(TxOptions::default()).await.unwrap();
        tx_init
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: temp_q.clone(),
                    probe: None,
                }],
                true,
                &[],
            )
            .await
            .unwrap();

        let mut tx_part = pool.begin(TxOptions::default()).await.unwrap();
        let part_items = vec![
            ProbedQuery {
                query: temp_q,
                probe: None,
            },
            ProbedQuery {
                query: simple_select_query("SELECT 'kept'"),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw(
                        "SELECT ARRAY[false, true]".into(),
                        vec![],
                        vec![],
                        false,
                    ),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
            ProbedQuery {
                query: compile_raw("INSERT INTO dup VALUES (1)".into(), vec![], vec![], false),
                probe: None,
            },
        ];
        let pe_part = tx_part
            .query_pipeline_with_probes_and_traces(&part_items, false, &[])
            .await
            .unwrap_err();
        assert!(
            matches!(pe_part.error, WireError::Postgres(ref pg) if pg.sqlstate == "23505" && pg.stmt_index == Some(2))
        );
        assert_eq!(pe_part.completed_probes.len(), 1);
        assert_eq!(pe_part.completed_probes[0].user_idx, 1);
        assert_eq!(
            pe_part.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![false, true],
                attempted_rows: None,
            }
        );
        tx_part.rollback_with_traces(&[]).await.unwrap();
        srv.await.unwrap();
    });
}

#[test]
fn probed_transaction_pool_mode_observability_and_0a000_unnamed_recovery() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: PoolMode::Transaction + search_path -> parses named s1 (set_config) & s2 (SELECT)
            let p1 = read_wave_parses(&mut s).await;
            assert_eq!(p1[0].1, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
            assert!(!p1[1].0.is_empty());
            assert!(!p1[2].0.is_empty());
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1"); // search_path
            push_select_text_ok(&mut r1, "v1");
            push_cmd_ok(&mut r1, "SAVEPOINT");
            push_probe_ok(&mut r1, &[true], None);
            push_cmd_ok(&mut r1, "RELEASE");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Cached s1 + s2 hit PgBouncer stale plan 0A000 on SELECT!
            let _p2 = read_wave_parses(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            // Cached set_config under PoolMode::Transaction sends Bind + Describe(P) + Execute + Close(P)
            put_msg(&mut r2, b'2', &[]);
            put_msg(&mut r2, b'n', &[]);
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            // Cached SELECT hits 0A000
            r2.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "cached plan must not change result type",
                "RevalidateCachedQuery",
            ));
            r2.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r2).await.unwrap();

            // Rollback wrapper tx
            let rb = read_wave_parses(&mut s).await;
            assert_eq!(rb[0].1, "ROLLBACK");
            let mut r_rb = Vec::new();
            r_rb.extend_from_slice(&command_complete_frame("ROLLBACK"));
            r_rb.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r_rb).await.unwrap();

            // Wave 3: Retry MUST queue Close(S) for evicted s1 & s2 in the same flush and parse
            // unnamed "" for both set_config and SELECT!
            let p3 = read_wave_parses(&mut s).await;
            assert_eq!(p3[1].0, "");
            assert_eq!(p3[2].0, "");
            assert_eq!(p3[2].1, "SELECT 'after_alter'");
            let mut r3 = Vec::new();
            put_msg(&mut r3, b'3', &[]);
            put_msg(&mut r3, b'3', &[]);
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "SELECT 1");
            push_select_text_ok(&mut r3, "v2");
            push_cmd_ok(&mut r3, "SAVEPOINT");
            push_probe_ok(&mut r3, &[true], None);
            push_cmd_ok(&mut r3, "RELEASE");
            push_cmd_ok(&mut r3, "COMMIT");
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("core".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        let mut q = simple_select_query("SELECT 'after_alter'");
        q.shape_hash = 0xCAFE_BABE_0001;
        q.is_safe_to_cache_prepared = true;
        let item = ProbedQuery {
            query: q,
            probe: Some(ProbeSpec {
                probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                timing: ProbeTiming::ReadOnly,
                needs_attempted_count: false,
                has_row_lock: false,
            }),
        };

        // First call: 4 visible statements (BEGIN, set_config, SELECT, COMMIT)
        let out1 = pool
            .query_pipeline_with_probes_and_traces(std::slice::from_ref(&item), &[])
            .await
            .unwrap();
        assert_eq!(
            out1[0].0.rows[0].decode_col(0).unwrap(),
            Value::Text("v1".into())
        );
        let events1 = tr.snapshot();
        assert_eq!(events1.len(), 1);
        assert_eq!(events1[0].statements.len(), 4);
        assert_eq!(pool.stats().queries_executed, 4);

        // Second call: hits 0A000, pins unnamed, retries, and succeeds!
        let out2 = pool
            .query_pipeline_with_probes_and_traces(&[item], &[])
            .await
            .unwrap();
        assert_eq!(
            out2[0].0.rows[0].decode_col(0).unwrap(),
            Value::Text("v2".into())
        );
        assert_eq!(
            out2[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );
        srv.await.unwrap();
    });
}

#[test]
fn probed_aborted_tx_savepoint_remap_recovery_salvage_and_before_timeout_isolation() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();

        let srv = tokio::spawn(async move {
            // Conn 1: aborted-tx 25P02 short-circuit (BeforeMain DML + stream), BeforeMain timeout isolation,
            // and mid-pipeline ProbeSavepoint / ProbeRelease error remapping.
            let (mut s1, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s1).await;
            write_handshake(&mut s1, "19.0").await;

            // Wave 1a: BEGIN + failing SELECT puts tx into aborted state (b'E').
            let _sqls1a = read_wave_sqls(&mut s1).await;
            let mut r1a = Vec::new();
            push_cmd_ok(&mut r1a, "BEGIN");
            r1a.extend_from_slice(&error_frame("22012", "division by zero"));
            r1a.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r1a).await.unwrap();

            // Wave 1b: BeforeMain DML inside aborted tx MUST skip SAVEPOINT _pgdorm_cov completely!
            let sqls1b = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls1b, vec!["UPDATE room SET capacity = 1"]);
            let mut r1b = Vec::new();
            r1b.extend_from_slice(&error_frame(
                "25P02",
                "current transaction is aborted, commands ignored until end of transaction block",
            ));
            r1b.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r1b).await.unwrap();

            // Wave 1c: tx.start_stream_with_probe inside aborted tx skips silent savepoint probe!
            let sqls1c = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls1c, vec!["SELECT 'stream_after_abort'"]);
            let mut r1c = Vec::new();
            r1c.extend_from_slice(&error_frame(
                "25P02",
                "current transaction is aborted, commands ignored until end of transaction block",
            ));
            r1c.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r1c).await.unwrap();

            // Rollback aborted tx.
            let _rb1 = read_wave_sqls(&mut s1).await;
            let mut r_rb1 = Vec::new();
            push_cmd_ok(&mut r_rb1, "ROLLBACK");
            r_rb1.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&r_rb1).await.unwrap();

            // Wave 2: BeforeMain DML with statement_timeout_ms runs probe triplet BEFORE save_timeout!
            let sqls2 = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls2[0], "BEGIN");
            assert_eq!(sqls2[1], "SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls2[2], "SELECT ARRAY[true]");
            assert_eq!(sqls2[3], "RELEASE SAVEPOINT _pgdorm_cov");
            assert!(sqls2[4].contains("statement_timeout"));
            assert_eq!(sqls2[5], "UPDATE room SET capacity = 2");
            assert!(sqls2[6].contains("pgdorm._prev_st"));
            assert_eq!(sqls2[7], "COMMIT");
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_cmd_ok(&mut r2, "SAVEPOINT");
            push_probe_ok(&mut r2, &[true], None);
            push_cmd_ok(&mut r2, "RELEASE");
            push_cmd_ok(&mut r2, "SELECT 1");
            push_cmd_ok(&mut r2, "UPDATE 1");
            push_cmd_ok(&mut r2, "SELECT 1");
            push_cmd_ok(&mut r2, "COMMIT");
            r2.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&r2).await.unwrap();

            // Wave 3: Mid-pipeline ProbeRelease failure remaps sql/op_tag/stmt_index to user query!
            let sqls3 = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls3[0], "BEGIN");
            assert_eq!(sqls3[3], "RELEASE SAVEPOINT _pgdorm_cov");
            let mut r3 = Vec::new();
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "SAVEPOINT");
            push_probe_ok(&mut r3, &[true], None);
            r3.extend_from_slice(&error_frame(
                "57014",
                "canceling statement due to user request",
            ));
            r3.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r3).await.unwrap();

            // Wrapper rollback after Wave 3 error.
            let _rb3 = read_wave_sqls(&mut s1).await;
            let mut r_rb3 = Vec::new();
            push_cmd_ok(&mut r_rb3, "ROLLBACK");
            r_rb3.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&r_rb3).await.unwrap();

            // Wave 4: ProbeExec fails on stmt 1 after stmt 0 completed, AND recover_cov_savepoint
            // fails with disconnect -> must salvage stmt 0's completed probe + fire hooks!
            let _sqls4a = read_wave_sqls(&mut s1).await;
            let mut r4a = Vec::new();
            push_cmd_ok(&mut r4a, "BEGIN");
            push_select_text_ok(&mut r4a, "ok0");
            push_cmd_ok(&mut r4a, "SAVEPOINT");
            push_probe_ok(&mut r4a, &[true, false], None);
            push_cmd_ok(&mut r4a, "RELEASE");
            push_select_text_ok(&mut r4a, "ok1");
            push_cmd_ok(&mut r4a, "SAVEPOINT");
            r4a.extend_from_slice(&error_frame("22012", "probe1 boom"));
            r4a.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r4a).await.unwrap();

            // Recovery wave (`ROLLBACK TO SAVEPOINT _pgdorm_cov`) fails with PG error + disconnect!
            let sqls4b = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls4b[0], "ROLLBACK TO SAVEPOINT _pgdorm_cov");
            drop(s1);
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        // 1) Aborted-tx 25P02: BeforeMain DML & tx.start_stream_with_probe never leak _pgdorm_cov!
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let _ = tx
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: simple_select_query("SELECT 1 / 0"),
                    probe: None,
                }],
                false,
                &[],
            )
            .await
            .unwrap_err();

        let mut upd_q = compile_raw("UPDATE room SET capacity = 1".into(), vec![], vec![], false);
        upd_q.op_tag = Some("safety.aborted_upd".into());
        let before_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
            timing: ProbeTiming::BeforeMain,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let pe_abort = tx
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: upd_q,
                    probe: Some(before_probe.clone()),
                }],
                false,
                &[],
            )
            .await
            .unwrap_err();
        match pe_abort.error {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "25P02");
                assert_eq!(pg.op_tag.as_deref(), Some("safety.aborted_upd"));
                assert_eq!(pg.sql.as_deref(), Some("UPDATE room SET capacity = 1"));
                assert_eq!(pg.stmt_index, None);
            }
            other => panic!("expected Postgres 25P02, got {other:?}"),
        }

        let mut stream_q = simple_select_query("SELECT 'stream_after_abort'");
        stream_q.op_tag = Some("safety.aborted_stream".into());
        let stream_outcome = tx
            .start_stream_with_probe_and_traces(
                &stream_q,
                &ProbeSpec {
                    probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                },
                &[],
            )
            .await
            .unwrap();
        assert_eq!(stream_outcome, WireProbeOutcome::Skipped);
        let stream_err = tx.next_stream_batch(10).await.unwrap_err();
        match stream_err {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "25P02");
                assert!(pg.sql.as_deref().is_none_or(|s| !s.contains("_pgdorm_cov")));
                assert_eq!(pg.stmt_index, None);
            }
            other => panic!("expected Postgres 25P02 on stream, got {other:?}"),
        }
        tx.rollback_with_traces(&[]).await.unwrap();

        // 2) BeforeMain DML with statement_timeout_ms brackets ONLY UserExec!
        let mut upd_to = compile_raw("UPDATE room SET capacity = 2".into(), vec![], vec![], false);
        upd_to.statement_timeout_ms = Some(25);
        let out2 = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: upd_to,
                    probe: Some(before_probe.clone()),
                }],
                &[],
            )
            .await
            .unwrap();
        assert_eq!(out2[0].0.rows_affected, 1);
        assert_eq!(
            out2[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );

        // 3) ProbeRelease failure remaps sql/op_tag/stmt_index to user item (never leaks _pgdorm_cov).
        let mut upd_rel = compile_raw("UPDATE room SET capacity = 3".into(), vec![], vec![], false);
        upd_rel.op_tag = Some("safety.rel_cancel".into());
        let pe_rel = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: upd_rel,
                    probe: Some(before_probe),
                }],
                &[],
            )
            .await
            .unwrap_err();
        match pe_rel.error {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "57014");
                assert_eq!(pg.op_tag.as_deref(), Some("safety.rel_cancel"));
                assert_eq!(pg.sql.as_deref(), Some("UPDATE room SET capacity = 3"));
                assert_eq!(pg.stmt_index, None);
            }
            other => panic!("expected Postgres 57014, got {other:?}"),
        }

        // 4) recover_cov_savepoint failure salvages earlier completed probes and fires hooks!
        let events_before = tr.snapshot().len();
        let ro_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true, false]".into(), vec![], vec![], false),
            timing: ProbeTiming::ReadOnly,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let pe_rec = pool
            .query_pipeline_with_probes_and_traces(
                &[
                    ProbedQuery {
                        query: simple_select_query("SELECT 'ok0'"),
                        probe: Some(ro_probe.clone()),
                    },
                    ProbedQuery {
                        query: simple_select_query("SELECT 'ok1'"),
                        probe: Some(ro_probe),
                    },
                ],
                &[],
            )
            .await
            .unwrap_err();
        assert_eq!(pe_rec.completed_probes.len(), 2);
        assert_eq!(pe_rec.completed_probes[0].user_idx, 0);
        assert_eq!(
            pe_rec.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![true, false],
                attempted_rows: None,
            }
        );
        assert_eq!(pe_rec.completed_probes[1].user_idx, 1);
        assert!(matches!(
            pe_rec.completed_probes[1].outcome,
            WireProbeOutcome::Error(_)
        ));
        let events_after = tr.snapshot();
        assert_eq!(events_after.len(), events_before + 1);
        assert!(events_after.last().unwrap().error_message.is_some());

        srv.await.unwrap();
    });
}

#[test]
fn non_revalidate_0a000_does_not_retry_or_pin_unnamed() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let waves = Arc::new(AtomicUsize::new(0));
        let waves_srv = Arc::clone(&waves);

        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;

            // Wave 1: Warm the statement cache for the query shape.
            let tags1 = read_until_sync(&mut s).await;
            assert!(tags1.contains(&b'P'));
            waves_srv.fetch_add(1, Ordering::SeqCst);
            let mut ok1 = Vec::new();
            put_msg(&mut ok1, b'1', &[]);
            put_msg(&mut ok1, b't', &0i16.to_be_bytes());
            ok1.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut ok1, b'2', &[]);
            ok1.extend_from_slice(&data_row_int8_text(1, "ok"));
            ok1.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut ok1, b'3', &[]);
            ok1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&ok1).await.unwrap();

            // Wave 2: Return a non-RevalidateCachedQuery 0A000 error; client MUST NOT close or retry.
            let tags2 = read_until_sync(&mut s).await;
            assert!(
                !tags2.contains(&b'P'),
                "second call must reuse cached statement"
            );
            waves_srv.fetch_add(1, Ordering::SeqCst);
            let mut err_resp = Vec::new();
            err_resp.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "cannot truncate a table referenced in a foreign key constraint",
                "ExecuteTruncateGuts",
            ));
            err_resp.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&err_resp).await.unwrap();

            // Wave 3: Subsequent call must STILL reuse cached named statement (not evicted/pinned unnamed).
            let tags3 = read_until_sync(&mut s).await;
            assert_eq!(
                tags3,
                vec![b'B', b'D', b'E', b'C', b'S'],
                "non-revalidate 0A000 must reuse cached named statement without Parse/Close(S)"
            );
            waves_srv.fetch_add(1, Ordering::SeqCst);
            let mut ok3 = Vec::new();
            put_msg(&mut ok3, b'2', &[]);
            ok3.extend_from_slice(&data_row_int8_text(2, "still-cached"));
            ok3.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut ok3, b'3', &[]);
            ok3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&ok3).await.unwrap();
        });

        let mut cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        cfg.pool_mode = PoolMode::Transaction;
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let q = simple_select_query("SELECT id, name FROM guest");

        let r1 = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r1.rows[0].decode_col(0).unwrap(), Value::Int8(1));

        let err = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .unwrap_err();
        match err {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "0A000");
                assert_eq!(pg.routine.as_deref(), Some("ExecuteTruncateGuts"));
            }
            other => panic!("expected 0A000 Postgres error, got {other:?}"),
        }
        assert_eq!(waves.load(Ordering::SeqCst), 2, "must not retry in wave 2");

        let r3 = conn
            .query_compiled(&q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r3.rows[0].decode_col(0).unwrap(), Value::Int8(2));
        assert_eq!(waves.load(Ordering::SeqCst), 3);
        srv.await.unwrap();
    });
}

async fn read_pg_msg(s: &mut TcpStream) -> Option<(u8, Vec<u8>)> {
    let mut hdr = [0u8; 5];
    if s.read_exact(&mut hdr).await.is_err() {
        return None;
    }
    let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
    let mut body = vec![0u8; len.saturating_sub(4)];
    if !body.is_empty() && s.read_exact(&mut body).await.is_err() {
        return None;
    }
    Some((hdr[0], body))
}

async fn accept_and_handshake(listener: &TcpListener) -> TcpStream {
    let (mut s, _) = listener.accept().await.unwrap();
    let _ = read_startup(&mut s).await;
    let mut greet = Vec::new();
    greet.extend_from_slice(&auth_ok_frame());
    greet.extend_from_slice(&param_status_frame("server_version", "19.0"));
    greet.extend_from_slice(&backend_key_frame(1234, 5678));
    greet.extend_from_slice(&ready_frame(b'I'));
    s.write_all(&greet).await.unwrap();
    s
}

#[test]
fn pool_and_tx_fail_closed_guardrails() {
    block_on(async {
        let cfg = PgConfig::from_dsn("postgresql://u:p@127.0.0.1:1/db", None).unwrap();

        assert!(PgPool::connect(cfg.clone(), 0)
            .await
            .is_err_and(|e| e.to_string().contains("max_size must be >= 1")));
        assert!(PgPool::connect(cfg.clone().with_prepare_threshold(0), 2)
            .await
            .is_err_and(|e| e.to_string().contains("prepare_threshold must be >= 1")));

        let noop_hook: pgdorm_wire::AfterConnectHook = Arc::new(|c| Box::pin(async move { Ok(c) }));
        assert!(PgPool::connect_with_hook(
            cfg.with_pool_mode(PoolMode::Transaction),
            2,
            Some(noop_hook),
        )
        .await
        .is_err_and(|e| e.to_string().contains("after_connect")));

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&listener).await;
            // Answer BEGIN + COMMIT pipeline
            while let Some((tag, _)) = read_pg_msg(&mut s).await {
                if tag == b'S' {
                    let mut resp = Vec::new();
                    resp.extend_from_slice(&[b'1', 0, 0, 0, 4]);
                    resp.extend_from_slice(&[b'2', 0, 0, 0, 4]);
                    resp.extend_from_slice(&command_complete_frame("BEGIN"));
                    resp.extend_from_slice(&[b'3', 0, 0, 0, 4]);
                    resp.extend_from_slice(&[b'1', 0, 0, 0, 4]);
                    resp.extend_from_slice(&[b'2', 0, 0, 0, 4]);
                    resp.extend_from_slice(&command_complete_frame("COMMIT"));
                    resp.extend_from_slice(&[b'3', 0, 0, 0, 4]);
                    resp.extend_from_slice(&ready_frame(b'I'));
                    s.write_all(&resp).await.unwrap();
                    break;
                }
            }
        });

        let pool_cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(pool_cfg, 2).await.unwrap();

        let bad_defer = TxOptions {
            deferrable: true,
            ..TxOptions::default()
        };
        assert!(pool
            .begin(bad_defer)
            .await
            .is_err_and(|e| e.to_string().contains("deferrable=true")));

        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        tx.query_pipeline_with_traces(&[], true, &[]).await.unwrap();
        assert!(tx
            .query_pipeline_with_traces(&[], false, &[])
            .await
            .is_err_and(|e| e.to_string().contains("already finished")));
        assert!(tx
            .query_pipeline_with_probes_and_traces(&[], false, &[])
            .await
            .is_err_and(|e| e.error.to_string().contains("already finished")));
        assert!(tx
            .savepoint_with_traces(&[])
            .await
            .is_err_and(|e| e.to_string().contains("already finished")));

        pool.close();
        srv.await.unwrap();
    });
}

#[test]
fn listener_shutdown_terminate_unlisten_all_and_auto_reconnect() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let saw_terminate = Arc::new(AtomicBool::new(false));
        let saw_unlisten_all = Arc::new(AtomicBool::new(false));
        let saw_relisten = Arc::new(AtomicBool::new(false));
        let term_flag = Arc::clone(&saw_terminate);
        let unlisten_flag = Arc::clone(&saw_unlisten_all);
        let relisten_flag = Arc::clone(&saw_relisten);

        let srv = tokio::spawn(async move {
            // Conn 0: initial pool startup connection (held open until dropped)
            let _pool_conn = accept_and_handshake(&tcp).await;

            // Conn 1: first listener (auto_reconnect=true), accepts LISTEN, sends one note, drops!
            let mut s1 = accept_and_handshake(&tcp).await;
            let (tag, body) = read_pg_msg(&mut s1).await.unwrap();
            assert_eq!(tag, b'Q');
            assert!(String::from_utf8_lossy(&body).contains("LISTEN"));
            let mut ack = Vec::new();
            ack.extend_from_slice(&command_complete_frame("LISTEN"));
            ack.extend_from_slice(&ready_frame(b'I'));
            ack.extend_from_slice(&notification_frame(10, "orders", "before-drop"));
            s1.write_all(&ack).await.unwrap();
            // Wait briefly for client to read, then abruptly drop connection 1
            tokio::time::sleep(Duration::from_millis(30)).await;
            drop(s1);

            // Conn 2: reconnected listener, verifies re-issued LISTEN, sends 2 notes, UNLISTEN *, Terminate
            let mut s2 = accept_and_handshake(&tcp).await;
            let (tag, body) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(tag, b'Q');
            if String::from_utf8_lossy(&body).contains("LISTEN") {
                relisten_flag.store(true, Ordering::SeqCst);
            }
            let mut ack2 = Vec::new();
            ack2.extend_from_slice(&command_complete_frame("LISTEN"));
            ack2.extend_from_slice(&ready_frame(b'I'));
            ack2.extend_from_slice(&notification_frame(11, "orders", "after-reconnect-1"));
            ack2.extend_from_slice(&notification_frame(11, "orders", "after-reconnect-2"));
            s2.write_all(&ack2).await.unwrap();

            // Handle UNLISTEN * and Terminate ('X')
            while let Some((tag, body)) = read_pg_msg(&mut s2).await {
                if tag == b'Q' {
                    let sql = String::from_utf8_lossy(&body);
                    if sql.contains("UNLISTEN *") {
                        unlisten_flag.store(true, Ordering::SeqCst);
                    }
                    let mut r = Vec::new();
                    r.extend_from_slice(&command_complete_frame("UNLISTEN"));
                    r.extend_from_slice(&ready_frame(b'I'));
                    s2.write_all(&r).await.unwrap();
                } else if tag == b'X' {
                    term_flag.store(true, Ordering::SeqCst);
                    break;
                }
            }

            // Conn 3: second listener testing pool.close() waking blocked recv()
            let mut s3 = accept_and_handshake(&tcp).await;
            let (tag, _) = read_pg_msg(&mut s3).await.unwrap();
            assert_eq!(tag, b'Q');
            let mut ack3 = Vec::new();
            ack3.extend_from_slice(&command_complete_frame("LISTEN"));
            ack3.extend_from_slice(&ready_frame(b'I'));
            s3.write_all(&ack3).await.unwrap();
            let _ = read_pg_msg(&mut s3).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();

        let mut listener = pool.listen(&["orders".to_owned()], true).await.unwrap();
        let first = listener.recv(Some(2_000)).await.unwrap().unwrap();
        assert_eq!(first.payload, "before-drop");
        assert!(!first.reconnected);

        let second = listener.recv(Some(2_000)).await.unwrap().unwrap();
        assert_eq!(second.payload, "after-reconnect-1");
        assert!(second.reconnected);

        let third = listener.recv(Some(2_000)).await.unwrap().unwrap();
        assert_eq!(third.payload, "after-reconnect-2");
        assert!(!third.reconnected);

        listener.unlisten_all().await.unwrap();
        listener.close().await;

        // Second listener wakes cleanly when pool.close() fires while recv() is blocked
        let mut wake_listener = pool.listen(&["wake_ch".to_owned()], false).await.unwrap();
        let pool_closer = pool.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(30)).await;
            pool_closer.close();
        });
        assert_eq!(wake_listener.recv(Some(5_000)).await.unwrap(), None);
        // Subsequent recv after shutdown returns None immediately
        assert_eq!(wake_listener.recv(None).await.unwrap(), None);
        wake_listener.close().await;

        srv.await.unwrap();
        assert!(saw_relisten.load(Ordering::SeqCst));
        assert!(saw_unlisten_all.load(Ordering::SeqCst));
        assert!(saw_terminate.load(Ordering::SeqCst));
    });
}

#[test]
fn listener_auto_reconnects_on_fatal_57p01_and_surfaces_non_fatal_pg_errors() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();

        let srv = tokio::spawn(async move {
            let _pool_conn = accept_and_handshake(&tcp).await;

            // Conn 1: accepts LISTEN, sends FATAL 57P01 (admin_shutdown) before closing TCP
            let mut s1 = accept_and_handshake(&tcp).await;
            let (tag, _) = read_pg_msg(&mut s1).await.unwrap();
            assert_eq!(tag, b'Q');
            let mut ack1 = Vec::new();
            ack1.extend_from_slice(&command_complete_frame("LISTEN"));
            ack1.extend_from_slice(&ready_frame(b'I'));
            ack1.extend_from_slice(&error_frame(
                "57P01",
                "terminating connection due to administrator command",
            ));
            s1.write_all(&ack1).await.unwrap();
            drop(s1);

            // Conn 2: reconnected listener re-issues LISTEN, receives a note, then a non-fatal 42601 error
            let mut s2 = accept_and_handshake(&tcp).await;
            let (tag, body) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(tag, b'Q');
            assert!(String::from_utf8_lossy(&body).contains("LISTEN"));
            let mut ack2 = Vec::new();
            ack2.extend_from_slice(&command_complete_frame("LISTEN"));
            ack2.extend_from_slice(&ready_frame(b'I'));
            ack2.extend_from_slice(&notification_frame(21, "failover", "recovered"));
            ack2.extend_from_slice(&error_frame("42601", "syntax error"));
            s2.write_all(&ack2).await.unwrap();
            let _ = read_pg_msg(&mut s2).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();

        let mut listener = pool.listen(&["failover".to_owned()], true).await.unwrap();
        let note = listener.recv(Some(3_000)).await.unwrap().unwrap();
        assert_eq!(note.payload, "recovered");
        assert!(note.reconnected);

        // Non-connection PG errors (e.g. 42601) must surface immediately rather than reconnecting
        let err = listener.recv(Some(2_000)).await.unwrap_err();
        assert!(err.to_string().contains("42601"), "unexpected error: {err}");

        listener.close().await;
        pool.close();
        srv.await.unwrap();
    });
}

#[test]
fn cloud_resilience_terminate_shrink_57p03_backoff_closed_pool_and_cold_result_formats() {
    let rt = tokio::runtime::Runtime::new().unwrap();
    rt.block_on(async {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use std::sync::Arc;

        // 1) Startup 57P03 transient recovery (2x 57P03, then PG 19 ready) + Terminate ('X') +
        //    Bare REPACK (CONCURRENTLY) + cold result_formats + >256 KiB buffer shrink + closed pool.
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let attempts = Arc::new(AtomicUsize::new(0));
        let terminates = Arc::new(AtomicUsize::new(0));
        let simple_sqls = Arc::new(parking_lot::Mutex::new(Vec::<String>::new()));
        let bind_rfmts = Arc::new(parking_lot::Mutex::new(Vec::<Vec<i16>>::new()));

        let attempts_c = Arc::clone(&attempts);
        let terminates_c = Arc::clone(&terminates);
        let simple_sqls_c = Arc::clone(&simple_sqls);
        let bind_rfmts_c = Arc::clone(&bind_rfmts);
        let srv = tokio::spawn(async move {
            loop {
                let Ok((mut s, _)) = listener.accept().await else {
                    break;
                };
                let att = Arc::clone(&attempts_c);
                let term = Arc::clone(&terminates_c);
                let sqls = Arc::clone(&simple_sqls_c);
                let rfmts = Arc::clone(&bind_rfmts_c);
                tokio::spawn(async move {
                    let mut len_buf = [0u8; 4];
                    if s.read_exact(&mut len_buf).await.is_err() {
                        return;
                    }
                    let len = u32::from_be_bytes(len_buf) as usize;
                    let mut body = vec![0u8; len.saturating_sub(4)];
                    if s.read_exact(&mut body).await.is_err() {
                        return;
                    }
                    // Reject first 2 startups with 57P03 (cannot_connect_now)
                    if att.fetch_add(1, Ordering::AcqRel) < 2 {
                        let _ = s
                            .write_all(&error_frame("57P03", "the database system is starting up"))
                            .await;
                        return;
                    }
                    let mut hs = Vec::new();
                    put_msg(&mut hs, b'R', &0i32.to_be_bytes());
                    put_msg(&mut hs, b'S', b"server_version\x0019.0\0");
                    put_msg(&mut hs, b'K', &[0, 0, 0, 1, 0, 0, 0, 2]);
                    hs.extend_from_slice(&ready_frame(b'I'));
                    if s.write_all(&hs).await.is_err() {
                        return;
                    }
                    let mut last_sql = String::new();
                    loop {
                        let mut hdr = [0u8; 5];
                        if s.read_exact(&mut hdr).await.is_err() {
                            break;
                        }
                        let mlen = u32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                        let mut payload = vec![0u8; mlen.saturating_sub(4)];
                        if !payload.is_empty() && s.read_exact(&mut payload).await.is_err() {
                            break;
                        }
                        match hdr[0] {
                            b'X' => {
                                term.fetch_add(1, Ordering::AcqRel);
                                break;
                            }
                            b'Q' => {
                                let q = String::from_utf8_lossy(&payload)
                                    .trim_end_matches('\0')
                                    .to_owned();
                                sqls.lock().push(q);
                                let mut resp = Vec::new();
                                resp.extend_from_slice(&command_complete_frame("OK"));
                                resp.extend_from_slice(&ready_frame(b'I'));
                                if s.write_all(&resp).await.is_err() {
                                    break;
                                }
                            }
                            b'P' => {
                                let after_name = payload.iter().position(|&b| b == 0).unwrap_or(0);
                                last_sql = String::from_utf8_lossy(&payload[after_name + 1..])
                                    .split('\0')
                                    .next()
                                    .unwrap_or("")
                                    .to_owned();
                            }
                            b'B' => {
                                // Parse trailing result_formats from Bind payload
                                // portal\0 stmt\0 n_pfmt (2*n_pfmt) n_params (len+data)* n_rfmt (2*n_rfmt)
                                let mut p = payload.iter().position(|&b| b == 0).unwrap_or(0) + 1;
                                p += payload[p..].iter().position(|&b| b == 0).unwrap_or(0) + 1;
                                let npf = u16::from_be_bytes([payload[p], payload[p + 1]]) as usize;
                                p += 2 + npf * 2;
                                let np = u16::from_be_bytes([payload[p], payload[p + 1]]) as usize;
                                p += 2;
                                for _ in 0..np {
                                    let l = i32::from_be_bytes([
                                        payload[p],
                                        payload[p + 1],
                                        payload[p + 2],
                                        payload[p + 3],
                                    ]);
                                    p += 4 + if l > 0 { l as usize } else { 0 };
                                }
                                let nrf = u16::from_be_bytes([payload[p], payload[p + 1]]) as usize;
                                p += 2;
                                let mut fmts = Vec::with_capacity(nrf);
                                for i in 0..nrf {
                                    fmts.push(i16::from_be_bytes([
                                        payload[p + i * 2],
                                        payload[p + i * 2 + 1],
                                    ]));
                                }
                                rfmts.lock().push(fmts);
                            }
                            b'S' => {
                                let mut resp = Vec::new();
                                put_msg(&mut resp, b'1', &[]);
                                put_msg(&mut resp, b't', &0i16.to_be_bytes());
                                if last_sql.contains("BIG_PAYLOAD") {
                                    resp.extend_from_slice(&row_desc_single("blob", 25, 0));
                                    put_msg(&mut resp, b'2', &[]);
                                    let big = "x".repeat(300 * 1024);
                                    resp.extend_from_slice(&data_row_single_text(&big));
                                } else {
                                    // Two columns: int8 (20) + custom OID (99999)
                                    let mut rd = Vec::new();
                                    rd.extend_from_slice(&2i16.to_be_bytes());
                                    for (name, oid_val) in [("id", 20u32), ("tag", 99_999u32)] {
                                        rd.extend_from_slice(name.as_bytes());
                                        rd.push(0);
                                        rd.extend_from_slice(&0u32.to_be_bytes());
                                        rd.extend_from_slice(&0i16.to_be_bytes());
                                        rd.extend_from_slice(&oid_val.to_be_bytes());
                                        rd.extend_from_slice(&(-1i16).to_be_bytes());
                                        rd.extend_from_slice(&(-1i32).to_be_bytes());
                                        rd.extend_from_slice(&0i16.to_be_bytes());
                                    }
                                    put_msg(&mut resp, b'T', &rd);
                                    put_msg(&mut resp, b'2', &[]);
                                    let mut dr = Vec::new();
                                    dr.extend_from_slice(&2i16.to_be_bytes());
                                    dr.extend_from_slice(&8i32.to_be_bytes());
                                    dr.extend_from_slice(&42i64.to_be_bytes());
                                    dr.extend_from_slice(&5i32.to_be_bytes());
                                    dr.extend_from_slice(b"ltree");
                                    put_msg(&mut resp, b'D', &dr);
                                }
                                resp.extend_from_slice(&command_complete_frame("SELECT 1"));
                                put_msg(&mut resp, b'3', &[]);
                                resp.extend_from_slice(&ready_frame(b'I'));
                                if s.write_all(&resp).await.is_err() {
                                    break;
                                }
                            }
                            _ => {}
                        }
                    }
                });
            }
        });

        let cfg = PgConfig::from_dsn(
            &format!(
                "postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable&keepalives=1&keepalives_idle=30&keepalives_interval=5&keepalives_count=3"
            ),
            Some("dorm".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction)
        .with_max_waiting(Some(0));

        let pool = PgPool::connect(cfg, 1).await.unwrap();
        assert_eq!(attempts.load(Ordering::Acquire), 3);

        // PG 19 REPACK (CONCURRENTLY) runs Bare with zero SET search_path leak!
        pool.execute_simple("REPACK (CONCURRENTLY) dorm.room")
            .await
            .unwrap();
        assert_eq!(
            simple_sqls.lock().as_slice(),
            &["REPACK (CONCURRENTLY) dorm.room"]
        );

        // Cold Bind with compile-time result_formats [1, 0] decodes custom OID in 1 RTT!
        let mut custom_q = simple_select_query("INSERT INTO dorm.t VALUES (1) RETURNING id, tag");
        custom_q.result_formats = vec![1, 0];
        let mut conn_direct = PgConn::connect(
            &PgConfig::from_dsn(
                &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable&keepalives=0"),
                None,
            )
            .unwrap(),
        )
        .await
        .unwrap();
        let res = conn_direct
            .query_compiled(&custom_q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(res.rows.len(), 1);
        assert_eq!(bind_rfmts.lock().last().unwrap(), &vec![1i16, 0i16]);
        // Warm call reuses cached_columns + compile-time result_formats
        let res2 = conn_direct
            .query_compiled(&custom_q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(res2.rows.len(), 1);
        assert_eq!(bind_rfmts.lock().last().unwrap(), &vec![1i16, 0i16]);

        // Large (> 256 KiB) response & large (> 256 KiB) query SQL trigger both read_buf & write_buf shrink
        let direct_pool = PgPool::connect(
            PgConfig::from_dsn(
                &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
                None,
            )
            .unwrap()
            .with_max_waiting(Some(0)),
            1,
        )
        .await
        .unwrap();
        let big_sql = format!("SELECT 'BIG_PAYLOAD' -- {}", "a".repeat(300 * 1024));
        let big_res = direct_pool
            .query_compiled_with_traces(&simple_select_query(&big_sql), &[])
            .await
            .unwrap();
        assert_eq!(big_res.rows.len(), 1);
        direct_pool.drain();

        // Closed pool must report "pool closed" BEFORE max_waiting (even when max_waiting=0)
        pool.close();
        direct_pool.close();
        let closed_err = pool
            .query_compiled_with_traces(&simple_select_query("SELECT 1"), &[])
            .await
            .unwrap_err();
        assert!(
            matches!(closed_err, WireError::Protocol(ref m) if m.contains("pool closed")),
            "expected pool closed, got {closed_err:?}"
        );

        // Wait briefly for spawned Terminate ('X') frames to land on loopback server
        for _ in 0..20 {
            if terminates.load(Ordering::Acquire) >= 2 {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        assert!(
            terminates.load(Ordering::Acquire) >= 2,
            "expected Terminate ('X') on close/drain, saw {}",
            terminates.load(Ordering::Acquire)
        );
        srv.abort();

        // 2) Permanent 57P03 exhausts bounded retries cleanly & respects short connect_timeout
        let dead_l = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let dead_port = dead_l.local_addr().unwrap().port();
        let dead_srv = tokio::spawn(async move {
            while let Ok((mut s, _)) = dead_l.accept().await {
                tokio::spawn(async move {
                    let mut len_buf = [0u8; 4];
                    if s.read_exact(&mut len_buf).await.is_ok() {
                        let len = u32::from_be_bytes(len_buf) as usize;
                        let mut body = vec![0u8; len.saturating_sub(4)];
                        let _ = s.read_exact(&mut body).await;
                        let _ = s
                            .write_all(&error_frame("57P03", "still starting"))
                            .await;
                    }
                });
            }
        });
        let perm_cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{dead_port}/db?sslmode=disable"),
            None,
        )
        .unwrap()
        .with_connect_timeout(Some(Duration::from_millis(60)));
        let err_57p03 = PgConn::connect(&perm_cfg).await.err().unwrap();
        assert!(err_57p03.is_cannot_connect_now());
        dead_srv.abort();

        // 3) PG 18 server rejects REPACK (CONCURRENTLY) before hitting the wire on both Pool & Conn
        let pg18_l = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let pg18_port = pg18_l.local_addr().unwrap().port();
        let pg18_srv = tokio::spawn(async move {
            while let Ok((mut s, _)) = pg18_l.accept().await {
                tokio::spawn(async move {
                    let mut len_buf = [0u8; 4];
                    if s.read_exact(&mut len_buf).await.is_ok() {
                        let len = u32::from_be_bytes(len_buf) as usize;
                        let mut body = vec![0u8; len.saturating_sub(4)];
                        let _ = s.read_exact(&mut body).await;
                        let mut hs = Vec::new();
                        put_msg(&mut hs, b'R', &0i32.to_be_bytes());
                        put_msg(&mut hs, b'S', b"server_version\x0018.3\0");
                        hs.extend_from_slice(&ready_frame(b'I'));
                        let _ = s.write_all(&hs).await;
                        let mut drain = [0u8; 64];
                        let _ = s.read(&mut drain).await;
                    }
                });
            }
        });
        let pg18_cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{pg18_port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let pg18_pool = PgPool::connect(pg18_cfg.clone(), 1).await.unwrap();
        assert!(matches!(
            pg18_pool
                .execute_simple("REPACK (CONCURRENTLY) dorm.room")
                .await
                .unwrap_err(),
            WireError::UnsupportedFeature {
                required_major: 19,
                actual: 180_003,
                ..
            }
        ));
        let mut pg18_conn = PgConn::connect(&pg18_cfg).await.unwrap();
        assert!(matches!(
            pg18_conn
                .execute_simple("REPACK (CONCURRENTLY) dorm.room")
                .await
                .unwrap_err(),
            WireError::UnsupportedFeature {
                required_major: 19,
                actual: 180_003,
                ..
            }
        ));
        pg18_pool.close();
        pg18_srv.abort();

        // 4) target_session_attrs=read-only and prefer-standby (including fallback termination)
        async fn spawn_ro_srv(read_only: bool) -> (u16, tokio::task::JoinHandle<()>) {
            let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let p = l.local_addr().unwrap().port();
            let h = tokio::spawn(async move {
                while let Ok((mut s, _)) = l.accept().await {
                    tokio::spawn(async move {
                        let mut len_buf = [0u8; 4];
                        if s.read_exact(&mut len_buf).await.is_err() {
                            return;
                        }
                        let len = u32::from_be_bytes(len_buf) as usize;
                        let mut body = vec![0u8; len.saturating_sub(4)];
                        if s.read_exact(&mut body).await.is_err() {
                            return;
                        }
                        let mut hs = Vec::new();
                        put_msg(&mut hs, b'R', &0i32.to_be_bytes());
                        put_msg(&mut hs, b'S', b"server_version\x0018.3\0");
                        hs.extend_from_slice(&ready_frame(b'I'));
                        if s.write_all(&hs).await.is_err() {
                            return;
                        }
                        loop {
                            let mut hdr = [0u8; 5];
                            if s.read_exact(&mut hdr).await.is_err() {
                                break;
                            }
                            let ml = u32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                            let mut pl = vec![0u8; ml.saturating_sub(4)];
                            if !pl.is_empty() && s.read_exact(&mut pl).await.is_err() {
                                break;
                            }
                            if hdr[0] == b'X' {
                                break;
                            }
                            if hdr[0] == b'Q' {
                                let mut r = Vec::new();
                                r.extend_from_slice(&row_desc_single("ro", 25, 0));
                                r.extend_from_slice(&data_row_single_text(if read_only {
                                    "on"
                                } else {
                                    "off"
                                }));
                                r.extend_from_slice(&command_complete_frame("SHOW"));
                                r.extend_from_slice(&ready_frame(b'I'));
                                if s.write_all(&r).await.is_err() {
                                    break;
                                }
                            }
                        }
                    });
                }
            });
            (p, h)
        }
        let (rw_port, rw_h) = spawn_ro_srv(false).await;
        let (ro_port, ro_h) = spawn_ro_srv(true).await;
        let ro_cfg = PgConfig::from_dsn(
            &format!(
                "postgresql://u:p@127.0.0.1:{rw_port},127.0.0.1:{ro_port}/db?sslmode=disable&target_session_attrs=read-only"
            ),
            None,
        )
        .unwrap();
        assert!(PgConn::connect(&ro_cfg).await.is_ok());

        let pref_cfg = PgConfig::from_dsn(
            &format!(
                "postgresql://u:p@127.0.0.1:{rw_port},127.0.0.1:{rw_port},127.0.0.1:{ro_port}/db?sslmode=disable&target_session_attrs=prefer-standby"
            ),
            None,
        )
        .unwrap();
        assert!(PgConn::connect(&pref_cfg).await.is_ok());

        let pref_fb_cfg = PgConfig::from_dsn(
            &format!(
                "postgresql://u:p@127.0.0.1:{rw_port}/db?sslmode=disable&target_session_attrs=prefer-standby"
            ),
            None,
        )
        .unwrap();
        assert!(PgConn::connect(&pref_fb_cfg).await.is_ok());
        rw_h.abort();
        ro_h.abort();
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

#[test]
fn caller_relative_stmt_index_remaps_across_tx_and_pool_wrappers() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: PgTx lazy BEGIN + local_settings + q0 (timeout) + q1 (fails) -> stmt_index=Some(1)
            let _ = read_wave_sqls(&mut s).await;
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1"); // set_config
            push_cmd_ok(&mut r1, "SELECT 1"); // save timeout
            push_cmd_ok(&mut r1, "INSERT 0 1"); // q0
            push_cmd_ok(&mut r1, "SELECT 1"); // restore timeout
            r1.extend_from_slice(&error_frame("23505", "dup at q1"));
            r1.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r1).await.unwrap();

            // Rollback tx 1
            let _ = read_wave_sqls(&mut s).await;
            let mut rb1 = Vec::new();
            push_cmd_ok(&mut rb1, "ROLLBACK");
            rb1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rb1).await.unwrap();

            // Wave 2: PgTx deferred COMMIT failure -> stmt_index=None
            let _ = read_wave_sqls(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_cmd_ok(&mut r2, "INSERT 0 1");
            push_cmd_ok(&mut r2, "INSERT 0 1");
            r2.extend_from_slice(&error_frame("23503", "deferred commit fk"));
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: Initialize temp_k
            let _ = read_wave_sqls(&mut s).await;
            let mut r3 = Vec::new();
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "CREATE TABLE");
            push_cmd_ok(&mut r3, "COMMIT");
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();

            // Wave 4a: Start tx, then Wave 4b runs [temp_k (skipped), failing_q] -> combined len 1, stmt_index=Some(1)
            let _ = read_wave_sqls(&mut s).await;
            let mut r4a = Vec::new();
            push_cmd_ok(&mut r4a, "BEGIN");
            push_cmd_ok(&mut r4a, "SELECT 1");
            r4a.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r4a).await.unwrap();

            let _ = read_wave_sqls(&mut s).await;
            let mut r4b = Vec::new();
            r4b.extend_from_slice(&error_frame("23505", "dup after skipped temp"));
            r4b.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r4b).await.unwrap();

            // Rollback tx 4
            let _ = read_wave_sqls(&mut s).await;
            let mut rb4 = Vec::new();
            push_cmd_ok(&mut rb4, "ROLLBACK");
            rb4.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rb4).await.unwrap();

            // Wave 5: Probed tx with [temp_k (skipped), failing_q] -> active_items.len()==1, caller len==2 -> stmt_index=Some(1)
            let _ = read_wave_sqls(&mut s).await;
            let mut r5 = Vec::new();
            push_cmd_ok(&mut r5, "BEGIN");
            r5.extend_from_slice(&error_frame("23505", "probed dup after skipped temp"));
            r5.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r5).await.unwrap();

            let _ = read_wave_sqls(&mut s).await;
            let mut rb5 = Vec::new();
            push_cmd_ok(&mut rb5, "ROLLBACK");
            rb5.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rb5).await.unwrap();

            // Wave 6: Pool exec_batch_on_guard with statement_timeout_ms: user query fails -> Some(1)
            let _ = read_wave_sqls(&mut s).await;
            let mut r6 = Vec::new();
            push_cmd_ok(&mut r6, "BEGIN");
            push_cmd_ok(&mut r6, "SELECT 1"); // save timeout
            push_cmd_ok(&mut r6, "INSERT 0 1"); // q0
            push_cmd_ok(&mut r6, "SELECT 1"); // restore timeout
            r6.extend_from_slice(&error_frame("23505", "pool batch dup"));
            r6.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r6).await.unwrap();

            let _ = read_wave_sqls(&mut s).await;
            let mut rb6 = Vec::new();
            push_cmd_ok(&mut rb6, "ROLLBACK");
            rb6.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rb6).await.unwrap();

            // Wave 7: Pool exec_batch_on_guard control failure (save timeout) -> None
            let _ = read_wave_sqls(&mut s).await;
            let mut r7 = Vec::new();
            push_cmd_ok(&mut r7, "BEGIN");
            r7.extend_from_slice(&error_frame("57014", "timeout wrapper err"));
            r7.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r7).await.unwrap();

            let _ = read_wave_sqls(&mut s).await;
            let mut rb7 = Vec::new();
            push_cmd_ok(&mut rb7, "ROLLBACK");
            rb7.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rb7).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let mut q0 = compile_raw("INSERT INTO t VALUES (1)".into(), vec![], vec![], false);
        q0.statement_timeout_ms = Some(100);
        let q1 = compile_raw("INSERT INTO t VALUES (2)".into(), vec![], vec![], false);

        // 1. PgTx with lazy BEGIN + local_settings + timeout wrapper
        let mut tx1 = pool
            .begin(TxOptions {
                local_settings: vec![("app.tenant".into(), "t1".into())],
                ..TxOptions::default()
            })
            .await
            .unwrap();
        let e1 = tx1
            .query_pipeline_with_traces(&[q0.clone(), q1.clone()], false, &[])
            .await
            .unwrap_err();
        assert!(matches!(e1, WireError::Postgres(ref pg) if pg.stmt_index == Some(1)));
        tx1.rollback_with_traces(&[]).await.unwrap();

        // 2. PgTx deferred COMMIT failure -> None
        let mut tx2 = pool.begin(TxOptions::default()).await.unwrap();
        let e2 = tx2
            .query_pipeline_with_traces(&[q1.clone(), q1.clone()], true, &[])
            .await
            .unwrap_err();
        assert!(matches!(e2, WireError::Postgres(ref pg) if pg.stmt_index.is_none()));
        drop(tx2);

        // 3. Init temp_k
        let temp_q = CompiledQuery::from_ddl_sql(
            "CREATE TEMP TABLE stg2 (id INT) ON COMMIT DELETE ROWS".into(),
            Some("temp_k2".into()),
        );
        let mut tx3 = pool.begin(TxOptions::default()).await.unwrap();
        tx3.query_pipeline_with_traces(std::slice::from_ref(&temp_q), true, &[])
            .await
            .unwrap();

        // 4. Already-started tx with skipped temp_k leaves combined.len()==1 -> stmt_index=Some(1)
        let mut tx4 = pool.begin(TxOptions::default()).await.unwrap();
        tx4.query_compiled_with_traces(&simple_select_query("SELECT 1"), &[])
            .await
            .unwrap();
        let e4 = tx4
            .query_pipeline_with_traces(&[temp_q.clone(), q1.clone()], false, &[])
            .await
            .unwrap_err();
        assert!(matches!(e4, WireError::Postgres(ref pg) if pg.stmt_index == Some(1)));
        tx4.rollback_with_traces(&[]).await.unwrap();

        // 5. Probed tx with skipped temp_k leaves active_items.len()==1 -> stmt_index=Some(1)
        let mut tx5 = pool.begin(TxOptions::default()).await.unwrap();
        let pe5 = tx5
            .query_pipeline_with_probes_and_traces(
                &[
                    ProbedQuery {
                        query: temp_q,
                        probe: None,
                    },
                    ProbedQuery {
                        query: q1.clone(),
                        probe: None,
                    },
                ],
                false,
                &[],
            )
            .await
            .unwrap_err();
        assert!(matches!(pe5.error, WireError::Postgres(ref pg) if pg.stmt_index == Some(1)));
        tx5.rollback_with_traces(&[]).await.unwrap();

        // 6. Pool exec_batch_on_guard user query failure -> Some(1)
        let e6 = pool
            .query_pipeline_with_traces(&[q0.clone(), q1.clone()], &[])
            .await
            .unwrap_err();
        assert!(matches!(e6, WireError::Postgres(ref pg) if pg.stmt_index == Some(1)));

        // 7. Pool exec_batch_on_guard timeout wrapper control failure -> None
        let e7 = pool
            .query_pipeline_with_traces(&[q0, q1], &[])
            .await
            .unwrap_err();
        assert!(matches!(e7, WireError::Postgres(ref pg) if pg.stmt_index.is_none()));

        srv.await.unwrap();
    });
}

#[test]
fn parse_complete_reconciliation_empty_query_reset_encode_atomic_and_queries_executed() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: ParseComplete arrives, Describe fails -> s1 must NOT be cached and MUST be closed on Wave 2!
            let _ = read_until_sync(&mut s).await;
            let mut r1 = Vec::new();
            put_msg(&mut r1, b'1', &[]); // ParseComplete for s1
            r1.extend_from_slice(&error_frame("42P01", "describe failed"));
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Must start with Close('S', "s1") before Parse("s2")!
            let mut wave2_msgs: Vec<(u8, Vec<u8>)> = Vec::new();
            loop {
                let mut hdr = [0u8; 5];
                s.read_exact(&mut hdr).await.unwrap();
                let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                let mut body = vec![0u8; len - 4];
                s.read_exact(&mut body).await.unwrap();
                let tag = hdr[0];
                wave2_msgs.push((tag, body));
                if tag == b'S' {
                    break;
                }
            }
            assert_eq!(wave2_msgs[0].0, b'C');
            assert_eq!(wave2_msgs[0].1, b"Ss1\0");
            assert!(wave2_msgs.iter().any(|(t, _)| *t == b'P'));

            let mut r2 = Vec::new();
            put_msg(&mut r2, b'3', &[]); // CloseComplete for s1
            put_msg(&mut r2, b'1', &[]); // ParseComplete for s2
            put_msg(&mut r2, b't', &0i16.to_be_bytes());
            r2.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut r2, b'2', &[]);
            r2.extend_from_slice(&data_row_int8_text(7, "cached"));
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: EmptyQueryResponse followed by cached s2 (no RowDescription on wire!) -> cur_cols MUST reset to s2's columns!
            let tags3 = read_until_sync(&mut s).await;
            // First query is unnamed empty query (P), second query is cached s2 (no second P!)
            assert_eq!(tags3.iter().filter(|&&t| t == b'P').count(), 1);
            let mut r3 = Vec::new();
            put_msg(&mut r3, b'1', &[]);
            put_msg(&mut r3, b'n', &[]);
            put_msg(&mut r3, b'2', &[]);
            put_msg(&mut r3, b'I', &[]); // EmptyQueryResponse!
            put_msg(&mut r3, b'3', &[]);
            put_msg(&mut r3, b'2', &[]); // BindComplete for cached s2
            r3.extend_from_slice(&data_row_int8_text(42, "after-empty"));
            r3.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r3, b'3', &[]);
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();

            // Wave 4: 3-statement pipeline where stmt 0 succeeds and stmt 1 fails -> queries_executed += 1 (not 3!)
            let _ = read_until_sync(&mut s).await;
            let mut r4 = Vec::new();
            push_cmd_ok(&mut r4, "INSERT 0 1");
            r4.extend_from_slice(&error_frame("23505", "boom at stmt 1"));
            r4.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r4).await.unwrap();

            // Wave 5: Stream Parse+Describe succeed, Execute fails -> sN is cached (reused on Wave 6 without re-Parse!)
            let _ = read_until_sync(&mut s).await;
            let mut r5 = Vec::new();
            put_msg(&mut r5, b'1', &[]);
            put_msg(&mut r5, b't', &0i16.to_be_bytes());
            r5.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut r5, b'2', &[]);
            r5.extend_from_slice(&error_frame("57014", "stream exec canceled"));
            r5.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r5).await.unwrap();

            // Wave 6: Re-streaming the same query hits stmt_cache (zero Parse frame!)
            let tags6 = read_until_sync(&mut s).await;
            assert!(
                !tags6.contains(&b'P'),
                "expected cached stream stmt hit, got {tags6:?}"
            );
            let mut r6 = Vec::new();
            put_msg(&mut r6, b'2', &[]);
            r6.extend_from_slice(&data_row_int8_text(99, "stream-hit"));
            r6.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r6, b'3', &[]);
            r6.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r6).await.unwrap();

            // Wave 7: Stream ParseComplete without RowDescription/NoData -> queued Close(S, sN) on Wave 8!
            let _ = read_until_sync(&mut s).await;
            let mut r7 = Vec::new();
            put_msg(&mut r7, b'1', &[]);
            r7.extend_from_slice(&error_frame("42P01", "stream describe failed"));
            r7.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r7).await.unwrap();

            let mut wave8_msgs: Vec<(u8, Vec<u8>)> = Vec::new();
            loop {
                let mut hdr = [0u8; 5];
                s.read_exact(&mut hdr).await.unwrap();
                let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                let mut body = vec![0u8; len - 4];
                s.read_exact(&mut body).await.unwrap();
                let tag = hdr[0];
                wave8_msgs.push((tag, body));
                if tag == b'S' {
                    break;
                }
            }
            assert_eq!(wave8_msgs[0].0, b'C');
            assert_eq!(wave8_msgs[0].1[0], b'S');
            let mut r8 = Vec::new();
            put_msg(&mut r8, b'3', &[]);
            push_cmd_ok(&mut r8, "SELECT 1");
            r8.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r8).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let sel_q = simple_select_query("SELECT id, name FROM guest");

        // Wave 1: Describe fails after ParseComplete
        let e1 = conn
            .query_compiled(&sel_q, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e1, WireError::Postgres(ref pg) if pg.sqlstate == "42P01"));
        assert_eq!(conn.queries_executed(), 0);

        // Wave 2: Closes orphaned s1, parses & caches s2
        let r2 = conn
            .query_compiled(&sel_q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r2.rows[0].decode_col(0).unwrap(), Value::Int8(7));
        assert_eq!(conn.queries_executed(), 1);

        // Wave 3: Empty query followed by cached sel_q
        let empty_q = compile_raw(String::new(), vec![], vec![], false);
        let r3 = conn
            .query_pipeline(&[empty_q, sel_q.clone()], &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r3.len(), 2);
        assert_eq!(r3[1].rows[0].decode_col(0).unwrap(), Value::Int8(42));
        assert_eq!(
            r3[1].rows[0].decode_col(1).unwrap(),
            Value::Text("after-empty".into())
        );
        assert_eq!(conn.queries_executed(), 3);

        // Wave 4: 3-query pipeline failing at stmt 1 increments queries_executed by 1 (results.len())
        let ins_a = compile_raw("INSERT INTO a VALUES (1)".into(), vec![], vec![], false);
        let ins_b = compile_raw("INSERT INTO b VALUES (1)".into(), vec![], vec![], false);
        let ins_c = compile_raw("INSERT INTO c VALUES (1)".into(), vec![], vec![], false);
        let e4 = conn
            .query_pipeline(&[ins_a, ins_b, ins_c], &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e4, WireError::Postgres(ref pg) if pg.stmt_index == Some(1)));
        assert_eq!(conn.queries_executed(), 4);

        // Encode failure (RECORD param) must fail client-side without touching socket or LRU
        let bad_encode = compile_raw(
            "SELECT $1".into(),
            vec![Value::Record(vec![Value::Int4(1)])],
            vec![pgdorm_ir::PgType::Record],
            true,
        );
        let enc_err = conn
            .query_compiled(&bad_encode, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(enc_err, WireError::Codec(_)));

        // Wave 5 + 6: Stream Execute failure caches parsed stmt so next stream hits cache
        let stream_q = simple_select_query("SELECT id, name FROM stream_tbl");
        let mut st5 = conn.start_stream(&stream_q).await.unwrap();
        let e5 = conn
            .next_stream_batch(&mut st5, 10, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e5, WireError::Postgres(ref pg) if pg.sqlstate == "57014"));

        let mut st6 = conn.start_stream(&stream_q).await.unwrap();
        let b6 = conn
            .next_stream_batch(&mut st6, 10, &FlushHooks::default())
            .await
            .unwrap()
            .unwrap();
        assert_eq!(b6.rows[0].decode_col(0).unwrap(), Value::Int8(99));

        // Wave 7 + 8: Stream Describe failure queues Close(S, sN) on next flush
        let stream_q2 = simple_select_query("SELECT id, name FROM stream_describe_fail");
        let mut st7 = conn.start_stream(&stream_q2).await.unwrap();
        let e7 = conn
            .next_stream_batch(&mut st7, 10, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e7, WireError::Postgres(ref pg) if pg.sqlstate == "42P01"));
        let _ = conn
            .query_compiled(
                &compile_raw("SELECT 1".into(), vec![], vec![], false),
                &FlushHooks::default(),
            )
            .await
            .unwrap();

        srv.await.unwrap();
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

#[test]
fn before_main_probe_is_salvaged_with_none_rows_affected_when_user_exec_fails() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: BEGIN -> SAVEPOINT -> ProbeExec(hits) -> RELEASE -> UserExec(fails 23514)
            let _ = read_wave_sqls(&mut s).await;
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SAVEPOINT");
            push_probe_ok(&mut r1, &[true, false], Some(2));
            push_cmd_ok(&mut r1, "RELEASE");
            r1.extend_from_slice(&error_frame("23514", "check constraint violated"));
            r1.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r1).await.unwrap();

            // Wrapper rollback
            let _ = read_wave_sqls(&mut s).await;
            let mut rb = Vec::new();
            push_cmd_ok(&mut rb, "ROLLBACK");
            rb.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rb).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let before_probe = ProbeSpec {
            probe_query: compile_raw(
                "SELECT ARRAY[true, false], 2::int8".into(),
                vec![],
                vec![],
                false,
            ),
            timing: ProbeTiming::BeforeMain,
            needs_attempted_count: true,
            has_row_lock: false,
        };
        let pe = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: compile_raw(
                        "UPDATE room SET capacity = -1".into(),
                        vec![],
                        vec![],
                        false,
                    ),
                    probe: Some(before_probe),
                }],
                &[],
            )
            .await
            .unwrap_err();
        assert!(matches!(pe.error, WireError::Postgres(ref pg) if pg.sqlstate == "23514"));
        assert_eq!(pe.completed_probes.len(), 1);
        assert_eq!(pe.completed_probes[0].user_idx, 0);
        assert_eq!(pe.completed_probes[0].rows_affected, None);
        assert_eq!(
            pe.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![true, false],
                attempted_rows: Some(2),
            }
        );
        srv.await.unwrap();
    });
}

#[test]
fn query_compiled_silent_has_zero_counter_and_trace_impact_on_pool_and_tx() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            for _ in 0..2 {
                let _ = read_wave_sqls(&mut s).await;
                let mut resp = Vec::new();
                put_msg(&mut resp, b'1', &[]);
                put_msg(&mut resp, b'2', &[]);
                resp.extend_from_slice(&row_desc_int8_text());
                put_msg(&mut resp, b'C', b"SELECT 0\0");
                put_msg(&mut resp, b'3', &[]);
                resp.extend_from_slice(&ready_frame(b'I'));
                s.write_all(&resp).await.unwrap();
            }
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let q = compile_raw("SELECT 1, 'ok'".into(), vec![], vec![], false);
        let res_pool = pool.query_compiled_silent(&q).await.unwrap();
        assert_eq!(res_pool.rows.len(), 0);
        let st1 = pool.stats();
        assert_eq!(st1.queries_executed, 0);
        assert_eq!(st1.rtts_total, 0);

        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let res_tx = tx.query_compiled_silent(&q).await.unwrap();
        assert_eq!(res_tx.rows.len(), 0);
        let st2 = pool.stats();
        assert_eq!(st2.queries_executed, 0);
        assert_eq!(st2.rtts_total, 0);
        tx.rollback_with_traces(&[]).await.unwrap();
        let err = tx.query_compiled_silent(&q).await.unwrap_err();
        assert!(matches!(err, WireError::Protocol(_)));
        srv.await.unwrap();
    });
}

async fn read_wave_msgs(stream: &mut TcpStream) -> Vec<(u8, Vec<u8>)> {
    let mut msgs = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len.saturating_sub(4)];
        if !body.is_empty() {
            stream.read_exact(&mut body).await.unwrap();
        }
        msgs.push((tag, body));
        if tag == b'S' || tag == b'Q' {
            break;
        }
    }
    msgs
}

#[test]
fn pooler_batch_text_fallback_never_reexecutes_committed_dml() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: BEGIN + set_config('search_path', ...) + INSERT + SELECT(unknown OID) + COMMIT
            let w1 = read_wave_sqls(&mut s).await;
            assert_eq!(w1.len(), 5);
            assert!(w1[2].starts_with("INSERT INTO"));
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1");
            push_cmd_ok(&mut r1, "INSERT 0 1");
            put_msg(&mut r1, b'1', &[]);
            put_msg(&mut r1, b't', &0i16.to_be_bytes());
            r1.extend_from_slice(&row_desc_single("x", 99_999, 1));
            put_msg(&mut r1, b'2', &[]);
            r1.extend_from_slice(&data_row_single_text("raw"));
            r1.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r1, b'3', &[]);
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Retry MUST run ONLY the SELECT wrapped in BEGIN + set_config (cached Bind) + COMMIT, never INSERT!
            let w2 = read_wave_msgs(&mut s).await;
            let w2_binds = w2.iter().filter(|(tag, _)| *tag == b'B').count();
            let w2_parses: Vec<String> = w2
                .iter()
                .filter(|(tag, _)| *tag == b'P')
                .map(|(_, body)| {
                    let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
                    String::from_utf8_lossy(parts.get(1).copied().unwrap_or(&[])).into_owned()
                })
                .collect();
            assert_eq!(w2_binds, 4); // BEGIN, cached set_config, cached SELECT, COMMIT
            assert_eq!(w2_parses, vec!["BEGIN", "COMMIT"]);
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            put_msg(&mut r2, b'2', &[]);
            put_msg(&mut r2, b'n', &[]);
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            put_msg(&mut r2, b'2', &[]);
            r2.extend_from_slice(&row_desc_single("x", 99_999, 0));
            r2.extend_from_slice(&data_row_single_text("clean-text"));
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            push_cmd_ok(&mut r2, "COMMIT");
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("core".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        let ins = compile_raw("INSERT INTO t VALUES (1)".into(), vec![], vec![], false);
        let sel = simple_select_query("SELECT x FROM t");
        let res = pool
            .query_pipeline_with_traces(&[ins, sel], &[])
            .await
            .unwrap();
        assert_eq!(res.len(), 2);
        assert_eq!(res[0].rows_affected, 1);
        assert_eq!(
            res[1].rows[0].decode_col(0).unwrap(),
            Value::Text("clean-text".into())
        );
        // Trace must record the caller's batch once, not double-emit DML.
        let events = tr.snapshot();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].statements.len(), 5);
        srv.await.unwrap();
    });
}

#[test]
fn probed_pooler_text_fallback_preserves_search_path() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: probed batch returning unknown OID 99999
            let _w1 = read_wave_sqls(&mut s).await;
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1");
            put_msg(&mut r1, b'1', &[]);
            put_msg(&mut r1, b't', &0i16.to_be_bytes());
            r1.extend_from_slice(&row_desc_single("x", 99_999, 1));
            put_msg(&mut r1, b'2', &[]);
            r1.extend_from_slice(&data_row_single_text("raw"));
            r1.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r1, b'3', &[]);
            push_cmd_ok(&mut r1, "SAVEPOINT");
            push_probe_ok(&mut r1, &[true], None);
            push_cmd_ok(&mut r1, "RELEASE");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Retry MUST re-establish transaction-local search_path (cached set_config Bind)!
            let w2 = read_wave_msgs(&mut s).await;
            let w2_binds = w2.iter().filter(|(tag, _)| *tag == b'B').count();
            let w2_parses: Vec<String> = w2
                .iter()
                .filter(|(tag, _)| *tag == b'P')
                .map(|(_, body)| {
                    let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
                    String::from_utf8_lossy(parts.get(1).copied().unwrap_or(&[])).into_owned()
                })
                .collect();
            assert_eq!(w2_binds, 4); // BEGIN, cached set_config, cached SELECT, COMMIT
            assert_eq!(w2_parses, vec!["BEGIN", "COMMIT"]);
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            put_msg(&mut r2, b'2', &[]);
            put_msg(&mut r2, b'n', &[]);
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            put_msg(&mut r2, b'2', &[]);
            r2.extend_from_slice(&row_desc_single("x", 99_999, 0));
            r2.extend_from_slice(&data_row_single_text("probed-text"));
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            push_cmd_ok(&mut r2, "COMMIT");
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("core".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let item = ProbedQuery {
            query: simple_select_query("SELECT x FROM t"),
            probe: Some(ProbeSpec {
                probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                timing: ProbeTiming::ReadOnly,
                needs_attempted_count: false,
                has_row_lock: false,
            }),
        };
        let out = pool
            .query_pipeline_with_probes_and_traces(&[item], &[])
            .await
            .unwrap();
        assert_eq!(
            out[0].0.rows[0].decode_col(0).unwrap(),
            Value::Text("probed-text".into())
        );
        srv.await.unwrap();
    });
}

#[test]
fn pooler_batch_stale_plan_retry_emits_hooks_once_and_queues_closes() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: warm cache for set_config (s1) & SELECT (s2)
            let _w1 = read_wave_msgs(&mut s).await;
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1");
            push_select_text_ok(&mut r1, "v1");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: 0A000 stale plan on SELECT
            let _w2 = read_wave_msgs(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            put_msg(&mut r2, b'2', &[]);
            put_msg(&mut r2, b'n', &[]);
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            r2.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "cached plan must not change result type",
                "RevalidateCachedQuery",
            ));
            r2.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r2).await.unwrap();

            // Rollback
            let rb = read_wave_msgs(&mut s).await;
            assert_eq!(rb[0].0, b'Q');
            let mut r_rb = Vec::new();
            r_rb.extend_from_slice(&command_complete_frame("ROLLBACK"));
            r_rb.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r_rb).await.unwrap();

            // Wave 3: Retry MUST carry Close(S) frames inline before Parse("", ...) — 0 extra RTTs!
            let w3 = read_wave_msgs(&mut s).await;
            let close_stmts = w3
                .iter()
                .filter(|(tag, body)| *tag == b'C' && body.first() == Some(&b'S'))
                .count();
            assert_eq!(close_stmts, 2);
            let mut r3 = Vec::new();
            put_msg(&mut r3, b'3', &[]);
            put_msg(&mut r3, b'3', &[]);
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "SELECT 1");
            push_select_text_ok(&mut r3, "v2");
            push_cmd_ok(&mut r3, "COMMIT");
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("core".into()),
        )
        .unwrap()
        .with_pool_mode(PoolMode::Transaction);
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        let mut q = simple_select_query("SELECT 'stale_batch'");
        q.shape_hash = 0xDEAD_BEEF_0001;
        q.is_safe_to_cache_prepared = true;

        let r1 = pool.query_compiled_with_traces(&q, &[]).await.unwrap();
        assert_eq!(r1.rows[0].decode_col(0).unwrap(), Value::Text("v1".into()));
        tr.clear();

        let r2 = pool.query_compiled_with_traces(&q, &[]).await.unwrap();
        assert_eq!(r2.rows[0].decode_col(0).unwrap(), Value::Text("v2".into()));
        let events = tr.snapshot();
        assert_eq!(events.len(), 1);
        assert!(events[0].error_sqlstate.is_none());
        srv.await.unwrap();
    });
}

#[test]
fn coalesces_multiple_local_settings_and_fuses_tx_stream_and_explain_into_one_rtt() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: 3 local_settings MUST coalesce into 1 unnest WITH ORDINALITY set_config stmt!
            let w1 = read_wave_sqls(&mut s).await;
            assert_eq!(w1.len(), 4);
            assert_eq!(w1[0], "BEGIN");
            assert!(w1[1].contains("unnest($1, $2) WITH ORDINALITY"));
            assert_eq!(w1[2], "SELECT 1");
            assert_eq!(w1[3], "COMMIT");
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 3");
            push_select_text_ok(&mut r1, "ok");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: unstarted PgTx::start_stream fuses BEGIN + coalesced set_config + SELECT into 1 RTT
            let w2 = read_wave_sqls(&mut s).await;
            assert_eq!(w2.len(), 3);
            assert_eq!(w2[0], "BEGIN READ ONLY");
            assert!(w2[1].contains("unnest($1, $2) WITH ORDINALITY"));
            assert_eq!(w2[2], "SELECT 'stream_fused'");
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_cmd_ok(&mut r2, "SELECT 2");
            push_select_text_ok(&mut r2, "streamed");
            r2.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: tx rollback
            let _rb = read_wave_sqls(&mut s).await;
            let mut r_rb = Vec::new();
            push_cmd_ok(&mut r_rb, "ROLLBACK");
            r_rb.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r_rb).await.unwrap();

            // Wave 4: explain_compiled pipelines BEGIN + SET LOCAL + EXPLAIN + ROLLBACK into 1 RTT!
            let w4 = read_wave_sqls(&mut s).await;
            assert_eq!(w4[0], "BEGIN");
            assert_eq!(w4[1], "SET LOCAL enable_seqscan = off");
            assert!(w4[2].starts_with("EXPLAIN"));
            assert_eq!(w4[3], "ROLLBACK");
            let mut r4 = Vec::new();
            push_cmd_ok(&mut r4, "BEGIN");
            push_cmd_ok(&mut r4, "SET");
            push_select_text_ok(&mut r4, "[{\"Plan\": {}}]");
            push_cmd_ok(&mut r4, "ROLLBACK");
            r4.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r4).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let mut tx1 = pool
            .begin(TxOptions {
                local_settings: vec![
                    ("role".into(), "app_user".into()),
                    ("app.tenant_id".into(), "LIS".into()),
                    ("app.actor".into(), "keeper".into()),
                ],
                ..TxOptions::default()
            })
            .await
            .unwrap();
        let out = tx1
            .query_pipeline_with_traces(&[simple_select_query("SELECT 1")], true, &[])
            .await
            .unwrap();
        assert_eq!(
            out[0].rows[0].decode_col(0).unwrap(),
            Value::Text("ok".into())
        );

        let mut tx2 = pool
            .begin(TxOptions {
                read_only: true,
                local_settings: vec![
                    ("role".into(), "reader".into()),
                    ("app.tenant_id".into(), "LIS".into()),
                ],
                ..TxOptions::default()
            })
            .await
            .unwrap();
        tx2.start_stream_with_traces(&simple_select_query("SELECT 'stream_fused'"), &[])
            .await
            .unwrap();
        let batch = tx2.next_stream_batch(10).await.unwrap().unwrap();
        assert_eq!(
            batch.rows[0].decode_col(0).unwrap(),
            Value::Text("streamed".into())
        );
        tx2.rollback_with_traces(&[]).await.unwrap();

        let plan = pool
            .explain_compiled(&simple_select_query("SELECT 1"), true, false, false, false)
            .await
            .unwrap();
        assert!(plan.contains("Plan"));
        srv.await.unwrap();
    });
}

#[test]
fn covers_explain_in_tx_errors_and_stale_plan_retry_failure() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // 1. Unstarted tx explain generic_plan=true -> preamble pipeline then simple EXPLAIN
            let _p1 = read_wave_sqls(&mut s).await;
            let mut rp1 = Vec::new();
            push_cmd_ok(&mut rp1, "BEGIN");
            rp1.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rp1).await.unwrap();

            let _ex1 = read_wave_msgs(&mut s).await;
            let mut rex1 = Vec::new();
            rex1.extend_from_slice(&data_row_single_text("Generic Plan"));
            push_cmd_ok(&mut rex1, "ROLLBACK");
            rex1.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rex1).await.unwrap();

            // 2. Active tx explain generic_plan=false fails -> ROLLBACK TO SAVEPOINT recovery
            let _ex2 = read_wave_sqls(&mut s).await;
            let mut rex2 = Vec::new();
            push_cmd_ok(&mut rex2, "SAVEPOINT");
            rex2.extend_from_slice(&error_frame("42601", "bad explain"));
            rex2.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&rex2).await.unwrap();

            let _rec2 = read_wave_msgs(&mut s).await;
            let mut rrec2 = Vec::new();
            push_cmd_ok(&mut rrec2, "ROLLBACK");
            rrec2.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rrec2).await.unwrap();

            // Commit tx
            let _c = read_wave_sqls(&mut s).await;
            let mut rc = Vec::new();
            push_cmd_ok(&mut rc, "COMMIT");
            rc.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rc).await.unwrap();

            // 3. Stale-plan 0A000 on uncached query (!evicted) returns err directly
            let _u1 = read_wave_msgs(&mut s).await;
            let mut ru1 = Vec::new();
            ru1.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "stale",
                "RevalidateCachedQuery",
            ));
            ru1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&ru1).await.unwrap();

            // 4. Warm cached query, then 0A000 triggers retry which ALSO fails
            let _w1 = read_wave_msgs(&mut s).await;
            let mut rw1 = Vec::new();
            push_select_text_ok(&mut rw1, "warm");
            rw1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rw1).await.unwrap();

            let _w2 = read_wave_msgs(&mut s).await;
            let mut rw2 = Vec::new();
            rw2.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "stale",
                "RevalidateCachedQuery",
            ));
            rw2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rw2).await.unwrap();

            let _w3 = read_wave_msgs(&mut s).await;
            let mut rw3 = Vec::new();
            put_msg(&mut rw3, b'3', &[]);
            rw3.extend_from_slice(&error_frame("42601", "retry failed"));
            rw3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rw3).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let g = tx
            .explain_compiled_with_traces(
                &simple_select_query("SELECT 1"),
                pgdorm_wire::ExplainOptions {
                    disable_seqscan: false,
                    analyze: false,
                    buffers: false,
                    generic_plan: true,
                },
                &[],
            )
            .await
            .unwrap();
        assert_eq!(g, "Generic Plan");
        let e = tx
            .explain_compiled_with_traces(
                &simple_select_query("SELECT 'bad'"),
                pgdorm_wire::ExplainOptions {
                    disable_seqscan: false,
                    analyze: false,
                    buffers: false,
                    generic_plan: false,
                },
                &[],
            )
            .await
            .unwrap_err();
        assert!(e.to_string().contains("bad explain"));
        tx.commit_with_traces(&[]).await.unwrap();

        let uncached = simple_select_query("SELECT 'uncached'");
        assert!(pool
            .query_compiled_with_traces(&uncached, &[])
            .await
            .is_err());

        let mut cached = simple_select_query("SELECT 'cached_retry_fail'");
        cached.shape_hash = 0x1122_3344_5566;
        cached.is_safe_to_cache_prepared = true;
        let _ = pool.query_compiled_with_traces(&cached, &[]).await.unwrap();
        let err = pool
            .query_compiled_with_traces(&cached, &[])
            .await
            .unwrap_err();
        assert!(err.to_string().contains("retry failed"));
        srv.await.unwrap();
    });
}

#[test]
fn drop_table_only_clears_temp_cache_on_owning_connection() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let temp_create_count = Arc::new(AtomicUsize::new(0));
        let temp_create_srv = Arc::clone(&temp_create_count);

        let srv = tokio::spawn(async move {
            while let Ok((mut s, _)) = listener.accept().await {
                let counter = Arc::clone(&temp_create_srv);
                tokio::spawn(async move {
                    let _ = read_startup(&mut s).await;
                    write_handshake(&mut s, "19.0").await;
                    let mut in_tx = false;
                    loop {
                        let mut hdr = [0u8; 5];
                        if s.read_exact(&mut hdr).await.is_err() {
                            break;
                        }
                        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                        let mut body = vec![0u8; len - 4];
                        if s.read_exact(&mut body).await.is_err() {
                            break;
                        }
                        let mut msgs: Vec<(u8, Vec<u8>)> = vec![(hdr[0], body)];
                        if hdr[0] != b'Q' && hdr[0] != b'S' {
                            loop {
                                let mut h2 = [0u8; 5];
                                if s.read_exact(&mut h2).await.is_err() {
                                    return;
                                }
                                let l2 = i32::from_be_bytes([h2[1], h2[2], h2[3], h2[4]]) as usize;
                                let mut b2 = vec![0u8; l2 - 4];
                                if s.read_exact(&mut b2).await.is_err() {
                                    return;
                                }
                                let tag = h2[0];
                                msgs.push((tag, b2));
                                if tag == b'S' {
                                    break;
                                }
                            }
                        }
                        let mut resp = Vec::new();
                        for (tag, payload) in &msgs {
                            match *tag {
                                b'Q' => {
                                    resp.extend_from_slice(&command_complete_frame("DROP TABLE"));
                                    resp.extend_from_slice(&ready_frame(b'I'));
                                }
                                b'P' => {
                                    let s_txt = String::from_utf8_lossy(payload);
                                    if s_txt.contains("CREATE TEMP TABLE stg") {
                                        counter.fetch_add(1, Ordering::SeqCst);
                                    } else if s_txt.contains("BEGIN") {
                                        in_tx = true;
                                    } else if s_txt.contains("COMMIT") {
                                        in_tx = false;
                                    }
                                    put_msg(&mut resp, b'1', &[]);
                                }
                                b'D' => {
                                    put_msg(&mut resp, b't', &0i16.to_be_bytes());
                                    put_msg(&mut resp, b'n', &[]);
                                }
                                b'B' => put_msg(&mut resp, b'2', &[]),
                                b'E' => resp.extend_from_slice(&command_complete_frame("OK")),
                                b'C' => put_msg(&mut resp, b'3', &[]),
                                b'S' => {
                                    resp.extend_from_slice(&ready_frame(if in_tx {
                                        b'T'
                                    } else {
                                        b'I'
                                    }));
                                }
                                _ => {}
                            }
                        }
                        if s.write_all(&resp).await.is_err() {
                            break;
                        }
                    }
                });
            }
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();
        let temp_q = CompiledQuery::from_ddl_sql(
            "CREATE TEMP TABLE stg (id int) ON COMMIT DELETE ROWS".into(),
            Some("stg_v1".into()),
        );

        // Warm two distinct connections: B returned first, A returned second (LIFO top).
        let mut tx_a = pool.begin(TxOptions::default()).await.unwrap();
        let mut tx_b = pool.begin(TxOptions::default()).await.unwrap();
        tx_b.query_pipeline_with_traces(std::slice::from_ref(&temp_q), true, &[])
            .await
            .unwrap();
        tx_a.query_pipeline_with_traces(std::slice::from_ref(&temp_q), true, &[])
            .await
            .unwrap();
        assert_eq!(temp_create_count.load(Ordering::SeqCst), 2);

        // DROP TABLE executes on conn A (LIFO top) and must only clear conn A's temp cache.
        pool.execute_simple("DROP TABLE stg").await.unwrap();

        // Check conn A (re-initializes) and conn B (retains its session-local cache).
        let mut tx_a2 = pool.begin(TxOptions::default()).await.unwrap();
        let mut tx_b2 = pool.begin(TxOptions::default()).await.unwrap();
        tx_a2
            .query_pipeline_with_traces(std::slice::from_ref(&temp_q), true, &[])
            .await
            .unwrap();
        assert_eq!(temp_create_count.load(Ordering::SeqCst), 3);
        tx_b2
            .query_pipeline_with_traces(std::slice::from_ref(&temp_q), true, &[])
            .await
            .unwrap();
        assert_eq!(temp_create_count.load(Ordering::SeqCst), 3);

        pool.close();
        drop(pool);
        srv.abort();
    });
}
