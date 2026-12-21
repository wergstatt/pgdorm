//! Protocol-fault tests for `COPY ... FROM STDIN` (binary `PGCOPY`, text fallback, errors,
//! `CopyFail` abort recovery, `PgTx`, and `PoolMode::Transaction` `search_path`).

use pgdorm_ir::{PgType, Value};
use pgdorm_wire::{CopyInSpec, PgConfig, PgPool, PoolMode, TraceRecorder, TxOptions, WireError};
use tokio::io::AsyncWriteExt;
use tokio::net::{TcpListener, TcpStream};

use crate::harness::*;

pub(crate) fn copy_in_response_frame(format: u8, ncols: i16) -> Vec<u8> {
    let mut payload = Vec::with_capacity(3 + (ncols as usize) * 2);
    payload.push(format);
    payload.extend_from_slice(&ncols.to_be_bytes());
    for _ in 0..ncols {
        payload.extend_from_slice(&(i16::from(format)).to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'G', &payload);
    out
}

pub(crate) async fn read_copy_stream(s: &mut TcpStream) -> (Vec<u8>, Option<String>) {
    let mut data = Vec::new();
    while let Some((tag, body)) = read_pg_msg(s).await {
        match tag {
            b'd' => data.extend_from_slice(&body),
            b'c' => return (data, None),
            b'f' => {
                let msg = String::from_utf8_lossy(body.split(|&b| b == 0).next().unwrap_or(&[]))
                    .into_owned();
                return (data, Some(msg));
            }
            other => panic!("unexpected frontend copy tag: {}", other as char),
        }
    }
    panic!("EOF before CopyDone/CopyFail");
}

#[test]
fn copy_in_binary_and_text_fallback_streaming_and_empty_rows() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&listener).await;

            // Round 1: Binary COPY with multi-chunk payload (>64 KiB) + NULL cell.
            let (tag1, body1) = read_pg_msg(&mut s).await.unwrap();
            assert_eq!(tag1, b'Q');
            let sql1 = String::from_utf8_lossy(body1.split(|&b| b == 0).next().unwrap());
            assert_eq!(
                sql1,
                "COPY ops.items (id, payload) FROM STDIN WITH (FORMAT binary)"
            );
            s.write_all(&copy_in_response_frame(1, 2)).await.unwrap();
            let (raw1, fail1) = read_copy_stream(&mut s).await;
            assert!(fail1.is_none());
            assert!(raw1.starts_with(b"PGCOPY\n\xff\r\n\0\0\0\0\0\0\0\0\0"));
            assert!(raw1.ends_with(&(-1i16).to_be_bytes()));
            assert!(raw1.len() > 70_000);
            let mut r1 = Vec::new();
            r1.extend_from_slice(&command_complete_frame("COPY 3"));
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Round 2: Custom type triggers automatic FORMAT text fallback (>64 KiB multi-chunk).
            let (tag2, body2) = read_pg_msg(&mut s).await.unwrap();
            assert_eq!(tag2, b'Q');
            let sql2 = String::from_utf8_lossy(body2.split(|&b| b == 0).next().unwrap());
            assert_eq!(
                sql2,
                "COPY embeddings (id, vec) FROM STDIN WITH (FORMAT text)"
            );
            s.write_all(&copy_in_response_frame(0, 2)).await.unwrap();
            let (raw2, fail2) = read_copy_stream(&mut s).await;
            assert!(fail2.is_none());
            let txt2 = String::from_utf8(raw2).unwrap();
            assert!(txt2.len() > 70_000);
            assert!(txt2.ends_with("\n3\t\\N\n"));
            let mut r2 = Vec::new();
            r2.extend_from_slice(&command_complete_frame("COPY 3"));
            r2.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r2).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        // Empty rows fast-path: 0 RTTs, returns 0.
        let empty = CopyInSpec {
            schema: Some("ops".into()),
            table: "items".into(),
            columns: vec!["id".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![]],
        };
        assert_eq!(pool.copy_in_with_traces(&empty, &[]).await.unwrap(), 0);

        let big_str = "x".repeat(40_000);
        let trace = TraceRecorder::new();
        let bin_spec = CopyInSpec {
            schema: Some("ops".into()),
            table: "items".into(),
            columns: vec!["id".into(), "payload".into()],
            column_types: vec![PgType::Int4, PgType::Text],
            column_arrays: vec![
                vec![Value::Int4(1), Value::Int4(2), Value::Int4(3)],
                vec![
                    Value::Text(big_str.clone()),
                    Value::Null,
                    Value::Text(big_str.clone()),
                ],
            ],
        };
        let n1 = pool
            .copy_in_with_traces(&bin_spec, std::slice::from_ref(&trace))
            .await
            .unwrap();
        assert_eq!(n1, 3);
        let flushes = trace.snapshot();
        assert_eq!(flushes.len(), 1);
        assert_eq!(flushes[0].statements[0].rows_affected, 3);
        assert!(flushes[0].statements[0].sql.contains("FORMAT binary"));

        let text_spec = CopyInSpec {
            schema: None,
            table: "embeddings".into(),
            columns: vec!["id".into(), "vec".into()],
            column_types: vec![PgType::Int4, PgType::Custom("vector(3)".into())],
            column_arrays: vec![
                vec![Value::Int4(1), Value::Int4(2), Value::Int4(3)],
                vec![
                    Value::Text(big_str.clone()),
                    Value::Text(big_str),
                    Value::Null,
                ],
            ],
        };
        let n2 = pool.copy_in_with_traces(&text_spec, &[]).await.unwrap();
        assert_eq!(n2, 3);

        srv.await.unwrap();
    });
}

