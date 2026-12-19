//! Pool execution modes, explain, streams, transaction timeouts, and savepoint temp rollback.

use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::Value;
use pgdorm_wire::{PgConfig, PgPool, PoolMode, TxOptions};

use crate::harness::*;
use crate::pool_and_tx_server::spawn_pool_exec_fault_server;

#[test]
fn pool_simple_exec_modes_explain_streams_and_tx_timeout_and_savepoint_temp_rollback() {
    block_on(async {
        let (port, srv) = spawn_pool_exec_fault_server().await;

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
