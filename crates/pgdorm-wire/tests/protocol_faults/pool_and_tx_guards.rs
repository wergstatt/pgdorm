//! Pool/tx fail-closed guardrails and connection-local DROP TABLE temp-cache clearing.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use pgdorm_compiler::CompiledQuery;
use pgdorm_wire::{PgConfig, PgPool, PoolMode, TxOptions};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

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
