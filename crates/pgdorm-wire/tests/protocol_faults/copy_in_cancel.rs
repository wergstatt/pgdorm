//! Protocol-fault tests for cancelled `PgTx.copy_in` recovery (pre-handshake + mid-stream)
//! and `execute_simple` SQL/caret attachment on `ErrorResponse`.

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll, Waker};

use pgdorm_ir::{PgType, Value};
use pgdorm_wire::{CopyInSpec, PgConfig, PgPool, TxOptions, WireError};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpListener;

use crate::copy_in::{copy_in_response_frame, read_copy_stream};
use crate::harness::*;

struct NotifyWaker(tokio::sync::Notify);

impl std::task::Wake for NotifyWaker {
    fn wake(self: Arc<Self>) {
        self.0.notify_one();
    }

    fn wake_by_ref(self: &Arc<Self>) {
        self.0.notify_one();
    }
}

async fn cancel_on<F: Future>(mut stop: tokio::sync::oneshot::Receiver<()>, fut: F) {
    let mut fut = std::pin::pin!(fut);
    std::future::poll_fn(|cx| {
        if Pin::new(&mut stop).poll(cx).is_ready() {
            return Poll::Ready(());
        }
        if fut.as_mut().poll(cx).is_ready() {
            panic!("copy_in unexpectedly completed before cancel signal");
        }
        Poll::Pending
    })
    .await;
}

/// Drive `fut` through `COPY` send -> `CopyInResponse` -> chunk 1 `CopyData` flush, then pause
/// polling `fut` until the loopback server confirms receipt of chunk 1 (`chunk_seen`).
///
/// Isolating `fut`'s waker prevents `stream_copy_rows`'s post-chunk `yield_now()` from re-polling
/// `fut` into subsequent chunks under CPU contention (which could fill the loopback TCP buffer
/// and drop `fut` mid-`write_all` with `write_dirty = true`).
async fn cancel_after_first_copy_chunk<F: Future>(
    q_seen: tokio::sync::oneshot::Receiver<()>,
    send_resp: tokio::sync::oneshot::Sender<()>,
    chunk_seen: tokio::sync::oneshot::Receiver<()>,
    fut: F,
) {
    let mut fut = std::pin::pin!(fut);
    let wake = Arc::new(NotifyWaker(tokio::sync::Notify::new()));
    let waker = Waker::from(Arc::clone(&wake));

    {
        let mut q_seen = std::pin::pin!(q_seen);
        let mut wake_notified = std::pin::pin!(wake.0.notified());
        std::future::poll_fn(|cx| {
            if q_seen.as_mut().poll(cx).is_ready() {
                return Poll::Ready(());
            }
            loop {
                if fut
                    .as_mut()
                    .poll(&mut Context::from_waker(&waker))
                    .is_ready()
                {
                    panic!("copy_in unexpectedly completed before CopyInResponse");
                }
                if wake_notified.as_mut().poll(cx).is_ready() {
                    wake_notified.set(wake.0.notified());
                    if q_seen.as_mut().poll(cx).is_ready() {
                        return Poll::Ready(());
                    }
                    continue;
                }
                return Poll::Pending;
            }
        })
        .await;
    }

    let mut resp_ready = std::pin::pin!(wake.0.notified());
    resp_ready.as_mut().enable();
    send_resp.send(()).unwrap();
    resp_ready.await;
    if fut
        .as_mut()
        .poll(&mut Context::from_waker(&waker))
        .is_ready()
    {
        panic!("copy_in unexpectedly completed before chunk 1 cancel");
    }
    chunk_seen.await.unwrap();
}

