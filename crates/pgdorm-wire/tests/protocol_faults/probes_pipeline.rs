//! Coverage-probe 1-RTT pipelining, error suffix recovery, streaming, and salvage tests.

use pgdorm_compiler::{compile_raw, CompiledQuery, ProbeTiming};
use pgdorm_ir::Value;
use pgdorm_wire::{
    PgConfig, PgPool, PoolMode, ProbeSpec, ProbedQuery, TraceRecorder, TxOptions, WireError,
    WireProbeOutcome,
};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::harness::*;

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