#[test]
fn copy_in_errors_copy_fail_recovery_tx_and_pooler_search_path() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let srv = tokio::spawn(async move {
            let mut s = accept_and_handshake(&listener).await;

            // Round 1: Server rejects COPY before CopyInResponse (42P01).
            let _ = read_pg_msg(&mut s).await.unwrap();
            let mut r1 = Vec::new();
            r1.extend_from_slice(&error_frame("42P01", "relation does not exist"));
            r1.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r1).await.unwrap();

            // Round 2: Server ends COPY with ReadyForQuery before CopyInResponse (protocol error).
            // The pool discards connections after Protocol errors, so the next round reconnects.
            let _ = read_pg_msg(&mut s).await.unwrap();
            s.write_all(&ready_frame(b'I')).await.unwrap();
            drop(s);

            // Round 3: Server rejects COPY after CopyDone (23505 unique violation) on fresh conn.
            let mut s = accept_and_handshake(&listener).await;
            let _ = read_pg_msg(&mut s).await.unwrap();
            s.write_all(&copy_in_response_frame(1, 1)).await.unwrap();
            let (_raw, fail) = read_copy_stream(&mut s).await;
            assert!(fail.is_none());
            let mut r3 = Vec::new();
            r3.extend_from_slice(&error_frame("23505", "duplicate key value"));
            r3.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r3).await.unwrap();

            // Round 4: Client codec error mid-stream triggers CopyFail ('f') -> connection recovers!
            let _ = read_pg_msg(&mut s).await.unwrap();
            s.write_all(&copy_in_response_frame(1, 1)).await.unwrap();
            let (_raw, fail) = read_copy_stream(&mut s).await;
            assert!(fail.as_deref().is_some_and(|m| m.contains("RECORD")));
            let mut r4 = Vec::new();
            r4.extend_from_slice(&error_frame("57014", "COPY from stdin failed"));
            r4.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&r4).await.unwrap();

            // Round 5: PgTx lazy BEGIN + COPY + COMMIT proves connection stayed synced!
            let begin_sqls = read_wave_sqls(&mut s).await;
            assert_eq!(begin_sqls, vec!["BEGIN"]);
            let mut rb = Vec::new();
            push_cmd_ok(&mut rb, "BEGIN");
            rb.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&rb).await.unwrap();

            let (tag5, _) = read_pg_msg(&mut s).await.unwrap();
            assert_eq!(tag5, b'Q');
            s.write_all(&copy_in_response_frame(1, 1)).await.unwrap();
            let (_raw5, fail5) = read_copy_stream(&mut s).await;
            assert!(fail5.is_none());
            let mut r5 = Vec::new();
            r5.extend_from_slice(&command_complete_frame("COPY 1"));
            r5.extend_from_slice(&ready_frame(b'T'));
            s.write_all(&r5).await.unwrap();

            let commit_sqls = read_wave_sqls(&mut s).await;
            assert_eq!(commit_sqls, vec!["COMMIT"]);
            let mut rc = Vec::new();
            push_cmd_ok(&mut rc, "COMMIT");
            rc.extend_from_slice(&ready_frame(b'I'));
            s.write_all(&rc).await.unwrap();

            // Round 6: PoolMode::Transaction + search_path wraps BEGIN + set_config + COPY + COMMIT,
            // and rolls back cleanly when COPY fails inside the wrapper transaction.
            let mut s2 = accept_and_handshake(&listener).await;
            let (ts, bs) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(ts, b'Q');
            let setup_sql = String::from_utf8_lossy(bs.split(|&b| b == 0).next().unwrap());
            assert!(
                setup_sql.contains("set_config('search_path'"),
                "{setup_sql}"
            );
            let mut rsetup = Vec::new();
            rsetup.extend_from_slice(&command_complete_frame("BEGIN"));
            rsetup.extend_from_slice(&command_complete_frame("SELECT 1"));
            rsetup.extend_from_slice(&ready_frame(b'T'));
            s2.write_all(&rsetup).await.unwrap();

            let (tc, _) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(tc, b'Q');
            s2.write_all(&copy_in_response_frame(1, 1)).await.unwrap();
            let _ = read_copy_stream(&mut s2).await;
            let mut rcp = Vec::new();
            rcp.extend_from_slice(&command_complete_frame("COPY 1"));
            rcp.extend_from_slice(&ready_frame(b'T'));
            s2.write_all(&rcp).await.unwrap();

            let (tcm, bcm) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(tcm, b'Q');
            assert_eq!(
                String::from_utf8_lossy(bcm.split(|&b| b == 0).next().unwrap()),
                "COMMIT"
            );
            let mut rcm = Vec::new();
            rcm.extend_from_slice(&command_complete_frame("COMMIT"));
            rcm.extend_from_slice(&ready_frame(b'I'));
            s2.write_all(&rcm).await.unwrap();

            // Round 7: PoolMode::Transaction COPY failure rolls back the wrapper tx cleanly.
            let _ = read_pg_msg(&mut s2).await.unwrap();
            s2.write_all(&rsetup).await.unwrap();
            let _ = read_pg_msg(&mut s2).await.unwrap();
            let mut rfail = Vec::new();
            rfail.extend_from_slice(&error_frame("42P01", "missing table"));
            rfail.extend_from_slice(&ready_frame(b'E'));
            s2.write_all(&rfail).await.unwrap();
            let (trb, brb) = read_pg_msg(&mut s2).await.unwrap();
            assert_eq!(trb, b'Q');
            assert_eq!(
                String::from_utf8_lossy(brb.split(|&b| b == 0).next().unwrap()),
                "ROLLBACK"
            );
            let mut rrb = Vec::new();
            rrb.extend_from_slice(&command_complete_frame("ROLLBACK"));
            rrb.extend_from_slice(&ready_frame(b'I'));
            s2.write_all(&rrb).await.unwrap();
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let pool = PgPool::connect(cfg, 1).await.unwrap();

        let one_row = CopyInSpec {
            schema: None,
            table: "items".into(),
            columns: vec!["id".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)]],
        };

        let e1 = pool.copy_in_with_traces(&one_row, &[]).await.err().unwrap();
        assert!(matches!(
            e1,
            WireError::Postgres(ref pg) if pg.sqlstate == "42P01" && pg.sql.as_deref().is_some_and(|s| s.starts_with("COPY "))
        ));

        let e_proto = pool.copy_in_with_traces(&one_row, &[]).await.err().unwrap();
        assert!(matches!(e_proto, WireError::Protocol(_)));

        let e2 = pool.copy_in_with_traces(&one_row, &[]).await.err().unwrap();
        assert!(matches!(
            e2,
            WireError::Postgres(ref pg) if pg.sqlstate == "23505" && pg.sql.as_deref().is_some_and(|s| s.starts_with("COPY "))
        ));

        let bad_val = CopyInSpec {
            schema: None,
            table: "items".into(),
            columns: vec!["id".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Record(vec![Value::Int4(1)])]],
        };
        let e3 = pool.copy_in_with_traces(&bad_val, &[]).await.err().unwrap();
        assert!(matches!(e3, WireError::Codec(_)));

        let empty = CopyInSpec {
            column_arrays: vec![vec![]],
            ..one_row.clone()
        };
        let mut tx = pool.begin(TxOptions::default()).await.unwrap();
        assert_eq!(tx.copy_in_with_traces(&empty, &[]).await.unwrap(), 0);
        assert_eq!(tx.copy_in_with_traces(&one_row, &[]).await.unwrap(), 1);
        tx.commit_with_traces(&[]).await.unwrap();

        let mut tx_pool_cfg = PgConfig::from_dsn(
            &format!("postgresql://u:p@127.0.0.1:{port}/db"),
            Some("tenant_a".into()),
        )
        .unwrap();
        tx_pool_cfg.pool_mode = PoolMode::Transaction;
        let tx_pool = PgPool::connect(tx_pool_cfg, 1).await.unwrap();
        assert_eq!(tx_pool.copy_in_with_traces(&one_row, &[]).await.unwrap(), 1);
        assert!(matches!(
            tx_pool.copy_in_with_traces(&one_row, &[]).await,
            Err(WireError::Postgres(ref pg)) if pg.sqlstate == "42P01"
        ));

        srv.await.unwrap();
    });
}
