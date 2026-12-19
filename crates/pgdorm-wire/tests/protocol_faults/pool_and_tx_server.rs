//! Shared loopback fault-injector server for pool execution mode and tx timeout tests.

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

use crate::harness::*;

pub(super) async fn spawn_pool_exec_fault_server() -> (u16, tokio::task::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let srv = tokio::spawn(async move {
        while let Ok((mut s, _)) = listener.accept().await {
            tokio::spawn(async move {
                let _ = read_startup(&mut s).await;
                write_handshake(&mut s, "19.0").await;
                let mut in_tx = false;
                let mut stale_once = false;

                loop {
                    let mut hdr = [0u8; 5];
                    if s.read_exact(&mut hdr).await.is_err() {
                        break;
                    }
                    let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                    let mut body = vec![0u8; len - 4];
                    if s.read_exact(&mut body).await.is_err() {
                        break;
                    }
                    // Collect every frontend message up to Sync ('S') or Flush ('H')
                    let mut msgs: Vec<(u8, Vec<u8>)> = vec![(hdr[0], body)];
                    if hdr[0] != b'Q' && hdr[0] != b'S' && hdr[0] != b'H' {
                        loop {
                            let mut h2 = [0u8; 5];
                            if s.read_exact(&mut h2).await.is_err() {
                                return;
                            }
                            let l2 = i32::from_be_bytes([h2[1], h2[2], h2[3], h2[4]]) as usize;
                            let mut b2 = vec![0u8; l2 - 4];
                            if s.read_exact(&mut b2).await.is_err() {
                                return;
                            }
                            let tag = h2[0];
                            msgs.push((tag, b2));
                            if tag == b'S' || tag == b'H' {
                                break;
                            }
                        }
                    }
                    let mut resp = Vec::new();
                    let mut failed = false;
                    let mut cur_sql = String::new();
                    let mut last_tag = 0u8;
                    for (tag, payload) in &msgs {
                        last_tag = *tag;
                        match *tag {
                            b'Q' => {
                                let q_str = String::from_utf8_lossy(payload);
                                if q_str.contains("FAIL_SET_SP") {
                                    resp.extend_from_slice(&error_frame("42000", "set sp err"));
                                    resp.extend_from_slice(&ready_frame(if in_tx {
                                        b'E'
                                    } else {
                                        b'I'
                                    }));
                                    continue;
                                }
                                if q_str.starts_with("BEGIN") {
                                    in_tx = true;
                                } else if q_str.starts_with("COMMIT")
                                    || (q_str.starts_with("ROLLBACK")
                                        && !q_str.starts_with("ROLLBACK TO SAVEPOINT"))
                                {
                                    in_tx = false;
                                }
                                if q_str.contains("COPY") && q_str.contains("TO STDOUT") {
                                    if q_str.contains("FAIL_COPY") {
                                        resp.extend_from_slice(&error_frame(
                                            "42000",
                                            "copy out err",
                                        ));
                                        resp.extend_from_slice(&ready_frame(if in_tx {
                                            b'E'
                                        } else {
                                            b'I'
                                        }));
                                    } else {
                                        put_msg(&mut resp, b'H', &[1, 0, 1, 0, 1]);
                                        let mut body = Vec::new();
                                        body.extend_from_slice(b"PGCOPY\n\xff\r\n\0");
                                        body.extend_from_slice(&0i32.to_be_bytes());
                                        body.extend_from_slice(&0i32.to_be_bytes());
                                        body.extend_from_slice(&1i16.to_be_bytes());
                                        body.extend_from_slice(&4i32.to_be_bytes());
                                        body.extend_from_slice(&42i32.to_be_bytes());
                                        body.extend_from_slice(&(-1i16).to_be_bytes());
                                        put_msg(&mut resp, b'd', &body);
                                        put_msg(&mut resp, b'c', &[]);
                                        resp.extend_from_slice(&command_complete_frame("COPY 1"));
                                        resp.extend_from_slice(&ready_frame(if in_tx {
                                            b'T'
                                        } else {
                                            b'I'
                                        }));
                                    }
                                    continue;
                                }
                                if q_str.contains("COPY") && q_str.contains("FROM STDIN") {
                                    if q_str.contains("FAIL_COPY") {
                                        resp.extend_from_slice(&error_frame(
                                            "42000",
                                            "copy in err",
                                        ));
                                        resp.extend_from_slice(&ready_frame(if in_tx {
                                            b'E'
                                        } else {
                                            b'I'
                                        }));
                                        continue;
                                    }
                                    let mut cin = Vec::new();
                                    put_msg(&mut cin, b'G', &[1, 0, 1, 0, 1]);
                                    if s.write_all(&cin).await.is_err() {
                                        return;
                                    }
                                    loop {
                                        let mut h3 = [0u8; 5];
                                        if s.read_exact(&mut h3).await.is_err() {
                                            return;
                                        }
                                        let l3 = u32::from_be_bytes([h3[1], h3[2], h3[3], h3[4]])
                                            as usize;
                                        let mut b3 = vec![0u8; l3.saturating_sub(4)];
                                        if !b3.is_empty() && s.read_exact(&mut b3).await.is_err() {
                                            return;
                                        }
                                        if h3[0] == b'c' || h3[0] == b'f' {
                                            break;
                                        }
                                    }
                                    resp.extend_from_slice(&command_complete_frame("COPY 1"));
                                    resp.extend_from_slice(&ready_frame(if in_tx {
                                        b'T'
                                    } else {
                                        b'I'
                                    }));
                                    continue;
                                }
                                if q_str.contains("FAIL_EXPLAIN") {
                                    resp.extend_from_slice(&error_frame("42601", "bad explain"));
                                    resp.extend_from_slice(&ready_frame(b'E'));
                                    continue;
                                }
                                if q_str.contains("EXPLAIN") {
                                    resp.extend_from_slice(&data_row_single_text("Seq Scan"));
                                }
                                for _ in 0..q_str.matches(';').count().max(1) {
                                    resp.extend_from_slice(&command_complete_frame("OK"));
                                }
                                resp.extend_from_slice(&ready_frame(if in_tx {
                                    b'T'
                                } else {
                                    b'I'
                                }));
                            }
                            b'P' => {
                                cur_sql = String::from_utf8_lossy(payload).into_owned();
                                if !failed {
                                    if cur_sql.contains("FAIL_START_STREAM") {
                                        resp.extend_from_slice(&error_frame("42601", "parse err"));
                                        failed = true;
                                    } else {
                                        put_msg(&mut resp, b'1', &[]);
                                    }
                                }
                            }
                            b'D' => {
                                if !failed {
                                    put_msg(&mut resp, b't', &0i16.to_be_bytes());
                                    if cur_sql.contains("UNK_OID") {
                                        resp.extend_from_slice(&row_desc_single("col", 99_999, 1));
                                    } else {
                                        resp.extend_from_slice(&row_desc_single("col", 25, 0));
                                    }
                                }
                            }
                            b'B' => {
                                if !failed {
                                    if payload.windows(11).any(|w| w == b"FAIL_SET_SP") {
                                        resp.extend_from_slice(&error_frame(
                                            "42000",
                                            "bad sp param",
                                        ));
                                        failed = true;
                                    } else {
                                        put_msg(&mut resp, b'2', &[]);
                                    }
                                }
                            }
                            b'E' => {
                                if !failed {
                                    if cur_sql.contains("STALE_0A000") && !stale_once {
                                        stale_once = true;
                                        resp.extend_from_slice(&error_frame_with_routine(
                                            "0A000",
                                            "cached plan must not change result type",
                                            "RevalidateCachedQuery",
                                        ));
                                        failed = true;
                                    } else if cur_sql.contains("FAIL_TX") {
                                        resp.extend_from_slice(&error_frame("42000", "boom"));
                                        failed = true;
                                    } else if cur_sql.contains("SUSPEND_STREAM") {
                                        resp.extend_from_slice(&data_row_single_text("row1"));
                                        put_msg(&mut resp, b's', &[]);
                                    } else {
                                        if cur_sql.contains("BEGIN") {
                                            in_tx = true;
                                        } else if cur_sql.contains("COMMIT")
                                            || (cur_sql.contains("ROLLBACK")
                                                && !cur_sql.contains("SAVEPOINT"))
                                        {
                                            in_tx = false;
                                        }
                                        if cur_sql.contains("EXPLAIN") {
                                            resp.extend_from_slice(&data_row_single_text(
                                                "Seq Scan",
                                            ));
                                        } else if cur_sql.contains("ONE_ROW_STREAM") {
                                            resp.extend_from_slice(&data_row_single_text("done"));
                                        }
                                        resp.extend_from_slice(&command_complete_frame("SELECT 1"));
                                    }
                                }
                            }
                            b'C' => {
                                if !failed {
                                    put_msg(&mut resp, b'3', &[]);
                                }
                            }
                            b'S' => {
                                resp.extend_from_slice(&ready_frame(if failed {
                                    b'E'
                                } else if in_tx {
                                    b'T'
                                } else {
                                    b'I'
                                }));
                            }
                            _ => {}
                        }
                    }
                    let _ = last_tag;
                    if s.write_all(&resp).await.is_err() {
                        break;
                    }
                }
            });
        }
    });
    (port, srv)
}
