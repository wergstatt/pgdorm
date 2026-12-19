//! Prepared statement invalidation and caller-relative statement index remapping.

use pgdorm_compiler::{compile_raw, CompiledQuery};
use pgdorm_ir::Value;
use pgdorm_wire::{
    FlushHooks, PgConfig, PgConn, PgPool, PoolMode, ProbedQuery, TxOptions, WireError,
};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use tokio::io::AsyncWriteExt;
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
