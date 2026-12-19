//! ParseComplete reconciliation, empty-query resets, encode atomicity, and silent queries.

use pgdorm_compiler::compile_raw;
use pgdorm_ir::Value;
use pgdorm_wire::{FlushHooks, PgConfig, PgConn, PgPool, TxOptions, WireError};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

#[test]
fn parse_complete_reconciliation_empty_query_reset_encode_atomic_and_queries_executed() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            // Wave 1: ParseComplete arrives, Describe fails -> s1 must NOT be cached and MUST be closed on Wave 2!
            let _ = read_until_sync(&mut s).await;
            let mut r1 = Vec::new();
            put_msg(&mut r1, b'1', &[]); // ParseComplete for s1
            r1.extend_from_slice(&error_frame("42P01", "describe failed"));
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Wave 2: Must start with Close('S', "s1") before Parse("s2")!
            let mut wave2_msgs: Vec<(u8, Vec<u8>)> = Vec::new();
            loop {
                let mut hdr = [0u8; 5];
                s.read_exact(&mut hdr).await.unwrap();
                let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                let mut body = vec![0u8; len - 4];
                s.read_exact(&mut body).await.unwrap();
                let tag = hdr[0];
                wave2_msgs.push((tag, body));
                if tag == b'S' {
                    break;
                }
            }
            assert_eq!(wave2_msgs[0].0, b'C');
            assert_eq!(wave2_msgs[0].1, b"Ss1\0");
            assert!(wave2_msgs.iter().any(|(t, _)| *t == b'P'));

            let mut r2 = Vec::new();
            put_msg(&mut r2, b'3', &[]); // CloseComplete for s1
            put_msg(&mut r2, b'1', &[]); // ParseComplete for s2
            put_msg(&mut r2, b't', &0i16.to_be_bytes());
            r2.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut r2, b'2', &[]);
            r2.extend_from_slice(&data_row_int8_text(7, "cached"));
            r2.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r2, b'3', &[]);
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();

            // Wave 3: EmptyQueryResponse followed by cached s2 (no RowDescription on wire!) -> cur_cols MUST reset to s2's columns!
            let tags3 = read_until_sync(&mut s).await;
            // First query is unnamed empty query (P), second query is cached s2 (no second P!)
            assert_eq!(tags3.iter().filter(|&&t| t == b'P').count(), 1);
            let mut r3 = Vec::new();
            put_msg(&mut r3, b'1', &[]);
            put_msg(&mut r3, b'n', &[]);
            put_msg(&mut r3, b'2', &[]);
            put_msg(&mut r3, b'I', &[]); // EmptyQueryResponse!
            put_msg(&mut r3, b'3', &[]);
            put_msg(&mut r3, b'2', &[]); // BindComplete for cached s2
            r3.extend_from_slice(&data_row_int8_text(42, "after-empty"));
            r3.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r3, b'3', &[]);
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();

            // Wave 4: 3-statement pipeline where stmt 0 succeeds and stmt 1 fails -> queries_executed += 1 (not 3!)
            let _ = read_until_sync(&mut s).await;
            let mut r4 = Vec::new();
            push_cmd_ok(&mut r4, "INSERT 0 1");
            r4.extend_from_slice(&error_frame("23505", "boom at stmt 1"));
            r4.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r4).await.unwrap();

            // Wave 5: Stream Parse+Describe succeed, Execute fails -> sN is cached (reused on Wave 6 without re-Parse!)
            let _ = read_until_sync(&mut s).await;
            let mut r5 = Vec::new();
            put_msg(&mut r5, b'1', &[]);
            put_msg(&mut r5, b't', &0i16.to_be_bytes());
            r5.extend_from_slice(&row_desc_int8_text());
            put_msg(&mut r5, b'2', &[]);
            r5.extend_from_slice(&error_frame("57014", "stream exec canceled"));
            r5.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r5).await.unwrap();

            // Wave 6: Re-streaming the same query hits stmt_cache (zero Parse frame!)
            let tags6 = read_until_sync(&mut s).await;
            assert!(
                !tags6.contains(&b'P'),
                "expected cached stream stmt hit, got {tags6:?}"
            );
            let mut r6 = Vec::new();
            put_msg(&mut r6, b'2', &[]);
            r6.extend_from_slice(&data_row_int8_text(99, "stream-hit"));
            r6.extend_from_slice(&command_complete_frame("SELECT 1"));
            put_msg(&mut r6, b'3', &[]);
            r6.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r6).await.unwrap();

            // Wave 7: Stream ParseComplete without RowDescription/NoData -> queued Close(S, sN) on Wave 8!
            let _ = read_until_sync(&mut s).await;
            let mut r7 = Vec::new();
            put_msg(&mut r7, b'1', &[]);
            r7.extend_from_slice(&error_frame("42P01", "stream describe failed"));
            r7.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r7).await.unwrap();

            let mut wave8_msgs: Vec<(u8, Vec<u8>)> = Vec::new();
            loop {
                let mut hdr = [0u8; 5];
                s.read_exact(&mut hdr).await.unwrap();
                let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                let mut body = vec![0u8; len - 4];
                s.read_exact(&mut body).await.unwrap();
                let tag = hdr[0];
                wave8_msgs.push((tag, body));
                if tag == b'S' {
                    break;
                }
            }
            assert_eq!(wave8_msgs[0].0, b'C');
            assert_eq!(wave8_msgs[0].1[0], b'S');
            let mut r8 = Vec::new();
            put_msg(&mut r8, b'3', &[]);
            push_cmd_ok(&mut r8, "SELECT 1");
            r8.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r8).await.unwrap();
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();
        let sel_q = simple_select_query("SELECT id, name FROM guest");

        // Wave 1: Describe fails after ParseComplete
        let e1 = conn
            .query_compiled(&sel_q, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e1, WireError::Postgres(ref pg) if pg.sqlstate == "42P01"));
        assert_eq!(conn.queries_executed(), 0);

        // Wave 2: Closes orphaned s1, parses & caches s2
        let r2 = conn
            .query_compiled(&sel_q, &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r2.rows[0].decode_col(0).unwrap(), Value::Int8(7));
        assert_eq!(conn.queries_executed(), 1);

        // Wave 3: Empty query followed by cached sel_q
        let empty_q = compile_raw(String::new(), vec![], vec![], false);
        let r3 = conn
            .query_pipeline(&[empty_q, sel_q.clone()], &FlushHooks::default())
            .await
            .unwrap();
        assert_eq!(r3.len(), 2);
        assert_eq!(r3[1].rows[0].decode_col(0).unwrap(), Value::Int8(42));
        assert_eq!(
            r3[1].rows[0].decode_col(1).unwrap(),
            Value::Text("after-empty".into())
        );
        assert_eq!(conn.queries_executed(), 3);

        // Wave 4: 3-query pipeline failing at stmt 1 increments queries_executed by 1 (results.len())
        let ins_a = compile_raw("INSERT INTO a VALUES (1)".into(), vec![], vec![], false);
        let ins_b = compile_raw("INSERT INTO b VALUES (1)".into(), vec![], vec![], false);
        let ins_c = compile_raw("INSERT INTO c VALUES (1)".into(), vec![], vec![], false);
        let e4 = conn
            .query_pipeline(&[ins_a, ins_b, ins_c], &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e4, WireError::Postgres(ref pg) if pg.stmt_index == Some(1)));
        assert_eq!(conn.queries_executed(), 4);

        // Encode failure (RECORD param) must fail client-side without touching socket or LRU
        let bad_encode = compile_raw(
            "SELECT $1".into(),
            vec![Value::Record(vec![Value::Int4(1)])],
            vec![pgdorm_ir::PgType::Record],
            true,
        );
        let enc_err = conn
            .query_compiled(&bad_encode, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(enc_err, WireError::Codec(_)));

        // Wave 5 + 6: Stream Execute failure caches parsed stmt so next stream hits cache
        let stream_q = simple_select_query("SELECT id, name FROM stream_tbl");
        let mut st5 = conn.start_stream(&stream_q).await.unwrap();
        let e5 = conn
            .next_stream_batch(&mut st5, 10, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e5, WireError::Postgres(ref pg) if pg.sqlstate == "57014"));

        let mut st6 = conn.start_stream(&stream_q).await.unwrap();
        let b6 = conn
            .next_stream_batch(&mut st6, 10, &FlushHooks::default())
            .await
            .unwrap()
            .unwrap();
        assert_eq!(b6.rows[0].decode_col(0).unwrap(), Value::Int8(99));

        // Wave 7 + 8: Stream Describe failure queues Close(S, sN) on next flush
        let stream_q2 = simple_select_query("SELECT id, name FROM stream_describe_fail");
        let mut st7 = conn.start_stream(&stream_q2).await.unwrap();
        let e7 = conn
            .next_stream_batch(&mut st7, 10, &FlushHooks::default())
            .await
            .unwrap_err();
        assert!(matches!(e7, WireError::Postgres(ref pg) if pg.sqlstate == "42P01"));
        let _ = conn
            .query_compiled(
                &compile_raw("SELECT 1".into(), vec![], vec![], false),
                &FlushHooks::default(),
            )
            .await
            .unwrap();

        srv.await.unwrap();
    });
}

