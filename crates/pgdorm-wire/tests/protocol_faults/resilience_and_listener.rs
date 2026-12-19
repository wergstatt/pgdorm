//! LISTEN/NOTIFY reconnection and cloud resilience fault-injection tests.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use pgdorm_wire::{FlushHooks, PgConfig, PgConn, PgPool, PoolMode, WireError};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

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
