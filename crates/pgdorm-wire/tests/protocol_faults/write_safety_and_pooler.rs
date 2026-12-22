//! Protocol fault-injection tests for write-replay prevention, aborted commits, tx cancel
//! poisoning, client-side deadlines, new-connection PgBouncer `0A000` retry, pooler detection,
//! DSN diagnostics, multi-host error aggregation, and `primary`/`standby` session attrs.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use pgdorm_compiler::{compile_raw, CompiledQuery};
use pgdorm_wire::{PgConfig, PgListener, PgPool, PoolMode, TxOptions, WireError};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::harness::*;

fn make_retry_safe_select(sql: &str) -> CompiledQuery {
    let mut q = compile_raw(sql.to_owned(), vec![], vec![], true);
    q.is_retry_safe = true;
    q
}

async fn accept_handshake_skip_cancel(tcp: &TcpListener) -> tokio::net::TcpStream {
    loop {
        let (mut s, _) = tcp.accept().await.unwrap();
        let mut len_buf = [0u8; 4];
        tokio::io::AsyncReadExt::read_exact(&mut s, &mut len_buf)
            .await
            .unwrap();
        let len = i32::from_be_bytes(len_buf) as usize;
        let mut body = vec![0u8; len - 4];
        tokio::io::AsyncReadExt::read_exact(&mut s, &mut body)
            .await
            .unwrap();
        if body.len() >= 4 && body[..4] == 80_877_102i32.to_be_bytes() {
            continue;
        }
        if body == 80_877_103i32.to_be_bytes() {
            s.write_all(b"N").await.unwrap();
            let _ = read_startup(&mut s).await;
        }
        write_handshake(&mut s, "18.1").await;
        return s;
    }
}

#[test]
fn ack_loss_replays_retry_safe_read_but_never_replays_write() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let write_hits = Arc::new(AtomicUsize::new(0));
        let write_hits_srv = Arc::clone(&write_hits);

        let srv = tokio::spawn(async move {
            // Conn 0: initial pool warmup & idle return, then receives write -> drops WITHOUT reply!
            let mut c0 = accept_handshake_skip_cancel(&tcp).await;
            let _ = read_until_sync(&mut c0).await;
            let mut r = Vec::new();
            push_select_single_ok(&mut r, "v", 25, 0, "warm", "SELECT 1");
            write_ready_wave(&mut c0, &mut r, b'I').await;

            // Write arrives on reused conn 0 -> server "commits" then cuts TCP with 0 reply bytes!
            let _ = read_until_sync(&mut c0).await;
            write_hits_srv.fetch_add(1, Ordering::SeqCst);
            drop(c0);

            // Conn 1: warmup for read-only ack-loss test, then drops reused conn on read
            let mut c1 = accept_handshake_skip_cancel(&tcp).await;
            let _ = read_until_sync(&mut c1).await;
            let mut r1 = Vec::new();
            push_select_single_ok(&mut r1, "v", 25, 0, "ok1", "SELECT 1");
            write_ready_wave(&mut c1, &mut r1, b'I').await;
            let _ = read_until_sync(&mut c1).await;
            drop(c1);

            // Conn 2: fresh retry for retry-safe SELECT succeeds!
            let mut c2 = accept_handshake_skip_cancel(&tcp).await;
            let _ = read_until_sync(&mut c2).await;
            let mut r2 = Vec::new();
            push_select_single_ok(&mut r2, "v", 25, 0, "retried", "SELECT 1");
            write_ready_wave(&mut c2, &mut r2, b'I').await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let warm = make_retry_safe_select("SELECT 'warm'");
        assert_eq!(
            pool.query_compiled_with_traces(&warm, &[])
                .await
                .unwrap()
                .rows
                .len(),
            1
        );

        let write_q = compile_raw("INSERT INTO t VALUES (1)".into(), vec![], vec![], true);
        let err = pool
            .query_compiled_with_traces(&write_q, &[])
            .await
            .unwrap_err();
        assert!(
            matches!(err, WireError::OutcomeUnknown(_)),
            "expected OutcomeUnknown on lost write reply, got: {err:?}"
        );
        assert_eq!(write_hits.load(Ordering::SeqCst), 1);

        let read_q = make_retry_safe_select("SELECT 'read'");
        assert_eq!(
            pool.query_compiled_with_traces(&read_q, &[])
                .await
                .unwrap()
                .rows
                .len(),
            1
        );
        let retried = pool.query_compiled_with_traces(&read_q, &[]).await.unwrap();
        assert_eq!(retried.rows.len(), 1);

        drop(pool);
        srv.await.unwrap();
    });
}

