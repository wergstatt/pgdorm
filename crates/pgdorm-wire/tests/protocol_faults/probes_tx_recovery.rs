//! Probed transactions, deferred commits, pool-mode observability, and savepoint recovery.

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
fn probed_mixed_begin_deferred_commit_partial_probes_and_observability() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: Mixed [probed ReadOnly SELECT, probe=None SELECT FOR UPDATE] -> plain BEGIN!
            let sqls1 = read_wave_sqls(&mut s).await;
            assert_eq!(sqls1[0], "BEGIN");
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_select_text_ok(&mut r1, "a");
            push_cmd_ok(&mut r1, "SAVEPOINT");
            push_probe_ok(&mut r1, &[true, false], None);
            push_cmd_ok(&mut r1, "RELEASE");
            push_select_text_ok(&mut r1, "b");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: PgTx deferred COMMIT failure -> VisibleControl stmt_index=None + completed_probes
            let _sqls2 = read_wave_sqls(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            push_select_text_ok(&mut r2, "sel");
            push_cmd_ok(&mut r2, "SAVEPOINT");
            push_probe_ok(&mut r2, &[true], None);
            push_cmd_ok(&mut r2, "RELEASE");
            push_cmd_ok(&mut r2, "INSERT 0 1");
            r2.extend_from_slice(&error_frame("23503", "deferred fk violation"));
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: WrapperControl failure (BEGIN fails on standalone pool) -> stmt_index=None
            let _sqls3 = read_wave_sqls(&mut s).await;
            let mut r3 = Vec::new();
            r3.extend_from_slice(&error_frame("25006", "wrapper begin failed"));
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();

            // Wave 4: Direct pool query with statement_timeout_ms isolated to UserExec only + ReadOnly probe error recovery
            let sqls4a = read_wave_sqls(&mut s).await;
            assert_eq!(sqls4a[0], "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
            assert!(sqls4a[1].contains("statement_timeout"));
            assert_eq!(sqls4a[2], "SELECT 'to_ok'");
            assert!(sqls4a[3].contains("pgdorm._prev_st"));
            assert_eq!(sqls4a[4], "SAVEPOINT _pgdorm_cov");
            let mut r4a = Vec::new();
            push_cmd_ok(&mut r4a, "BEGIN");
            push_cmd_ok(&mut r4a, "SELECT 1"); // save timeout
            push_select_text_ok(&mut r4a, "to_ok");
            push_cmd_ok(&mut r4a, "SELECT 1"); // restore timeout before shadow probe!
            push_cmd_ok(&mut r4a, "SAVEPOINT");
            r4a.extend_from_slice(&error_frame("22012", "probe timeout err"));
            r4a.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r4a).await.unwrap();

            let _sqls4b = read_wave_sqls(&mut s).await;
            let mut r4b = Vec::new();
            push_cmd_ok(&mut r4b, "ROLLBACK");
            push_cmd_ok(&mut r4b, "RELEASE");
            r4b.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r4b).await.unwrap();

            // Wave 4c emits COMMIT only (restore timeout already ran before SAVEPOINT!)
            let sqls4c = read_wave_sqls(&mut s).await;
            assert_eq!(sqls4c, vec!["COMMIT"]);
            let mut r4c = Vec::new();
            push_cmd_ok(&mut r4c, "COMMIT");
            r4c.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r4c).await.unwrap();

            // Wave 5: PgTx partial failure with skipped temp_init_key at index 0 remaps user_idx
            // First tx initializes temp_k and commits.
            let _sqls5a = read_wave_sqls(&mut s).await;
            let mut r5a = Vec::new();
            push_cmd_ok(&mut r5a, "BEGIN");
            push_cmd_ok(&mut r5a, "CREATE TABLE");
            push_cmd_ok(&mut r5a, "COMMIT");
            r5a.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r5a).await.unwrap();

            // Second tx skips idx 0 (temp_k), runs idx 1 (probed SELECT), fails at idx 2 (dup INSERT)
            let _sqls5b = read_wave_sqls(&mut s).await;
            let mut r5b = Vec::new();
            push_cmd_ok(&mut r5b, "BEGIN");
            push_select_text_ok(&mut r5b, "kept");
            push_cmd_ok(&mut r5b, "SAVEPOINT");
            push_probe_ok(&mut r5b, &[false, true], None);
            push_cmd_ok(&mut r5b, "RELEASE");
            r5b.extend_from_slice(&error_frame("23505", "dup key"));
            r5b.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r5b).await.unwrap();

            // Tx rollback on drop/explicit rollback
            let _sqls5c = read_wave_sqls(&mut s).await;
            let mut r5c = Vec::new();
            push_cmd_ok(&mut r5c, "ROLLBACK");
            r5c.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r5c).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let tr = TraceRecorder::new();
        pool.set_observer(Some(tr.clone()));

        let ro_probe = ProbeSpec {
            probe_query: compile_raw("SELECT ARRAY[true, false]".into(), vec![], vec![], false),
            timing: ProbeTiming::ReadOnly,
            needs_attempted_count: false,
            has_row_lock: false,
        };
        let mixed = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'a'"),
                probe: Some(ro_probe.clone()),
            },
            ProbedQuery {
                query: simple_select_query("SELECT 'b' FOR UPDATE"),
                probe: None,
            },
        ];
        let res1 = pool
            .query_pipeline_with_probes_and_traces(&mixed, &[])
            .await
            .unwrap();
        assert_eq!(res1.len(), 2);

        // Deferred COMMIT failure in PgTx: stmt_index == None and completed_probes preserved
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let deferred_items = vec![
            ProbedQuery {
                query: simple_select_query("SELECT 'sel'"),
                probe: Some(ProbeSpec {
                    probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                    timing: ProbeTiming::ReadOnly,
                    needs_attempted_count: false,
                    has_row_lock: false,
                }),
            },
            ProbedQuery {
                query: compile_raw("INSERT INTO r VALUES (1)".into(), vec![], vec![], false),
                probe: None,
            },
        ];
        let pe = tx
            .query_pipeline_with_probes_and_traces(&deferred_items, true, &[])
            .await
            .unwrap_err();
        assert!(
            matches!(pe.error, WireError::Postgres(ref pg) if pg.sqlstate == "23503" && pg.stmt_index.is_none())
        );
        assert_eq!(pe.completed_probes.len(), 2);
        assert_eq!(pe.completed_probes[0].user_idx, 0);
        assert_eq!(
            pe.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );
        assert_eq!(pe.completed_probes[1].user_idx, 1);
        assert_eq!(pe.completed_probes[1].rows_affected, Some(1));
        drop(tx);

        // WrapperControl failure -> stmt_index == None
        let pe_wrap = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: simple_select_query("SELECT 'x'"),
                    probe: Some(ro_probe.clone()),
                }],
                &[],
            )
            .await
            .unwrap_err();
        assert!(matches!(pe_wrap.error, WireError::Postgres(ref pg) if pg.stmt_index.is_none()));

        // Direct pool query with statement_timeout_ms: 5 visible statements (BEGIN, save, SELECT, restore, COMMIT)
        let before_events = tr.snapshot().len();
        let before_q = pool.stats().queries_executed;
        let mut q_to = simple_select_query("SELECT 'to_ok'");
        q_to.statement_timeout_ms = Some(500);
        let out_to = pool
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: q_to,
                    probe: Some(ro_probe),
                }],
                &[],
            )
            .await
            .unwrap();
        assert!(matches!(out_to[0].1, WireProbeOutcome::Error(_)));
        let after_events = tr.snapshot();
        assert_eq!(after_events.len(), before_events + 1);
        assert_eq!(after_events.last().unwrap().statements.len(), 5);
        assert_eq!(pool.stats().queries_executed - before_q, 5);

        // PgTx partial failure with skipped temp_init_key at index 0 remaps completed user_idx to 1
        let temp_q = CompiledQuery::from_ddl_sql(
            "CREATE TEMP TABLE stg (id INT) ON COMMIT DELETE ROWS".into(),
            Some("temp_k".into()),
        );
        let mut tx_init = pool.begin(TxOptions::default()).await.unwrap();
        tx_init
            .query_pipeline_with_probes_and_traces(
                &[ProbedQuery {
                    query: temp_q.clone(),
                    probe: None,
                }],
                true,
                &[],
            )
            .await
            .unwrap();

        let mut tx_part = pool.begin(TxOptions::default()).await.unwrap();
        let part_items = vec![
            ProbedQuery {
                query: temp_q,
                probe: None,
            },
            ProbedQuery {
                query: simple_select_query("SELECT 'kept'"),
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
            ProbedQuery {
                query: compile_raw("INSERT INTO dup VALUES (1)".into(), vec![], vec![], false),
                probe: None,
            },
        ];
        let pe_part = tx_part
            .query_pipeline_with_probes_and_traces(&part_items, false, &[])
            .await
            .unwrap_err();
        assert!(
            matches!(pe_part.error, WireError::Postgres(ref pg) if pg.sqlstate == "23505" && pg.stmt_index == Some(2))
        );
        assert_eq!(pe_part.completed_probes.len(), 1);
        assert_eq!(pe_part.completed_probes[0].user_idx, 1);
        assert_eq!(
            pe_part.completed_probes[0].outcome,
            WireProbeOutcome::Hits {
                sql_hits: vec![false, true],
                attempted_rows: None,
            }
        );
        tx_part.rollback_with_traces(&[]).await.unwrap();
        srv.await.unwrap();
    });
}