#[test]
fn query_compiled_silent_has_zero_counter_and_trace_impact_on_pool_and_tx() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            let _ = read_startup(&mut s).await;
            write_handshake(&mut s, "19.0").await;

            for _ in 0..2 {
                let _ = read_wave_sqls(&mut s).await;
                let mut resp = Vec::new();
                put_msg(&mut resp, b'1', &[]);
                put_msg(&mut resp, b'2', &[]);
                resp.extend_from_slice(&row_desc_int8_text());
                put_msg(&mut resp, b'C', b"SELECT 0\0");
                put_msg(&mut resp, b'3', &[]);
                resp.extend_from_slice(&ready_frame(b'I'));
                s.write_all(&resp).await.unwrap();
            }
        });

        let cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable"),
            None,
        )
        .unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();
        let q = compile_raw("SELECT 1, 'ok'".into(), vec![], vec![], false);
        let res_pool = pool.query_compiled_silent(&q).await.unwrap();
        assert_eq!(res_pool.rows.len(), 0);
        let st1 = pool.stats();
        assert_eq!(st1.queries_executed, 0);
        assert_eq!(st1.rtts_total, 0);

        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        let res_tx = tx.query_compiled_silent(&q).await.unwrap();
        assert_eq!(res_tx.rows.len(), 0);
        let st2 = pool.stats();
        assert_eq!(st2.queries_executed, 0);
        assert_eq!(st2.rtts_total, 0);
        tx.rollback_with_traces(&[]).await.unwrap();
        let err = tx.query_compiled_silent(&q).await.unwrap_err();
        assert!(matches!(err, WireError::Protocol(_)));
        srv.await.unwrap();
    });
}
