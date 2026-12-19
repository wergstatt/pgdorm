//! TCP fragmentation, malformed wire frames, OID fallback, and in-flight cancellation tests.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use pgdorm_ir::Value;
use pgdorm_wire::{FlushHooks, PgConfig, PgConn, PgPool, WireError};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::harness::*;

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