#[test]
fn probed_transaction_pool_mode_observability_and_0a000_unnamed_recovery() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: PoolMode::Transaction + search_path -> parses named s1 (set_config) & s2 (SELECT)
            let p1 = read_wave_parses(&mut s).await;
            assert_eq!(p1[0].1, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
            assert!(!p1[1].0.is_empty());
            assert!(!p1[2].0.is_empty());
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            push_cmd_ok(&mut r1, "SELECT 1"); // search_path
            push_select_text_ok(&mut r1, "v1");
            push_cmd_ok(&mut r1, "SAVEPOINT");
            push_probe_ok(&mut r1, &[true], None);
            push_cmd_ok(&mut r1, "RELEASE");
            push_cmd_ok(&mut r1, "COMMIT");
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Cached s1 + s2 hit PgBouncer stale plan 0A000 on SELECT!
            let _p2 = read_wave_parses(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "BEGIN");
            // Cached set_config under PoolMode::Transaction sends Bind + Describe(P) + Execute + Close(P)
            put_msg(&mut r2, b'2', &[]);
            put_msg(&mut r2, b'n', &[]);
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            // Cached SELECT hits 0A000
            r2.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "cached plan must not change result type",
                "RevalidateCachedQuery",
            ));
            r2.extend_from_slice(&ready_frame(b'E'));
            s.write_all(&r2).await.unwrap();

            // Rollback wrapper tx
            let rb = read_wave_parses(&mut s).await;
            assert_eq!(rb[0].1, "ROLLBACK");
            let mut r_rb = Vec::new();
            r_rb.extend_from_slice(&command_complete_frame("ROLLBACK"));
            r_rb.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r_rb).await.unwrap();

            // Wave 3: Retry MUST queue Close(S) for evicted s1 & s2 in the same flush and parse
            // unnamed "" for both set_config and SELECT!
            let p3 = read_wave_parses(&mut s).await;
            assert_eq!(p3[1].0, "");
            assert_eq!(p3[2].0, "");
            assert_eq!(p3[2].1, "SELECT 'after_alter'");
            let mut r3 = Vec::new();
            put_msg(&mut r3, b'3', &[]);
            put_msg(&mut r3, b'3', &[]);
            push_cmd_ok(&mut r3, "BEGIN");
            push_cmd_ok(&mut r3, "SELECT 1");
            push_select_text_ok(&mut r3, "v2");
            push_cmd_ok(&mut r3, "SAVEPOINT");
            push_probe_ok(&mut r3, &[true], None);
            push_cmd_ok(&mut r3, "RELEASE");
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

        let mut q = simple_select_query("SELECT 'after_alter'");
        q.shape_hash = 0xCAFE_BABE_0001;
        q.is_safe_to_cache_prepared = true;
        let item = ProbedQuery {
            query: q,
            probe: Some(ProbeSpec {
                probe_query: compile_raw("SELECT ARRAY[true]".into(), vec![], vec![], false),
                timing: ProbeTiming::ReadOnly,
                needs_attempted_count: false,
                has_row_lock: false,
            }),
        };

        // First call: 4 visible statements (BEGIN, set_config, SELECT, COMMIT)
        let out1 = pool
            .query_pipeline_with_probes_and_traces(std::slice::from_ref(&item), &[])
            .await
            .unwrap();
        assert_eq!(
            out1[0].0.rows[0].decode_col(0).unwrap(),
            Value::Text("v1".into())
        );
        let events1 = tr.snapshot();
        assert_eq!(events1.len(), 1);
        assert_eq!(events1[0].statements.len(), 4);
        assert_eq!(pool.stats().queries_executed, 4);

        // Second call: hits 0A000, pins unnamed, retries, and succeeds!
        let out2 = pool
            .query_pipeline_with_probes_and_traces(&[item], &[])
            .await
            .unwrap();
        assert_eq!(
            out2[0].0.rows[0].decode_col(0).unwrap(),
            Value::Text("v2".into())
        );
        assert_eq!(
            out2[0].1,
            WireProbeOutcome::Hits {
                sql_hits: vec![true],
                attempted_rows: None,
            }
        );
        srv.await.unwrap();
    });
}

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