#[test]
fn copy_in_tx_cancel_both_windows_and_simple_exec_error_sql() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let (a_seen_tx, a_seen_rx) = tokio::sync::oneshot::channel::<()>();
        let (a_drop_tx, a_drop_rx) = tokio::sync::oneshot::channel::<()>();
        let (b_q_seen_tx, b_q_seen_rx) = tokio::sync::oneshot::channel::<()>();
        let (b_send_resp_tx, b_send_resp_rx) = tokio::sync::oneshot::channel::<()>();
        let (b_chunk_tx, b_chunk_rx) = tokio::sync::oneshot::channel::<()>();
        let (b_drop_tx, b_drop_rx) = tokio::sync::oneshot::channel::<()>();

        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&listener).await;

            // 1. execute_simple error attaches pg.sql and formats caret snippet from 'P' position.
            assert_eq!(read_pg_msg(&mut s).await.unwrap().0, b'Q');
            let mut err_body = Vec::new();
            for (c, v) in [
                (b'S', "ERROR"),
                (b'C', "42601"),
                (b'M', "syntax error"),
                (b'P', "14"),
            ] {
                err_body.push(c);
                err_body.extend_from_slice(v.as_bytes());
                err_body.push(0);
            }
            err_body.push(0);
            let mut r_simple = Vec::new();
            put_msg(&mut r_simple, b'E', &err_body);
            r_simple.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r_simple).await.unwrap();

            let mut rb = Vec::new();
            push_cmd_ok(&mut rb, "BEGIN");
            rb.extend_from_slice(&ready_frame(b'T'));
            let mut r_fail = Vec::new();
            r_fail.extend_from_slice(&error_frame("57014", "COPY cancelled"));
            r_fail.extend_from_slice(&ready_frame(b'E'));
            let mut r_sp_rb = Vec::new();
            push_cmd_ok(&mut r_sp_rb, "ROLLBACK");
            push_cmd_ok(&mut r_sp_rb, "RELEASE");
            r_sp_rb.extend_from_slice(&ready_frame(b'T'));
            let mut r_cm = Vec::new();
            push_cmd_ok(&mut r_cm, "COMMIT");
            r_cm.extend_from_slice(&ready_frame(b'I'));

            // 2. Window A: PgTx.copy_in cancelled AFTER sending COPY and BEFORE CopyInResponse.
            // Subsequent rollback_to_savepoint drains CopyInResponse -> CopyFail -> recovers tx!
            assert_eq!(read_wave_sqls(&mut s).await, vec!["BEGIN"]);
            s.write_all(&rb).await.unwrap();
            assert_eq!(read_pg_msg(&mut s).await.unwrap().0, b'Q');
            let _ = a_seen_tx.send(());
            let _ = a_drop_rx.await;
            s.write_all(&copy_in_response_frame(1, 1)).await.unwrap();
            assert_eq!(
                read_copy_stream(&mut s).await.1.as_deref(),
                Some("cancelled")
            );
            s.write_all(&r_fail).await.unwrap();
            assert_eq!(
                read_wave_sqls(&mut s).await,
                vec!["ROLLBACK TO SAVEPOINT sp1", "RELEASE SAVEPOINT sp1"]
            );
            s.write_all(&r_sp_rb).await.unwrap();
            assert_eq!(read_wave_sqls(&mut s).await, vec!["COMMIT"]);
            s.write_all(&r_cm).await.unwrap();

            // 3. Window B: PgTx.copy_in cancelled AFTER CopyInResponse + chunk 1 CopyData.
            // Subsequent rollback_to_savepoint immediately sends CopyFail -> recovers tx!
            assert_eq!(read_wave_sqls(&mut s).await, vec!["BEGIN"]);
            s.write_all(&rb).await.unwrap();
            assert_eq!(read_pg_msg(&mut s).await.unwrap().0, b'Q');
            let _ = b_q_seen_tx.send(());
            let _ = b_send_resp_rx.await;
            s.write_all(&copy_in_response_frame(1, 2)).await.unwrap();
            s.flush().await.unwrap();
            assert_eq!(read_pg_msg(&mut s).await.unwrap().0, b'd');
            let _ = b_chunk_tx.send(());
            let _ = b_drop_rx.await;
            let (trailing_copy_data, cancel_reason) = read_copy_stream(&mut s).await;
            assert!(
                trailing_copy_data.is_empty(),
                "expected cancellation right after chunk 1 without trailing CopyData"
            );
            assert_eq!(cancel_reason.as_deref(), Some("cancelled"));
            s.write_all(&r_fail).await.unwrap();
            assert_eq!(
                read_wave_sqls(&mut s).await,
                vec!["ROLLBACK TO SAVEPOINT sp2", "RELEASE SAVEPOINT sp2"]
            );
            s.write_all(&r_sp_rb).await.unwrap();
            assert_eq!(read_wave_sqls(&mut s).await, vec!["COMMIT"]);
            s.write_all(&r_cm).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let simple_err = pool
            .execute_simple("CREATE TABLE BAD SYNTAX")
            .await
            .err()
            .unwrap();
        let rendered = simple_err.to_string();
        assert!(matches!(
            simple_err,
            WireError::Postgres(ref pg)
                if pg.sql.as_deref() == Some("CREATE TABLE BAD SYNTAX") && pg.position == Some(14)
        ));
        assert!(rendered.contains("at line 1, column 14:"), "{rendered}");

        let one_row = CopyInSpec {
            schema: None,
            table: "items".into(),
            columns: vec!["id".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)]],
        };
        let mut tx_a = pool.begin(TxOptions::default()).await.unwrap();
        cancel_on(a_seen_rx, tx_a.copy_in_with_traces(&one_row, &[])).await;
        let _ = a_drop_tx.send(());
        tx_a.rollback_to_savepoint_with_traces("sp1", &[])
            .await
            .unwrap();
        tx_a.commit_with_traces(&[]).await.unwrap();

        let big = "x".repeat(66_000);
        let multi_chunk = CopyInSpec {
            schema: None,
            table: "items".into(),
            columns: vec!["id".into(), "payload".into()],
            column_types: vec![PgType::Int4, PgType::Text],
            column_arrays: vec![
                (1..=2).map(Value::Int4).collect(),
                (1..=2).map(|_| Value::Text(big.clone())).collect(),
            ],
        };
        let mut tx_b = pool.begin(TxOptions::default()).await.unwrap();
        cancel_after_first_copy_chunk(
            b_q_seen_rx,
            b_send_resp_tx,
            b_chunk_rx,
            tx_b.copy_in_with_traces(&multi_chunk, &[]),
        )
        .await;
        let _ = b_drop_tx.send(());
        tx_b.rollback_to_savepoint_with_traces("sp2", &[])
            .await
            .unwrap();
        tx_b.commit_with_traces(&[]).await.unwrap();

        srv.await.unwrap();
    });
}
