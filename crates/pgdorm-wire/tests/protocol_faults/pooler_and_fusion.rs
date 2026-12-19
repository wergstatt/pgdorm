//! Transaction-pooler batch recovery, local-setting coalescing, and 1-RTT stream/EXPLAIN fusion.

use pgdorm_compiler::{compile_raw, ProbeTiming};
use pgdorm_ir::Value;
use pgdorm_wire::{PgConfig, PgPool, PoolMode, ProbeSpec, ProbedQuery, TraceRecorder, TxOptions};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::harness::*;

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
