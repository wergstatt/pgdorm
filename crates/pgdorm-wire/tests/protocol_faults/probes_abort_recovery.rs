//! Aborted-tx savepoint skipping, release remap, and recovery-disconnect salvage.

use pgdorm_compiler::{compile_raw, ProbeTiming};
use pgdorm_wire::{
    PgConfig, PgPool, ProbeSpec, ProbedQuery, TraceRecorder, TxOptions, WireError, WireProbeOutcome,
};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::harness::*;

#[test]
fn probed_aborted_tx_savepoint_remap_recovery_salvage_and_before_timeout_isolation() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();

        let srv = tokio::spawn(async move {
            // Conn 1: aborted-tx 25P02 short-circuit (BeforeMain DML + stream), BeforeMain timeout isolation,
            // and mid-pipeline ProbeSavepoint / ProbeRelease error remapping.
            let (mut s1, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s1).await;
            write_handshake(&mut s1, "19.0").await;

            // Wave 1a: BEGIN + failing SELECT puts tx into aborted state (b'E').
            let _sqls1a = read_wave_sqls(&mut s1).await;
            let mut r1a = Vec::new();
            push_cmd_ok(&mut r1a, "BEGIN");
            r1a.extend_from_slice(&error_frame("22012", "division by zero"));
            r1a.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r1a).await.unwrap();

            // Wave 1b: BeforeMain DML inside aborted tx MUST skip SAVEPOINT _pgdorm_cov completely!
            let sqls1b = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls1b, vec!["UPDATE room SET capacity = 1"]);
            let mut r1b = Vec::new();
            r1b.extend_from_slice(&error_frame(
                "25P02",
                "current transaction is aborted, commands ignored until end of transaction block",
            ));
            r1b.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r1b).await.unwrap();

            // Wave 1c: tx.start_stream_with_probe inside aborted tx skips silent savepoint probe!
            let sqls1c = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls1c, vec!["SELECT 'stream_after_abort'"]);
            let mut r1c = Vec::new();
            r1c.extend_from_slice(&error_frame(
                "25P02",
                "current transaction is aborted, commands ignored until end of transaction block",
            ));
            r1c.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r1c).await.unwrap();

            // Rollback aborted tx.
            let _rb1 = read_wave_sqls(&mut s1).await;
            let mut r_rb1 = Vec::new();
            push_cmd_ok(&mut r_rb1, "ROLLBACK");
            r_rb1.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&r_rb1).await.unwrap();

            // Wave 2: BeforeMain DML with statement_timeout_ms runs probe triplet BEFORE save_timeout!
            let sqls2 = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls2[0], "BEGIN");
            assert_eq!(sqls2[1], "SAVEPOINT _pgdorm_cov");
            assert_eq!(sqls2[2], "SELECT ARRAY[true]");
            assert_eq!(sqls2[3], "RELEASE SAVEPOINT _pgdorm_cov");
            assert!(sqls2[4].contains("statement_timeout"));
            assert_eq!(sqls2[5], "UPDATE room SET capacity = 2");
            assert!(sqls2[6].contains("pgdorm._prev_st"));
            assert_eq!(sqls2[7], "COMMIT");
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_cmd_ok(&mut r2, "SAVEPOINT");
            push_probe_ok(&mut r2, &[true], None);
            push_cmd_ok(&mut r2, "RELEASE");
            push_cmd_ok(&mut r2, "SELECT 1");
            push_cmd_ok(&mut r2, "UPDATE 1");
            push_cmd_ok(&mut r2, "SELECT 1");
            push_cmd_ok(&mut r2, "COMMIT");
            r2.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&r2).await.unwrap();

            // Wave 3: Mid-pipeline ProbeRelease failure remaps sql/op_tag/stmt_index to user query!
            let sqls3 = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls3[0], "BEGIN");
            assert_eq!(sqls3[3], "RELEASE SAVEPOINT _pgdorm_cov");
            let mut r3 = Vec::new();
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "SAVEPOINT");
            push_probe_ok(&mut r3, &[true], None);
            r3.extend_from_slice(&error_frame(
                "57014",
                "canceling statement due to user request",
            ));
            r3.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r3).await.unwrap();

            // Wrapper rollback after Wave 3 error.
            let _rb3 = read_wave_sqls(&mut s1).await;
            let mut r_rb3 = Vec::new();
            push_cmd_ok(&mut r_rb3, "ROLLBACK");
            r_rb3.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&r_rb3).await.unwrap();

            // Wave 4: ProbeExec fails on stmt 1 after stmt 0 completed, AND recover_cov_savepoint
            // fails with disconnect -> must salvage stmt 0's completed probe + fire hooks!
            let _sqls4a = read_wave_sqls(&mut s1).await;
            let mut r4a = Vec::new();
            push_cmd_ok(&mut r4a, "BEGIN");
            push_select_text_ok(&mut r4a, "ok0");
            push_cmd_ok(&mut r4a, "SAVEPOINT");
            push_probe_ok(&mut r4a, &[true, false], None);
            push_cmd_ok(&mut r4a, "RELEASE");
            push_select_text_ok(&mut r4a, "ok1");
            push_cmd_ok(&mut r4a, "SAVEPOINT");
            r4a.extend_from_slice(&error_frame("22012", "probe1 boom"));
            r4a.extend_from_slice(&ready_frame(b'E'));
            s1.write_all(&r4a).await.unwrap();

            // Recovery wave (`ROLLBACK TO SAVEPOINT _pgdorm_cov`) fails with PG error + disconnect!
            let sqls4b = read_wave_sqls(&mut s1).await;
            assert_eq!(sqls4b[0], "ROLLBACK TO SAVEPOINT _pgdorm_cov");
            drop(s1);
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        // 1) Aborted-tx 25P02: BeforeMain DML & tx.start_stream_with_probe never leak _pgdorm_cov!
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let _ = tx
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: simple_select_query("SELECT 1 / 0"),
                    probe: None,
                }],
                false,
                &[],
            )
            .await
            .unwrap_err();

        let mut upd_q = compile_raw("UPDATE room SET capacity = 1".into(), vec![], vec![], false);
        upd_q.op_tag = Some("safety.aborted_upd".into());
        let before_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
            timing: ProbeTiming::BeforeMain,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let pe_abort = tx
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: upd_q,
                    probe: Some(before_probe.clone()),
                }],
                false,
                &[],
            )
            .await
            .unwrap_err();
        match pe_abort.error {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "25P02");
                assert_eq!(pg.op_tag.as_deref(), Some("safety.aborted_upd"));
                assert_eq!(pg.sql.as_deref(), Some("UPDATE room SET capacity = 1"));
                assert_eq!(pg.stmt_index, None);
            }
            other => panic!("expected Postgres 25P02, got {other:?}"),
        }

        let mut stream_q = simple_select_query("SELECT 'stream_after_abort'");
        stream_q.op_tag = Some("safety.aborted_stream".into());
        let stream_outcome = tx
            .start_stream_with_probe_and_traces(
                &stream_q,
                &ProbeSpec {
                    probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                },
                &[],
            )
            .await
            .unwrap();
        assert_eq!(stream_outcome, WireProbeOutcome::Skipped);
        let stream_err = tx.next_stream_batch(10).await.unwrap_err();
        match stream_err {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "25P02");
                assert!(pg.sql.as_deref().is_none_or(|s| !s.contains("_pgdorm_cov")));
                assert_eq!(pg.stmt_index, None);
            }
            other => panic!("expected Postgres 25P02 on stream, got {other:?}"),
        }
        tx.rollback_with_traces(&[]).await.unwrap();

        // 2) BeforeMain DML with statement_timeout_ms brackets ONLY UserExec!
        let mut upd_to = compile_raw("UPDATE room SET capacity = 2".into(), vec![], vec![], false);
        upd_to.statement_timeout_ms = Some(25);
        let out2 = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: upd_to,
                    probe: Some(before_probe.clone()),
                }],
                &[],
            )
            .await
            .unwrap();
        assert_eq!(out2[0].0.rows_affected, 1);
        assert_eq!(
            out2[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );

        // 3) ProbeRelease failure remaps sql/op_tag/stmt_index to user item (never leaks _pgdorm_cov).
        let mut upd_rel = compile_raw("UPDATE room SET capacity = 3".into(), vec![], vec![], false);
        upd_rel.op_tag = Some("safety.rel_cancel".into());
        let pe_rel = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: upd_rel,
                    probe: Some(before_probe),
                }],
                &[],
            )
            .await
            .unwrap_err();
        match pe_rel.error {
            WireError::Postgres(pg) => {
                assert_eq!(pg.sqlstate, "57014");
                assert_eq!(pg.op_tag.as_deref(), Some("safety.rel_cancel"));
                assert_eq!(pg.sql.as_deref(), Some("UPDATE room SET capacity = 3"));
                assert_eq!(pg.stmt_index, None);
            }
            other => panic!("expected Postgres 57014, got {other:?}"),
        }

        // 4) recover_cov_savepoint failure salvages earlier completed probes and fires hooks!
        let events_before = tr.snapshot().len();
        let ro_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true, false]".into(), vec![], vec![], false),
            timing: ProbeTiming::ReadOnly,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let pe_rec = pool
            .query_pipeline_with_probes_and_traces(
                &[
                    ProbedQuery {
                        query: simple_select_query("SELECT 'ok0'"),
                        probe: Some(ro_probe.clone()),
                    },
                    ProbedQuery {
                        query: simple_select_query("SELECT 'ok1'"),
                        probe: Some(ro_probe),
                    },
                ],
                &[],
            )
            .await
            .unwrap_err();
        assert_eq!(pe_rec.completed_probes.len(), 2);
        assert_eq!(pe_rec.completed_probes[0].user_idx, 0);
        assert_eq!(
            pe_rec.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![true, false],
                attempted_rows: None,
            }
        );
        assert_eq!(pe_rec.completed_probes[1].user_idx, 1);
        assert!(matches!(
            pe_rec.completed_probes[1].outcome,
            WireProbeOutcome::Error(_)
        ));
        let events_after = tr.snapshot();
        assert_eq!(events_after.len(), events_before + 1);
        assert!(events_after.last().unwrap().error_message.is_some());

        srv.await.unwrap();
    });
}
