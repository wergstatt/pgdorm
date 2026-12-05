//! Deterministic loopback TCP fault-injector tests for `pgdorm-wire`.
#![allow(clippy::unwrap_used)]
//!
//! Real PostgreSQL cannot deterministically inject 1-byte TCP splits, mid-pipeline EOF,
//! async future cancellation mid-flight, or synthetic `26000`/`0A000` retry responses.
//! These tests spin up an ephemeral `tokio::net::TcpListener` on `127.0.0.1:0` strictly
//! for wire-level fault injection.

use std::future::Future;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use pgdorm_compiler::{compile_raw, CompiledQuery};
use pgdorm_ir::Value;
use pgdorm_wire::{FlushHooks, PgConfig, PgConn, PgPool, PoolMode, TargetSessionAttrs, WireError};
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
    let mut payload = Vec::new();
    payload.push(b'S');
    payload.extend_from_slice(b"ERROR\0");
    payload.push(b'C');
    payload.extend_from_slice(sqlstate.as_bytes());
    payload.push(0);
    payload.push(b'M');
    payload.extend_from_slice(message.as_bytes());
    payload.push(0);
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
            stale.extend_from_slice(&error_frame(
                "0A000",
                "cached plan must not change result type",
            ));
            stale.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&stale).await.unwrap();

            let _ = read_until_sync(&mut s).await;
            let mut closed = Vec::new();
            put_msg(&mut closed, b'3', &[]);
            closed.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&closed).await.unwrap();

            let _ = read_until_sync(&mut s).await;
            let mut ok2 = Vec::new();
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

        let res = tokio::time::timeout(Duration::from_millis(30), pool.query_compiled(&q)).await;
        assert!(res.is_err());

        for _ in 0..20 {
            if saw_cancel.load(Ordering::SeqCst) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        assert!(saw_cancel.load(Ordering::SeqCst));
        assert!(pool.stats().connections_closed >= 1);

        let fresh = pool.query_compiled(&q).await.unwrap();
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
