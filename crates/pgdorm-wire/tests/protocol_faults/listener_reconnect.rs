//! LISTEN/NOTIFY buffering, shutdown termination, and fatal-error auto-reconnect tests.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use pgdorm_wire::{PgConfig, PgPool, PoolMode};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

async fn reply_backend_pid(s: &mut tokio::net::TcpStream, pid: &str) {
    let (tag, body) = read_pg_msg(s).await.unwrap();
    assert_eq!(tag, b'Q');
    assert!(String::from_utf8_lossy(&body).contains("pg_backend_pid"));
    let mut r = Vec::new();
    r.extend_from_slice(&row_desc_single("pg_backend_pid", 23, 0));
    r.extend_from_slice(&data_row_single_text(pid));
    r.extend_from_slice(&command_complete_frame("SELECT 1"));
    r.extend_from_slice(&ready_frame(b'I'));
    s.write_all(&r).await.unwrap();
}

#[test]
fn listener_buffers_notifications_received_during_listen_and_unlisten() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "18.1").await;
            reply_backend_pid(&mut s, "4242").await;

            // LISTEN ch1 -> server delivers an async NotificationResponse BEFORE CommandComplete!
            let _ = read_until_sync(&mut s).await;
            let mut resp = Vec::new();
            resp.extend_from_slice(&notification_frame(77, "ch1", "early-msg"));
            resp.extend_from_slice(&command_complete_frame("LISTEN"));
            resp.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp).await.unwrap();

            // UNLISTEN ch1 -> another async notification before CommandComplete
            let _ = read_until_sync(&mut s).await;
            let mut resp2 = Vec::new();
            resp2.extend_from_slice(&notification_frame(78, "ch1", "second-msg"));
            resp2.extend_from_slice(&command_complete_frame("UNLISTEN"));
            resp2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp2).await.unwrap();

            // LISTEN bad_ch -> ErrorResponse
            let _ = read_until_sync(&mut s).await;
            let mut resp3 = Vec::new();
            resp3.extend_from_slice(&error_frame("42601", "bad channel"));
            resp3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&resp3).await.unwrap();

            // Live async notification delivered directly to recv(), then keep socket open until drop
            s.write_all(&notification_frame(79, "ch1", "live-msg"))
                .await
                .unwrap();
            let mut eof = [0u8; 1];
            let _ = s.read(&mut eof).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        assert!(pgdorm_wire::PgListener::connect(
            &cfg.clone().with_pool_mode(PoolMode::Transaction),
            &["ch1".into()]
        )
        .await
        .is_err());
        let mut pg_l = pgdorm_wire::PgListener::connect(&cfg, &["ch1".into()])
            .await
            .unwrap();
        pg_l.unlisten("ch1").await.unwrap();
        assert!(pg_l.listen("bad_ch").await.is_err());
        let n1 = pg_l.recv(Some(1000)).await.unwrap().unwrap();
        assert_eq!(n1.payload, "early-msg");
        let n2 = pg_l.recv(Some(1000)).await.unwrap().unwrap();
        assert_eq!(n2.payload, "second-msg");
        let n3 = pg_l.recv(Some(1000)).await.unwrap().unwrap();
        assert_eq!(n3.payload, "live-msg");
        assert!(pg_l.recv(Some(20)).await.unwrap().is_none());
        drop(pg_l);
        srv.await.unwrap();
    });
}

