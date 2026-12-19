//! Coverage-probe 1-RTT pipelining, error suffix recovery, streaming, and salvage tests.

use pgdorm_compiler::{compile_raw, ProbeTiming};
use pgdorm_ir::Value;
use pgdorm_wire::{
    PgConfig, PgPool, ProbeSpec, ProbedQuery, TraceRecorder, TxOptions, WireError, WireProbeOutcome,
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
