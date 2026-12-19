//! Prepared statement invalidation, index remapping, ParseComplete reconciliation, and silent queries.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use pgdorm_compiler::{compile_raw, CompiledQuery};
use pgdorm_ir::Value;
use pgdorm_wire::{
    FlushHooks, PgConfig, PgConn, PgPool, PoolMode, ProbedQuery, TxOptions, WireError,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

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