#[test]
fn listener_shutdown_terminate_unlisten_all_and_auto_reconnect() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();
        let saw_terminate = Arc::new(AtomicBool::new(false));
        let saw_unlisten_all = Arc::new(AtomicBool::new(false));
        let saw_relisten = Arc::new(AtomicBool::new(false));
        let term_flag = Arc::clone(&saw_terminate);
        let unlisten_flag = Arc::clone(&saw_unlisten_all);
        let relisten_flag = Arc::clone(&saw_relisten);

        let srv = tokio::spawn(async move {
            // Conn 0: initial pool startup connection (held open until dropped)
            let _pool_conn = accept_and_handshake(&tcp).await;

            // Conn 1: first listener (auto_reconnect=true), accepts LISTEN, sends one note, drops!
            let mut s1 = accept_and_handshake(&tcp).await;
            reply_backend_pid(&mut s1, "4242").await;
            let (tag, body) = read_pg_msg(&mut s1).await.unwrap();
            assert_eq!(tag, b'Q');
            assert!(String::from_utf8_lossy(&body).contains("LISTEN"));
            let mut ack = Vec::new();
            ack.extend_from_slice(&command_complete_frame("LISTEN"));
            ack.extend_from_slice(&ready_frame(b'I'));
            ack.extend_from_slice(&notification_frame(10, "orders", "before-drop"));
            s1.write_all(&ack).await.unwrap();
            // Wait briefly for client to read, then abruptly drop connection 1
            tokio::time::sleep(Duration::from_millis(30)).await;
            drop(s1);

            // Conn 2: reconnected listener, verifies re-issued LISTEN, sends 2 notes, UNLISTEN *, Terminate
            let mut s2 = accept_and_handshake(&tcp).await;
            let (tag, body) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(tag, b'Q');
            if String::from_utf8_lossy(&body).contains("LISTEN") {
                relisten_flag.store(true, Ordering::SeqCst);
            }
            let mut ack2 = Vec::new();
            ack2.extend_from_slice(&command_complete_frame("LISTEN"));
            ack2.extend_from_slice(&ready_frame(b'I'));
            ack2.extend_from_slice(&notification_frame(11, "orders", "after-reconnect-1"));
            ack2.extend_from_slice(&notification_frame(11, "orders", "after-reconnect-2"));
            s2.write_all(&ack2).await.unwrap();

            // Handle UNLISTEN * and Terminate ('X')
            while let Some((tag, body)) = read_pg_msg(&mut s2).await {
                if tag == b'Q' {
                    let sql = String::from_utf8_lossy(&body);
                    if sql.contains("UNLISTEN *") {
                        unlisten_flag.store(true, Ordering::SeqCst);
                    }
                    let mut r = Vec::new();
                    r.extend_from_slice(&command_complete_frame("UNLISTEN"));
                    r.extend_from_slice(&ready_frame(b'I'));
                    s2.write_all(&r).await.unwrap();
                } else if tag == b'X' {
                    term_flag.store(true, Ordering::SeqCst);
                    break;
                }
            }

            // Conn 3: second listener testing pool.close() waking blocked recv()
            let mut s3 = accept_and_handshake(&tcp).await;
            reply_backend_pid(&mut s3, "4242").await;
            let (tag, _) = read_pg_msg(&mut s3).await.unwrap();
            assert_eq!(tag, b'Q');
            let mut ack3 = Vec::new();
            ack3.extend_from_slice(&command_complete_frame("LISTEN"));
            ack3.extend_from_slice(&ready_frame(b'I'));
            s3.write_all(&ack3).await.unwrap();
            let _ = read_pg_msg(&mut s3).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();

        let mut listener = pool.listen(&["orders".to_owned()], true).await.unwrap();
        let first = listener.recv(Some(2_000)).await.unwrap().unwrap();
        assert_eq!(first.payload, "before-drop");
        assert!(!first.reconnected);

        let second = listener.recv(Some(2_000)).await.unwrap().unwrap();
        assert_eq!(second.payload, "after-reconnect-1");
        assert!(second.reconnected);

        let third = listener.recv(Some(2_000)).await.unwrap().unwrap();
        assert_eq!(third.payload, "after-reconnect-2");
        assert!(!third.reconnected);

        listener.unlisten_all().await.unwrap();
        listener.close().await;

        // Second listener wakes cleanly when pool.close() fires while recv() is blocked
        let mut wake_listener = pool.listen(&["wake_ch".to_owned()], false).await.unwrap();
        let pool_closer = pool.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(30)).await;
            pool_closer.close();
        });
        assert_eq!(wake_listener.recv(Some(5_000)).await.unwrap(), None);
        // Subsequent recv after shutdown returns None immediately
        assert_eq!(wake_listener.recv(None).await.unwrap(), None);
        wake_listener.close().await;

        srv.await.unwrap();
        assert!(saw_relisten.load(Ordering::SeqCst));
        assert!(saw_unlisten_all.load(Ordering::SeqCst));
        assert!(saw_terminate.load(Ordering::SeqCst));
    });
}

#[test]
fn listener_auto_reconnects_on_fatal_57p01_and_surfaces_non_fatal_pg_errors() {
    block_on(async {
        let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = tcp.local_addr().unwrap().port();

        let srv = tokio::spawn(async move {
            let _pool_conn = accept_and_handshake(&tcp).await;

            // Conn 1: accepts LISTEN, sends FATAL 57P01 (admin_shutdown) before closing TCP
            let mut s1 = accept_and_handshake(&tcp).await;
            reply_backend_pid(&mut s1, "4242").await;
            let (tag, _) = read_pg_msg(&mut s1).await.unwrap();
            assert_eq!(tag, b'Q');
            let mut ack1 = Vec::new();
            ack1.extend_from_slice(&command_complete_frame("LISTEN"));
            ack1.extend_from_slice(&ready_frame(b'I'));
            ack1.extend_from_slice(&error_frame(
                "57P01",
                "terminating connection due to administrator command",
            ));
            s1.write_all(&ack1).await.unwrap();
            drop(s1);

            // Conn 2: reconnected listener re-issues LISTEN, receives a note, then a non-fatal 42601 error
            let mut s2 = accept_and_handshake(&tcp).await;
            let (tag, body) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(tag, b'Q');
            assert!(String::from_utf8_lossy(&body).contains("LISTEN"));
            let mut ack2 = Vec::new();
            ack2.extend_from_slice(&command_complete_frame("LISTEN"));
            ack2.extend_from_slice(&ready_frame(b'I'));
            ack2.extend_from_slice(&notification_frame(21, "failover", "recovered"));
            ack2.extend_from_slice(&error_frame("42601", "syntax error"));
            s2.write_all(&ack2).await.unwrap();
            let _ = read_pg_msg(&mut s2).await;
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 2).await.unwrap();

        let mut listener = pool.listen(&["failover".to_owned()], true).await.unwrap();
        let note = listener.recv(Some(3_000)).await.unwrap().unwrap();
        assert_eq!(note.payload, "recovered");
        assert!(note.reconnected);

        // Non-connection PG errors (e.g. 42601) must surface immediately rather than reconnecting
        let err = listener.recv(Some(2_000)).await.unwrap_err();
        assert!(err.to_string().contains("42601"), "unexpected error: {err}");

        listener.close().await;
        pool.close();
        srv.await.unwrap();
    });
}