#[test]
fn idle_closed_socket_evicted_before_write_send() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            // Conn 0: serve warm query, then immediately close socket while idle in pool!
            let mut c0 = accept_and_handshake(&tcp).await;
            let _ = read_until_sync(&mut c0).await;
            let mut r = Vec::new();
            push_select_single_ok(&mut r, "v", 25, 0, "warm", "SELECT 1");
            write_ready_wave(&mut c0, &mut r, b'I').await;
            drop(c0);

            // Conn 1: fresh connection receives the write cleanly on first attempt!
            let mut c1 = accept_and_handshake(&tcp).await;
            let _ = read_until_sync(&mut c1).await;
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "INSERT 0 1");
            write_ready_wave(&mut c1, &mut r1, b'I').await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        pool.query_compiled_with_traces(&make_retry_safe_select("SELECT 1"), &[])
            .await
            .unwrap();
        // Give kernel a brief moment to deliver FIN on idle socket
        tokio::time::sleep(Duration::from_millis(30)).await;

        let write_q = compile_raw("INSERT INTO t VALUES (1)".into(), vec![], vec![], true);
        let res = pool
            .query_compiled_with_traces(&write_q, &[])
            .await
            .unwrap();
        assert_eq!(res.rows_affected, 1);

        drop(pool);
        srv.await.unwrap();
    });
}

#[test]
fn aborted_tx_commit_returning_rollback_tag_raises_transaction_aborted() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&tcp).await;
            // Wave 1: BEGIN + INSERT -> PG responds with unique violation (23505) & tx_status 'E'
            let _ = read_until_sync(&mut s).await;
            let mut r1 = Vec::new();
            push_cmd_ok(&mut r1, "BEGIN");
            r1.extend_from_slice(&error_frame("23505", "duplicate key"));
            write_ready_wave(&mut s, &mut r1, b'E').await;

            // Wave 2: COMMIT -> PG responds CommandComplete("ROLLBACK") + ReadyForQuery('I')!
            let _ = read_until_sync(&mut s).await;
            let mut r2 = Vec::new();
            push_cmd_ok(&mut r2, "ROLLBACK");
            write_ready_wave(&mut s, &mut r2, b'I').await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let ins = compile_raw("INSERT INTO m VALUES (1)".into(), vec![], vec![], true);
        assert!(tx.query_compiled_with_traces(&ins, &[]).await.is_err());

        let commit_err = tx.commit_with_traces(&[]).await.unwrap_err();
        assert!(
            matches!(commit_err, WireError::TransactionAborted(_)),
            "expected TransactionAborted on ROLLBACK tag, got: {commit_err:?}"
        );
        // Connection returned cleanly to idle pool (tx_status 'I')
        assert_eq!(pool.stats().connections_idle, 1);
        drop(pool);
        srv.await.unwrap();
    });
}

#[test]
fn cancelled_in_flight_tx_poisons_transaction_and_sends_cancel_request() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let saw_cancel = Arc::new(AtomicUsize::new(0));
        let saw_cancel_srv = Arc::clone(&saw_cancel);

        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&tcp).await;
            // Read query and intentionally never reply so client cancels via timeout
            let _ = read_until_sync(&mut s).await;
            // Expect out-of-band CancelRequest connection
            if let Ok((mut cancel_sock, _)) =
                tokio::time::timeout(Duration::from_secs(2), tcp.accept())
                    .await
                    .unwrap()
            {
                let mut buf = [0u8; 16];
                if tokio::io::AsyncReadExt::read_exact(&mut cancel_sock, &mut buf)
                    .await
                    .is_ok()
                {
                    let code = i32::from_be_bytes([buf[4], buf[5], buf[6], buf[7]]);
                    if code == 80877102 {
                        saw_cancel_srv.fetch_add(1, Ordering::SeqCst);
                    }
                }
            }
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let slow = compile_raw("UPDATE t SET v = 1".into(), vec![], vec![], true);
        assert!(tokio::time::timeout(
            Duration::from_millis(40),
            tx.query_compiled_with_traces(&slow, &[])
        )
        .await
        .is_err());

        // Subsequent statement and commit MUST fail with TransactionAborted
        assert!(matches!(
            tx.query_compiled_with_traces(&slow, &[]).await.unwrap_err(),
            WireError::TransactionAborted(_)
        ));
        assert!(matches!(
            tx.commit_with_traces(&[]).await.unwrap_err(),
            WireError::TransactionAborted(_)
        ));
        // Rollback succeeds cleanly
        tx.rollback_with_traces(&[]).await.unwrap();

        srv.await.unwrap();
        assert_eq!(saw_cancel.load(Ordering::SeqCst), 1);
    });
}

