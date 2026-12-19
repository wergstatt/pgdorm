//! Cloud resilience: Terminate, buffer shrink, 57P03 backoff, closed pool, and session attrs.

use std::time::Duration;

use pgdorm_wire::{FlushHooks, PgConfig, PgConn, PgPool, PoolMode, WireError};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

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
