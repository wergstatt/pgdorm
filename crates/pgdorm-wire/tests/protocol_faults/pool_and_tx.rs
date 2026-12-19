//! Pool execution modes, transaction timeouts, savepoints, and fail-closed guardrails.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::Value;
use pgdorm_wire::{PgConfig, PgPool, PoolMode, TxOptions};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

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