#[test]
fn silent_server_triggers_client_deadline_for_statement_timeout() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&tcp).await;
            let _ = read_until_sync(&mut s).await;
            // Hold open silently without replying
            tokio::time::sleep(Duration::from_secs(2)).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let mut q = make_retry_safe_select("SELECT pg_sleep(10)");
        q.statement_timeout_ms = Some(50); // deadline = 50 + 250 = 300ms
        let started = std::time::Instant::now();
        let err = pool.query_compiled_with_traces(&q, &[]).await.unwrap_err();
        assert!(
            matches!(err, WireError::ClientTimeout(_)),
            "expected ClientTimeout, got: {err:?}"
        );
        assert!(started.elapsed() < Duration::from_secs(2));
        srv.abort();
    });
}

#[test]
fn pgbouncer_new_conn_retries_0a000_revalidate_with_unnamed_and_pooler_detection_works() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            // Conn 0 (Transaction mode): cold 0A000 RevalidateCachedQuery -> unnamed retry succeeds
            let mut s0 = accept_and_handshake(&tcp).await;
            let _ = read_until_sync(&mut s0).await;
            let mut err_wave = Vec::new();
            err_wave.extend_from_slice(&error_frame_with_routine(
                "0A000",
                "cached plan must not change result type",
                "RevalidateCachedQuery",
            ));
            write_ready_wave(&mut s0, &mut err_wave, b'I').await;

            let _ = read_until_sync(&mut s0).await;
            let mut ok_wave = Vec::new();
            push_select_single_ok(&mut ok_wave, "v", 25, 0, "fresh-plan", "SELECT 1");
            write_ready_wave(&mut s0, &mut ok_wave, b'I').await;

            // Conn 1 (probe_pooler_pid): server pg_backend_pid() = 303 != BackendKeyData pid 4242
            let mut s1 = accept_and_handshake(&tcp).await;
            let _ = read_pg_msg(&mut s1).await;
            let mut pid_r = Vec::new();
            pid_r.extend_from_slice(&row_desc_single("pg_backend_pid", 23, 0));
            pid_r.extend_from_slice(&data_row_single_text("303"));
            pid_r.extend_from_slice(&command_complete_frame("SELECT 1"));
            pid_r.extend_from_slice(&ready_frame(b'I'));
            s1.write_all(&pid_r).await.unwrap();
            let _ = read_pg_msg(&mut s1).await;

            // Conn 2 (Direct listen -> PoolerDetected!)
            let mut s2 = accept_and_handshake(&tcp).await;
            let _ = read_pg_msg(&mut s2).await;
            s2.write_all(&pid_r).await.unwrap();
            let _ = read_pg_msg(&mut s2).await;

            // Conn 3 (Session listen -> allowed without failing!)
            let mut s3 = accept_and_handshake(&tcp).await;
            let _ = read_pg_msg(&mut s3).await;
            let mut l_ack = Vec::new();
            l_ack.extend_from_slice(&command_complete_frame("LISTEN"));
            l_ack.extend_from_slice(&ready_frame(b'I'));
            s3.write_all(&l_ack).await.unwrap();
            let _ = read_pg_msg(&mut s3).await;
        });

        let base_cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let tx_pool = PgPool::connect(base_cfg.clone().with_pool_mode(PoolMode::Transaction), 1)
            .await
            .unwrap();
        let q = make_retry_safe_select("SELECT v FROM t");
        let res = tx_pool.query_compiled_with_traces(&q, &[]).await.unwrap();
        assert_eq!(res.rows.len(), 1);
        drop(tx_pool);

        let direct_pool = PgPool::connect(base_cfg.clone(), 1).await.unwrap();
        assert_eq!(
            direct_pool.probe_pooler_pid().await.unwrap(),
            Some((4242, 303))
        );
        drop(direct_pool);

        let err = PgListener::connect(&base_cfg, &["ch".into()])
            .await
            .err()
            .unwrap();
        assert!(
            matches!(err, WireError::PoolerDetected(_)),
            "expected PoolerDetected, got: {err:?}"
        );

        let sess = PgListener::connect(&base_cfg.with_pool_mode(PoolMode::Session), &["ch".into()])
            .await
            .unwrap();
        sess.close().await;
        srv.await.unwrap();
    });
}
