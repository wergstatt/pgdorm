//! Deterministic loopback TCP tests for `WireCoverageProxy` (0 Docker).
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::too_many_lines,
    clippy::cognitive_complexity
)]

use std::future::Future;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use bytes::{BufMut, BytesMut};
use pgdorm_compiler::{ProbeTiming, SchemaNullability};
use pgdorm_ir::types::oid;
use pgdorm_wirecov::{ProxyConfig, WireCoverageProxy};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

fn block_on<F: Future>(f: F) -> F::Output {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap()
        .block_on(f)
}

fn put_msg(buf: &mut Vec<u8>, tag: u8, payload: &[u8]) {
    buf.push(tag);
    buf.extend_from_slice(&((payload.len() + 4) as i32).to_be_bytes());
    buf.extend_from_slice(payload);
}

fn cstr_bytes(s: &str) -> Vec<u8> {
    let mut v = s.as_bytes().to_vec();
    v.push(0);
    v
}

fn auth_ok_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &0i32.to_be_bytes());
    out
}

fn auth_cleartext_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &3i32.to_be_bytes());
    out
}

fn param_status_frame(k: &str, v: &str) -> Vec<u8> {
    let mut p = cstr_bytes(k);
    p.extend_from_slice(&cstr_bytes(v));
    let mut out = Vec::new();
    put_msg(&mut out, b'S', &p);
    out
}

fn backend_key_frame(pid: i32, key: i32) -> Vec<u8> {
    let mut p = Vec::with_capacity(8);
    p.extend_from_slice(&pid.to_be_bytes());
    p.extend_from_slice(&key.to_be_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'K', &p);
    out
}

fn ready_frame(status: u8) -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'Z', &[status]);
    out
}

fn error_frame(sqlstate: &str, message: &str) -> Vec<u8> {
    let mut p = Vec::new();
    p.push(b'S');
    p.extend_from_slice(b"ERROR\0");
    p.push(b'C');
    p.extend_from_slice(sqlstate.as_bytes());
    p.push(0);
    p.push(b'M');
    p.extend_from_slice(message.as_bytes());
    p.push(0);
    p.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'E', &p);
    out
}

fn command_complete_frame(tag: &str) -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'C', &cstr_bytes(tag));
    out
}

fn parse_complete_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'1', &[]);
    out
}

fn bind_complete_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'2', &[]);
    out
}

fn close_complete_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'3', &[]);
    out
}

fn no_data_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'n', &[]);
    out
}

fn portal_suspended_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b's', &[]);
    out
}

fn param_desc_frame(oids: &[u32]) -> Vec<u8> {
    let mut p = Vec::new();
    p.extend_from_slice(&(oids.len() as i16).to_be_bytes());
    for &o in oids {
        p.extend_from_slice(&(o as i32).to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b't', &p);
    out
}

fn row_desc_frame(cols: &[(&str, u32, i16)]) -> Vec<u8> {
    let mut p = Vec::new();
    p.extend_from_slice(&(cols.len() as i16).to_be_bytes());
    for &(name, pg_oid, fmt) in cols {
        p.extend_from_slice(&cstr_bytes(name));
        p.extend_from_slice(&0i32.to_be_bytes());
        p.extend_from_slice(&0i16.to_be_bytes());
        p.extend_from_slice(&(pg_oid as i32).to_be_bytes());
        p.extend_from_slice(&(-1i16).to_be_bytes());
        p.extend_from_slice(&(-1i32).to_be_bytes());
        p.extend_from_slice(&fmt.to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &p);
    out
}

fn data_row_frame(cells: &[Option<&[u8]>]) -> Vec<u8> {
    let mut p = Vec::new();
    p.extend_from_slice(&(cells.len() as i16).to_be_bytes());
    for cell in cells {
        match cell {
            None => p.extend_from_slice(&(-1i32).to_be_bytes()),
            Some(b) => {
                p.extend_from_slice(&(b.len() as i32).to_be_bytes());
                p.extend_from_slice(b);
            }
        }
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &p);
    out
}

fn encode_bool_array_binary(vals: &[bool]) -> Vec<u8> {
    let mut buf = BytesMut::new();
    buf.put_i32(1); // ndim
    buf.put_i32(0); // has_null
    buf.put_i32(oid::BOOL as i32);
    buf.put_i32(vals.len() as i32);
    buf.put_i32(1); // lower bound
    for &v in vals {
        buf.put_i32(1);
        buf.put_u8(u8::from(v));
    }
    buf.to_vec()
}

fn startup_v3_packet_with_options(user: &str, db: &str, options: Option<&str>) -> Vec<u8> {
    let mut body = Vec::new();
    body.extend_from_slice(&196_608i32.to_be_bytes());
    body.extend_from_slice(b"user\0");
    body.extend_from_slice(user.as_bytes());
    body.push(0);
    body.extend_from_slice(b"database\0");
    body.extend_from_slice(db.as_bytes());
    body.push(0);
    if let Some(opt) = options {
        body.extend_from_slice(b"options\0");
        body.extend_from_slice(opt.as_bytes());
        body.push(0);
    }
    body.push(0);
    let mut out = Vec::with_capacity(4 + body.len());
    out.extend_from_slice(&((body.len() + 4) as i32).to_be_bytes());
    out.extend_from_slice(&body);
    out
}

fn startup_v3_packet(user: &str, db: &str) -> Vec<u8> {
    startup_v3_packet_with_options(user, db, None)
}

fn query_frame(sql: &str) -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'Q', &cstr_bytes(sql));
    out
}

fn parse_frame(stmt: &str, sql: &str, oids: &[u32]) -> Vec<u8> {
    let mut p = cstr_bytes(stmt);
    p.extend_from_slice(&cstr_bytes(sql));
    p.extend_from_slice(&(oids.len() as i16).to_be_bytes());
    for &o in oids {
        p.extend_from_slice(&(o as i32).to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'P', &p);
    out
}

fn bind_frame(portal: &str, stmt: &str, formats: &[i16], vals: &[Option<&[u8]>]) -> Vec<u8> {
    let mut p = cstr_bytes(portal);
    p.extend_from_slice(&cstr_bytes(stmt));
    p.extend_from_slice(&(formats.len() as i16).to_be_bytes());
    for &f in formats {
        p.extend_from_slice(&f.to_be_bytes());
    }
    p.extend_from_slice(&(vals.len() as i16).to_be_bytes());
    for v in vals {
        match v {
            None => p.extend_from_slice(&(-1i32).to_be_bytes()),
            Some(b) => {
                p.extend_from_slice(&(b.len() as i32).to_be_bytes());
                p.extend_from_slice(b);
            }
        }
    }
    p.extend_from_slice(&0i16.to_be_bytes()); // text result format
    let mut out = Vec::new();
    put_msg(&mut out, b'B', &p);
    out
}

fn describe_frame(kind: u8, name: &str) -> Vec<u8> {
    let mut p = vec![kind];
    p.extend_from_slice(&cstr_bytes(name));
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &p);
    out
}

fn execute_frame(portal: &str, max_rows: i32) -> Vec<u8> {
    let mut p = cstr_bytes(portal);
    p.extend_from_slice(&max_rows.to_be_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'E', &p);
    out
}

fn close_frame(kind: u8, name: &str) -> Vec<u8> {
    let mut p = vec![kind];
    p.extend_from_slice(&cstr_bytes(name));
    let mut out = Vec::new();
    put_msg(&mut out, b'C', &p);
    out
}

fn sync_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'S', &[]);
    out
}

fn flush_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'H', &[]);
    out
}

fn terminate_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'X', &[]);
    out
}

async fn read_one_frame(stream: &mut TcpStream) -> Option<(u8, Vec<u8>)> {
    let mut hdr = [0u8; 5];
    if stream.read_exact(&mut hdr).await.is_err() {
        return None;
    }
    let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
    let mut payload = vec![0u8; len - 4];
    if !payload.is_empty() {
        stream.read_exact(&mut payload).await.ok()?;
    }
    Some((hdr[0], payload))
}

async fn read_until_ready(stream: &mut TcpStream) -> Vec<(u8, Vec<u8>)> {
    let mut frames = Vec::new();
    while let Some((tag, payload)) = read_one_frame(stream).await {
        frames.push((tag, payload));
        if tag == b'Z' {
            break;
        }
    }
    frames
}

#[derive(Default)]
struct FakeServerState {
    require_cleartext_auth: AtomicBool,
    fail_next_probe: AtomicBool,
    suspend_first_portal_exec: AtomicBool,
    cancel_count: AtomicUsize,
    probe_count: AtomicUsize,
    unnamed_stmt_clobbered: AtomicBool,
}

async fn spawn_fake_pg(state: Arc<FakeServerState>) -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        while let Ok((mut sock, _)) = listener.accept().await {
            let st = Arc::clone(&state);
            tokio::spawn(async move {
                serve_fake_conn(&mut sock, &st).await;
            });
        }
    });
    addr
}

async fn serve_fake_conn(sock: &mut TcpStream, state: &FakeServerState) {
    // Handle optional SSLRequest / CancelRequest / StartupV3
    loop {
        let mut hdr = [0u8; 8];
        if sock.read_exact(&mut hdr).await.is_err() {
            return;
        }
        let len = i32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]) as usize;
        let code = i32::from_be_bytes([hdr[4], hdr[5], hdr[6], hdr[7]]);
        if code == 80_877_103 {
            let _ = sock.write_all(b"N").await;
            continue;
        }
        if code == 80_877_102 {
            let mut key = [0u8; 8];
            let _ = sock.read_exact(&mut key).await;
            state.cancel_count.fetch_add(1, Ordering::SeqCst);
            return;
        }
        let mut rest = vec![0u8; len.saturating_sub(8)];
        if !rest.is_empty() && sock.read_exact(&mut rest).await.is_err() {
            return;
        }
        break;
    }

    if state.require_cleartext_auth.load(Ordering::SeqCst) {
        let _ = sock.write_all(&auth_cleartext_frame()).await;
        let Some((b'p', _)) = read_one_frame(sock).await else {
            return;
        };
    }

    let mut greeting = Vec::new();
    greeting.extend_from_slice(&auth_ok_frame());
    greeting.extend_from_slice(&param_status_frame("server_version", "19.0"));
    greeting.extend_from_slice(&backend_key_frame(4242, 9999));
    greeting.extend_from_slice(&ready_frame(b'I'));
    if sock.write_all(&greeting).await.is_err() {
        return;
    }

    let mut tx_status: u8 = b'I';
    let mut parsed_sqls: std::collections::HashMap<String, String> =
        std::collections::HashMap::new();
    let mut portal_to_stmt: std::collections::HashMap<String, String> =
        std::collections::HashMap::new();
    let mut suspended_once = false;
    let mut sync_error = false;

    while let Some((tag, payload)) = read_one_frame(sock).await {
        match tag {
            b'X' => break,
            b'Q' => {
                let sql = String::from_utf8_lossy(
                    &payload[..payload
                        .iter()
                        .position(|&b| b == 0)
                        .unwrap_or(payload.len())],
                )
                .into_owned();
                let upper = sql.trim().to_ascii_uppercase();
                let mut reply = Vec::new();
                if tx_status == b'E' && !upper.starts_with("ROLLBACK") {
                    reply
                        .extend_from_slice(&error_frame("25P02", "current transaction is aborted"));
                } else if upper.starts_with("BEGIN") {
                    tx_status = b'T';
                    reply.extend_from_slice(&command_complete_frame("BEGIN"));
                } else if upper.starts_with("COMMIT") {
                    tx_status = b'I';
                    reply.extend_from_slice(&command_complete_frame("COMMIT"));
                } else if upper.starts_with("ROLLBACK TO SAVEPOINT") {
                    tx_status = b'T';
                    reply.extend_from_slice(&command_complete_frame("ROLLBACK"));
                } else if upper.starts_with("ROLLBACK") {
                    tx_status = b'I';
                    reply.extend_from_slice(&command_complete_frame("ROLLBACK"));
                } else if upper.starts_with("SAVEPOINT") {
                    reply.extend_from_slice(&command_complete_frame("SAVEPOINT"));
                } else if upper.contains("SYNTAX_ERR")
                    || upper.contains("SELECT BAD")
                    || upper.contains("TRIGGER_ERR")
                {
                    if tx_status == b'T' {
                        tx_status = b'E';
                    }
                    reply.extend_from_slice(&error_frame("42601", "syntax error"));
                } else if upper.starts_with("COPY (") && upper.contains("TO STDOUT") {
                    let mut copy_hdr = vec![0u8, 0, 1, 0, 0];
                    put_msg(&mut reply, b'H', &copy_hdr);
                    copy_hdr.clear();
                    put_msg(&mut reply, b'd', b"1\n");
                    put_msg(&mut reply, b'c', &[]);
                    reply.extend_from_slice(&command_complete_frame("COPY 1"));
                } else if upper.starts_with("COPY ") && upper.contains("FROM STDIN") {
                    let copy_hdr = vec![0u8, 0, 1, 0, 0];
                    let mut resp = Vec::new();
                    put_msg(&mut resp, b'G', &copy_hdr);
                    let _ = sock.write_all(&resp).await;
                    while let Some((ctag, _)) = read_one_frame(sock).await {
                        if matches!(ctag, b'c' | b'f') {
                            break;
                        }
                    }
                    reply.extend_from_slice(&command_complete_frame("COPY 2"));
                } else if upper.starts_with("UPDATE ") {
                    reply.extend_from_slice(&command_complete_frame("UPDATE 2"));
                } else if upper.starts_with("CREATE ")
                    || upper.starts_with("SET ")
                    || upper.starts_with("RESET ")
                    || upper.starts_with("DISCARD ")
                    || upper.starts_with("DEALLOCATE ")
                {
                    reply.extend_from_slice(&command_complete_frame("OK"));
                } else if upper.starts_with("INSERT ") {
                    reply.extend_from_slice(&command_complete_frame("INSERT 0 1"));
                } else {
                    reply.extend_from_slice(&row_desc_frame(&[("a", oid::INT4, 0)]));
                    reply.extend_from_slice(&data_row_frame(&[Some(b"1")]));
                    reply.extend_from_slice(&command_complete_frame("SELECT 1"));
                }
                reply.extend_from_slice(&ready_frame(tx_status));
                let _ = sock.write_all(&reply).await;
            }
            b'P' => {
                if sync_error {
                    continue;
                }
                let nul1 = payload.iter().position(|&b| b == 0).unwrap();
                let name = String::from_utf8_lossy(&payload[..nul1]).into_owned();
                let rest = &payload[nul1 + 1..];
                let nul2 = rest.iter().position(|&b| b == 0).unwrap();
                let sql = String::from_utf8_lossy(&rest[..nul2]).into_owned();
                let upper = sql.trim().to_ascii_uppercase();
                if name.is_empty() && sql.contains("ARRAY[") {
                    state.unnamed_stmt_clobbered.store(true, Ordering::SeqCst);
                }
                if upper.starts_with("PARSE_ERR") {
                    sync_error = true;
                    if tx_status == b'T' {
                        tx_status = b'E';
                    }
                    let _ = sock.write_all(&error_frame("42601", "syntax error")).await;
                    continue;
                }
                parsed_sqls.insert(name, sql);
                let _ = sock.write_all(&parse_complete_frame()).await;
            }
            b'B' => {
                if sync_error {
                    continue;
                }
                let nul1 = payload.iter().position(|&b| b == 0).unwrap();
                let portal = String::from_utf8_lossy(&payload[..nul1]).into_owned();
                let rest = &payload[nul1 + 1..];
                let nul2 = rest.iter().position(|&b| b == 0).unwrap();
                let stmt = String::from_utf8_lossy(&rest[..nul2]).into_owned();
                portal_to_stmt.insert(portal, stmt);
                let _ = sock.write_all(&bind_complete_frame()).await;
            }
            b'D' => {
                if sync_error {
                    continue;
                }
                let kind = payload[0];
                let name = String::from_utf8_lossy(
                    &payload[1..payload
                        .iter()
                        .skip(1)
                        .position(|&b| b == 0)
                        .map_or(payload.len(), |p| p + 1)],
                )
                .into_owned();
                let sql = if kind == b'S' {
                    parsed_sqls.get(&name).cloned().unwrap_or_default()
                } else {
                    portal_to_stmt
                        .get(&name)
                        .and_then(|s| parsed_sqls.get(s))
                        .cloned()
                        .unwrap_or_default()
                };
                let mut reply = Vec::new();
                if kind == b'S' {
                    let oids = if sql.contains("$2") {
                        vec![oid::INT4, oid::INT8]
                    } else if sql.contains("$1") {
                        vec![oid::INT4]
                    } else {
                        vec![]
                    };
                    reply.extend_from_slice(&param_desc_frame(&oids));
                }
                if sql.contains("pg_catalog.pg_class") {
                    reply.extend_from_slice(&row_desc_frame(&[
                        ("nspname", oid::TEXT, 1),
                        ("relname", oid::TEXT, 1),
                        ("vis", oid::BOOL, 1),
                        ("attname", oid::TEXT, 1),
                        ("attnotnull", oid::BOOL, 1),
                        ("is_pk", oid::BOOL, 1),
                        ("is_range", oid::BOOL, 1),
                    ]));
                } else if sql.contains("pg_catalog.pg_proc") {
                    reply.extend_from_slice(&row_desc_frame(&[
                        ("nspname", oid::TEXT, 1),
                        ("proname", oid::TEXT, 1),
                        ("vis", oid::BOOL, 1),
                        ("proisstrict", oid::BOOL, 1),
                    ]));
                } else if sql.contains("ARRAY[") {
                    reply.extend_from_slice(&row_desc_frame(&[("hits", oid::BOOL_ARRAY, 1)]));
                } else if sql.trim_start().to_ascii_uppercase().starts_with("SELECT") {
                    reply.extend_from_slice(&row_desc_frame(&[("a", oid::INT4, 0)]));
                } else {
                    reply.extend_from_slice(&no_data_frame());
                }
                let _ = sock.write_all(&reply).await;
            }
            b'E' => {
                if sync_error {
                    continue;
                }
                let nul1 = payload.iter().position(|&b| b == 0).unwrap();
                let portal = String::from_utf8_lossy(&payload[..nul1]).into_owned();
                let max_rows = i32::from_be_bytes([
                    payload[nul1 + 1],
                    payload[nul1 + 2],
                    payload[nul1 + 3],
                    payload[nul1 + 4],
                ]);
                let stmt_name = portal_to_stmt.get(&portal).cloned().unwrap_or_default();
                let sql = parsed_sqls.get(&stmt_name).cloned().unwrap_or_default();
                let upper = sql.trim().to_ascii_uppercase();
                let mut reply = Vec::new();
                if upper.contains("pg_catalog.pg_class".to_ascii_uppercase().as_str()) {
                    reply.extend_from_slice(&data_row_frame(&[
                        Some(b"public"),
                        Some(b"t"),
                        Some(&[1u8]),
                        Some(b"a"),
                        Some(&[1u8]),
                        Some(&[1u8]),
                        Some(&[0u8]),
                    ]));
                    reply.extend_from_slice(&command_complete_frame("SELECT 1"));
                } else if upper.contains("pg_catalog.pg_proc".to_ascii_uppercase().as_str()) {
                    reply.extend_from_slice(&data_row_frame(&[
                        Some(b"public"),
                        Some(b"my_safe_fn"),
                        Some(&[1u8]),
                        Some(&[1u8]),
                    ]));
                    reply.extend_from_slice(&command_complete_frame("SELECT 1"));
                } else if upper.starts_with("BEGIN") {
                    tx_status = b'T';
                    reply.extend_from_slice(&command_complete_frame("BEGIN"));
                } else if upper.starts_with("COMMIT") {
                    tx_status = b'I';
                    reply.extend_from_slice(&command_complete_frame("COMMIT"));
                } else if upper.starts_with("ROLLBACK TO SAVEPOINT") {
                    tx_status = b'T';
                    reply.extend_from_slice(&command_complete_frame("ROLLBACK"));
                } else if upper.starts_with("ROLLBACK") {
                    tx_status = b'I';
                    reply.extend_from_slice(&command_complete_frame("ROLLBACK"));
                } else if upper.starts_with("SAVEPOINT") {
                    reply.extend_from_slice(&command_complete_frame("SAVEPOINT"));
                } else if upper.starts_with("RELEASE SAVEPOINT") {
                    reply.extend_from_slice(&command_complete_frame("RELEASE"));
                } else if sql.contains("ARRAY[") {
                    state.probe_count.fetch_add(1, Ordering::SeqCst);
                    if state.fail_next_probe.swap(false, Ordering::SeqCst) {
                        tx_status = b'E';
                        sync_error = true;
                        reply.extend_from_slice(&error_frame("55P03", "lock timeout"));
                    } else {
                        let n_branches = sql.matches("bool_or(").count().max(1);
                        let mut bits = vec![false; n_branches];
                        bits[0] = true;
                        let arr = encode_bool_array_binary(&bits);
                        reply.extend_from_slice(&data_row_frame(&[Some(&arr)]));
                        reply.extend_from_slice(&command_complete_frame("SELECT 1"));
                    }
                } else if max_rows > 0
                    && state.suspend_first_portal_exec.load(Ordering::SeqCst)
                    && !suspended_once
                {
                    suspended_once = true;
                    reply.extend_from_slice(&data_row_frame(&[Some(b"1")]));
                    reply.extend_from_slice(&portal_suspended_frame());
                } else if upper.is_empty() {
                    put_msg(&mut reply, b'I', &[]);
                } else if upper.contains("TRIGGER_ERR") {
                    sync_error = true;
                    if tx_status == b'T' {
                        tx_status = b'E';
                    }
                    reply.extend_from_slice(&error_frame("22012", "division by zero"));
                } else if upper.starts_with("COPY ") && upper.contains("FROM STDIN") {
                    let copy_hdr = vec![0u8, 0, 1, 0, 0];
                    let mut resp = Vec::new();
                    put_msg(&mut resp, b'G', &copy_hdr);
                    let _ = sock.write_all(&resp).await;
                    while let Some((ctag, _)) = read_one_frame(sock).await {
                        if matches!(ctag, b'c' | b'f') {
                            break;
                        }
                    }
                    reply.extend_from_slice(&command_complete_frame("COPY 1"));
                } else if upper.starts_with("UPDATE ") {
                    reply.extend_from_slice(&command_complete_frame("UPDATE 1"));
                } else {
                    reply.extend_from_slice(&data_row_frame(&[Some(b"1")]));
                    reply.extend_from_slice(&command_complete_frame("SELECT 1"));
                }
                let _ = sock.write_all(&reply).await;
            }
            b'C' => {
                if !sync_error {
                    let _ = sock.write_all(&close_complete_frame()).await;
                }
            }
            b'H' => {
                let _ = sock.flush().await;
            }
            b'S' => {
                sync_error = false;
                let _ = sock.write_all(&ready_frame(tx_status)).await;
            }
            _ => {}
        }
    }
}

async fn connect_client(
    addr: SocketAddr,
    with_ssl_and_gss: bool,
    send_password: bool,
) -> TcpStream {
    let mut sock = TcpStream::connect(addr).await.unwrap();
    if with_ssl_and_gss {
        let mut ssl = Vec::new();
        ssl.extend_from_slice(&8i32.to_be_bytes());
        ssl.extend_from_slice(&80_877_103i32.to_be_bytes());
        sock.write_all(&ssl).await.unwrap();
        let mut b = [0u8; 1];
        sock.read_exact(&mut b).await.unwrap();
        assert_eq!(b[0], b'N');

        let mut gss = Vec::new();
        gss.extend_from_slice(&8i32.to_be_bytes());
        gss.extend_from_slice(&80_877_104i32.to_be_bytes());
        sock.write_all(&gss).await.unwrap();
        sock.read_exact(&mut b).await.unwrap();
        assert_eq!(b[0], b'N');
    }
    sock.write_all(&startup_v3_packet("postgres", "db"))
        .await
        .unwrap();
    if send_password {
        let (tag, payload) = read_one_frame(&mut sock).await.unwrap();
        assert_eq!(tag, b'R');
        assert_eq!(i32::from_be_bytes(payload[..4].try_into().unwrap()), 3);
        let mut pw = Vec::new();
        put_msg(&mut pw, b'p', &cstr_bytes("secret"));
        sock.write_all(&pw).await.unwrap();
    }
    let frames = read_until_ready(&mut sock).await;
    assert_eq!(frames.last().unwrap().0, b'Z');
    sock
}

#[test]
fn proxy_simple_queries_copy_multi_stmt_ddl_and_aborted_tx() {
    block_on(async {
        let state = Arc::new(FakeServerState::default());
        state.require_cleartext_auth.store(true, Ordering::SeqCst);
        let upstream_addr = spawn_fake_pg(Arc::clone(&state)).await;
        let dsn = format!(
            "postgresql://postgres:secret@{upstream_addr}/db?sslmode=disable&application_name=app"
        );
        let mut cfg = ProxyConfig::from_dsn(&dsn).unwrap();
        cfg.capture_probe_sql = true;
        cfg.schema_override = Some(SchemaNullability::from_pairs(
            [("override_tbl".to_owned(), vec!["id".to_owned()])],
            ["extra_fn".to_owned()],
        ));
        let proxy = WireCoverageProxy::start(cfg).await.unwrap();
        assert!(proxy.proxy_dsn().contains("sslmode=disable"));
        assert!(proxy.proxy_dsn().contains("application_name=app"));

        // CancelRequest forwarding
        let mut cancel_sock = TcpStream::connect(proxy.listen_addr()).await.unwrap();
        let mut cancel = Vec::new();
        cancel.extend_from_slice(&16i32.to_be_bytes());
        cancel.extend_from_slice(&80_877_102i32.to_be_bytes());
        cancel.extend_from_slice(&4242i32.to_be_bytes());
        cancel.extend_from_slice(&9999i32.to_be_bytes());
        cancel_sock.write_all(&cancel).await.unwrap();
        drop(cancel_sock);
        tokio::time::sleep(Duration::from_millis(40)).await;
        assert_eq!(state.cancel_count.load(Ordering::SeqCst), 1);

        let mut client = connect_client(proxy.listen_addr(), true, true).await;

        // 1. Standalone ReadOnly SELECT
        client
            .write_all(&query_frame("SELECT a FROM t WHERE a > 5"))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().1, vec![b'I']);

        // 2. Standalone BeforeMain UPDATE
        client
            .write_all(&query_frame("UPDATE t SET a = 2 WHERE a > 1"))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().1, vec![b'I']);

        // 3. COPY (<SELECT>) TO STDOUT unwrapping
        client
            .write_all(&query_frame(
                r#"COPY (SELECT a FROM t WHERE a > 10) TO STDOUT (FORMAT "binary")"#,
            ))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert!(r.iter().any(|(t, _)| *t == b'H'));
        assert!(r.iter().any(|(t, _)| *t == b'd'));

        // 4. COPY FROM STDIN passthrough
        client
            .write_all(&query_frame("COPY t FROM STDIN"))
            .await
            .unwrap();
        let (g_tag, _) = read_one_frame(&mut client).await.unwrap();
        assert_eq!(g_tag, b'G');
        let mut copy_in = Vec::new();
        put_msg(&mut copy_in, b'd', b"1\n");
        put_msg(&mut copy_in, b'c', &[]);
        client.write_all(&copy_in).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().0, b'Z');

        // 5. pg_catalog excluded by default + volatile unprobeable
        client
            .write_all(&query_frame(
                "SELECT relname FROM pg_catalog.pg_class WHERE relkind = 'r'",
            ))
            .await
            .unwrap();
        let _ = read_until_ready(&mut client).await;
        client
            .write_all(&query_frame("SELECT clock_timestamp()"))
            .await
            .unwrap();
        let _ = read_until_ready(&mut client).await;

        // 6. Multi-statement batch with mid-batch DDL + error abort
        client
            .write_all(&query_frame(
                "SELECT a FROM t WHERE a > 2; CREATE TABLE t2 (id int NOT NULL); INSERT INTO t2 (id) VALUES (1)",
            ))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.iter().filter(|(t, _)| *t == b'Z').count(), 1);
        assert_eq!(r.last().unwrap().1, vec![b'I']);

        client
            .write_all(&query_frame(
                "SELECT a FROM t WHERE a > 3; SELECT bad; SELECT a FROM t WHERE a > 4",
            ))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert!(r.iter().any(|(t, _)| *t == b'E'));
        assert_eq!(r.last().unwrap().1, vec![b'I']);

        // 7. In-tx probe error self-healing + aborted tx 'E' guard + overlay commit/rollback
        client.write_all(&query_frame("BEGIN")).await.unwrap();
        let _ = read_until_ready(&mut client).await;
        state.fail_next_probe.store(true, Ordering::SeqCst);
        client
            .write_all(&query_frame("SELECT a FROM t WHERE a > 99"))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().1, vec![b'T']); // self-healed!

        client.write_all(&query_frame("SELECT bad")).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().1, vec![b'E']);
        let probes_before_e = state.probe_count.load(Ordering::SeqCst);
        client
            .write_all(&query_frame("SELECT a FROM t WHERE a > 50"))
            .await
            .unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().1, vec![b'E']);
        assert_eq!(state.probe_count.load(Ordering::SeqCst), probes_before_e);
        client.write_all(&query_frame("ROLLBACK")).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        // 8. Utility statements (SET search_path, DEALLOCATE ALL, DISCARD ALL)
        for u in ["SET search_path = public", "DEALLOCATE ALL", "DISCARD ALL"] {
            client.write_all(&query_frame(u)).await.unwrap();
            let _ = read_until_ready(&mut client).await;
        }

        let stats = proxy.stats();
        assert!(stats.queries_probed >= 4);
        assert!(stats.queries_skipped >= 1);
        assert_eq!(stats.copy_out_unwrapped, 1);
        assert_eq!(stats.copy_in_passthrough, 1);
        assert_eq!(stats.excluded_catalog_queries, 1);
        assert!(stats.ddl_statements_seen >= 1);
        assert!(stats.ddl_refreshes >= 1);
        assert_eq!(stats.probe_errors, 1);

        let snap = proxy.snapshot();
        assert!(snap
            .iter()
            .any(|q| q.probe_timing == Some(ProbeTiming::ReadOnly)));
        assert!(snap
            .iter()
            .any(|q| q.probe_timing == Some(ProbeTiming::BeforeMain)));
        assert!(snap.iter().any(|q| q.probe_sql.is_some()));
        assert!(snap.iter().any(|q| q.unprobeable_reason.is_some()));
        assert!(snap.iter().any(|q| !q.probe_errors.is_empty()));

        proxy.refresh_catalog().await.unwrap();
        proxy.reset();
        assert!(proxy.snapshot().is_empty());

        client.write_all(&terminate_frame()).await.unwrap();
        drop(client);
        proxy.shutdown().await.unwrap();
    });
}

#[test]
fn proxy_extended_query_unnamed_isolation_cursor_pipeline_and_flush() {
    block_on(async {
        let state = Arc::new(FakeServerState::default());
        state
            .suspend_first_portal_exec
            .store(true, Ordering::SeqCst);
        let upstream_addr = spawn_fake_pg(Arc::clone(&state)).await;
        let dsn = format!("postgresql://postgres:secret@{upstream_addr}/db?sslmode=disable");
        let proxy = WireCoverageProxy::start(ProxyConfig::from_dsn(&dsn).unwrap())
            .await
            .unwrap();

        let mut client = connect_client(proxy.listen_addr(), false, false).await;

        // 1. Describe-only burst (P + D + S): zero probes, resolves ParameterDescription OIDs
        let probes_before = state.probe_count.load(Ordering::SeqCst);
        let mut desc_burst = Vec::new();
        desc_burst.extend_from_slice(&parse_frame(
            "",
            "SELECT a FROM t WHERE a > $1 LIMIT $2",
            &[0, 0],
        ));
        desc_burst.extend_from_slice(&describe_frame(b'S', ""));
        desc_burst.extend_from_slice(&sync_frame());
        client.write_all(&desc_burst).await.unwrap();
        let _ = read_until_ready(&mut client).await;
        assert_eq!(state.probe_count.load(Ordering::SeqCst), probes_before);

        // 2. Bind + Execute with max_rows=1 (PortalSuspended) + second Execute (probed ONCE!)
        let mut exec1 = Vec::new();
        exec1.extend_from_slice(&bind_frame(
            "",
            "",
            &[0, 1],
            &[Some(b"5"), Some(&10i64.to_be_bytes())],
        ));
        exec1.extend_from_slice(&execute_frame("", 1));
        exec1.extend_from_slice(&sync_frame());
        client.write_all(&exec1).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert!(r.iter().any(|(t, _)| *t == b's'));
        assert!(!state.unnamed_stmt_clobbered.load(Ordering::SeqCst));
        let probes_after_first = state.probe_count.load(Ordering::SeqCst);
        assert_eq!(probes_after_first, probes_before + 1);

        let mut exec2 = Vec::new();
        exec2.extend_from_slice(&execute_frame("", 1));
        exec2.extend_from_slice(&close_frame(b'P', ""));
        exec2.extend_from_slice(&close_frame(b'S', ""));
        exec2.extend_from_slice(&sync_frame());
        client.write_all(&exec2).await.unwrap();
        let _ = read_until_ready(&mut client).await;
        assert_eq!(state.probe_count.load(Ordering::SeqCst), probes_after_first);

        // 3. Multi-Execute pipelined burst ending in Sync
        let mut pipe = Vec::new();
        pipe.extend_from_slice(&parse_frame(
            "s1",
            "SELECT a FROM t WHERE a > $1",
            &[oid::INT4],
        ));
        pipe.extend_from_slice(&bind_frame("p1", "s1", &[0], &[Some(b"1")]));
        pipe.extend_from_slice(&execute_frame("p1", 0));
        pipe.extend_from_slice(&close_frame(b'P', "p1"));
        pipe.extend_from_slice(&parse_frame(
            "s2",
            "UPDATE t SET a = 2 WHERE a = $1",
            &[oid::INT4],
        ));
        pipe.extend_from_slice(&bind_frame("p2", "s2", &[0], &[Some(b"2")]));
        pipe.extend_from_slice(&execute_frame("p2", 0));
        pipe.extend_from_slice(&close_frame(b'P', "p2"));
        pipe.extend_from_slice(&sync_frame());
        client.write_all(&pipe).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.iter().filter(|(t, _)| *t == b'Z').count(), 1);
        assert!(state.probe_count.load(Ordering::SeqCst) >= probes_after_first + 2);

        // 4. Flush ('H') burst followed by Sync ('S') triggers deferred read-only probe
        let probes_before_flush = state.probe_count.load(Ordering::SeqCst);
        let mut fl = Vec::new();
        fl.extend_from_slice(&parse_frame(
            "sf",
            "SELECT a FROM t WHERE a < $1",
            &[oid::INT4],
        ));
        fl.extend_from_slice(&bind_frame("pf", "sf", &[0], &[Some(b"9")]));
        fl.extend_from_slice(&execute_frame("pf", 0));
        fl.extend_from_slice(&flush_frame());
        client.write_all(&fl).await.unwrap();
        // Read ParseComplete, BindComplete, DataRow, CommandComplete
        for _ in 0..4 {
            let _ = read_one_frame(&mut client).await.unwrap();
        }
        client.write_all(&sync_frame()).await.unwrap();
        let _ = read_until_ready(&mut client).await;
        assert_eq!(
            state.probe_count.load(Ordering::SeqCst),
            probes_before_flush + 1
        );

        // 5. Extended Query TxControl, DDL, Utility, pg_catalog, volatile, branchless,
        //    Unknown scalar & Unknown[] IN-list, and unparseable Skipped query + op_tags.
        let ext_stmts = [
            "BEGIN",
            "CREATE TABLE t3 (id int NOT NULL)",
            "COMMIT",
            "SET search_path = public",
            "SELECT relname FROM pg_catalog.pg_class WHERE relkind = 'r'",
            "SELECT clock_timestamp()",
            "SELECT a FROM t",
            "/* op:t.z */ SELECT a FROM t WHERE name = 'alice' AND kind IN ('r', 'v')",
            "/* op:t.a */ SELECT a FROM t WHERE name = 'bob' AND kind IN ('m', 'p')",
            "SELECT * FROM t TABLESAMPLE BERNOULLI(10)",
            "DEALLOCATE s1",
            "DEALLOCATE ALL",
            "DISCARD ALL",
        ];
        for (i, sql) in ext_stmts.iter().enumerate() {
            let name = format!("e{i}");
            let mut msg = Vec::new();
            msg.extend_from_slice(&parse_frame(&name, sql, &[]));
            msg.extend_from_slice(&bind_frame(&name, &name, &[], &[]));
            msg.extend_from_slice(&execute_frame(&name, 0));
            msg.extend_from_slice(&close_frame(b'P', &name));
            msg.extend_from_slice(&close_frame(b'S', &name));
            msg.extend_from_slice(&sync_frame());
            client.write_all(&msg).await.unwrap();
            let _ = read_until_ready(&mut client).await;
        }

        // 6. Extended Query COPY TO STDOUT + multi-Execute pipeline with tx control
        let mut copy_ext = Vec::new();
        copy_ext.extend_from_slice(&parse_frame(
            "cp",
            r#"COPY (SELECT a FROM t WHERE a > 1) TO STDOUT (FORMAT "binary")"#,
            &[],
        ));
        copy_ext.extend_from_slice(&bind_frame("cp", "cp", &[], &[]));
        copy_ext.extend_from_slice(&execute_frame("cp", 0));
        copy_ext.extend_from_slice(&close_frame(b'P', "cp"));
        copy_ext.extend_from_slice(&close_frame(b'S', "cp"));
        copy_ext.extend_from_slice(&sync_frame());
        client.write_all(&copy_ext).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        let mut tx_pipe = Vec::new();
        tx_pipe.extend_from_slice(&parse_frame("tp1", "BEGIN", &[]));
        tx_pipe.extend_from_slice(&bind_frame("tp1", "tp1", &[], &[]));
        tx_pipe.extend_from_slice(&execute_frame("tp1", 0));
        tx_pipe.extend_from_slice(&parse_frame("tp2", "SELECT a FROM t WHERE a > 1", &[]));
        tx_pipe.extend_from_slice(&bind_frame("tp2", "tp2", &[], &[]));
        tx_pipe.extend_from_slice(&execute_frame("tp2", 0));
        tx_pipe.extend_from_slice(&sync_frame());
        client.write_all(&tx_pipe).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        client.write_all(&query_frame("ROLLBACK")).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        // 7. Simple Query empty, unparseable Skipped, and op_tag merge
        client.write_all(&query_frame("")).await.unwrap();
        let _ = read_until_ready(&mut client).await;
        client
            .write_all(&query_frame("SELECT * FROM t TABLESAMPLE BERNOULLI(5)"))
            .await
            .unwrap();
        let _ = read_until_ready(&mut client).await;
        client
            .write_all(&query_frame(
                "/* op:q.b */ SELECT a FROM t WHERE a > 1; /* op:q.a */ SELECT a FROM t WHERE a > 2",
            ))
            .await
            .unwrap();
        let _ = read_until_ready(&mut client).await;

        client.write_all(&terminate_frame()).await.unwrap();
        drop(client);
        proxy.shutdown().await.unwrap();
    });
}

#[test]
fn proxy_flush_pipelines_state_rollback_search_path_and_clean_shutdown() {
    block_on(async {
        let state = Arc::new(FakeServerState::default());
        state
            .suspend_first_portal_exec
            .store(true, Ordering::SeqCst);
        let upstream_addr = spawn_fake_pg(Arc::clone(&state)).await;
        let dsn = format!("postgresql://postgres:secret@{upstream_addr}/db?sslmode=disable");
        let proxy = WireCoverageProxy::start(ProxyConfig::from_dsn(&dsn).unwrap())
            .await
            .unwrap();

        // 1. Startup with options=-c search_path=... triggers session-local catalog refresh
        let mut client = TcpStream::connect(proxy.listen_addr()).await.unwrap();
        client
            .write_all(&startup_v3_packet_with_options(
                "postgres",
                "db",
                Some("-c search_path=s1"),
            ))
            .await
            .unwrap();
        let _ = read_until_ready(&mut client).await;
        assert!(proxy.stats().ddl_refreshes >= 1);

        // 2. Flush PortalSuspended fetch loop + closing Execute + Sync
        let probes_before = state.probe_count.load(Ordering::SeqCst);
        let mut f1 = Vec::new();
        f1.extend_from_slice(&parse_frame(
            "sf1",
            "SELECT a FROM t WHERE a > $1",
            &[oid::INT4],
        ));
        f1.extend_from_slice(&bind_frame("pf1", "sf1", &[0], &[Some(b"1")]));
        f1.extend_from_slice(&execute_frame("pf1", 1));
        f1.extend_from_slice(&flush_frame());
        client.write_all(&f1).await.unwrap();
        for _ in 0..4 {
            let _ = read_one_frame(&mut client).await.unwrap();
        }
        let mut f2 = Vec::new();
        f2.extend_from_slice(&execute_frame("pf1", 0));
        f2.extend_from_slice(&close_frame(b'P', "pf1"));
        f2.extend_from_slice(&sync_frame());
        client.write_all(&f2).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert!(!r.iter().any(|(t, _)| *t == b'E'));
        assert_eq!(state.probe_count.load(Ordering::SeqCst), probes_before + 1);

        // 3. Flush COPY FROM STDIN + Flush empty query + Flush DDL/Utility/Catalog/Skipped/BeforeMain
        let mut f_copy = Vec::new();
        f_copy.extend_from_slice(&parse_frame("sc", "COPY t (a) FROM STDIN", &[]));
        f_copy.extend_from_slice(&bind_frame("pc", "sc", &[], &[]));
        f_copy.extend_from_slice(&execute_frame("pc", 0));
        f_copy.extend_from_slice(&flush_frame());
        client.write_all(&f_copy).await.unwrap();
        for expected_tag in *b"12G" {
            let (tag, _) = read_one_frame(&mut client).await.unwrap();
            assert_eq!(tag, expected_tag);
        }
        let mut copy_data = Vec::new();
        put_msg(&mut copy_data, b'd', b"1\n");
        put_msg(&mut copy_data, b'c', &[]);
        client.write_all(&copy_data).await.unwrap();
        let (tag, _) = read_one_frame(&mut client).await.unwrap();
        assert_eq!(tag, b'C');

        let flush_extras = [
            "",
            "CREATE TEMP TABLE tmp_f (id int NOT NULL)",
            "SELECT relname FROM pg_catalog.pg_class WHERE relkind = 'r'",
            "SELECT clock_timestamp()",
            "SELECT a FROM t",
            "SELECT * FROM t TABLESAMPLE BERNOULLI(5)",
            "COPY (SELECT a FROM t WHERE a > 2) TO STDOUT",
            "SET search_path = public",
            "DEALLOCATE sf1",
            "DEALLOCATE ALL",
            "DISCARD ALL",
        ];
        for (i, sql) in flush_extras.iter().enumerate() {
            let n = format!("fe{i}");
            let mut b = Vec::new();
            b.extend_from_slice(&parse_frame(&n, sql, &[]));
            b.extend_from_slice(&bind_frame(&n, &n, &[], &[]));
            b.extend_from_slice(&execute_frame(&n, 0));
            b.extend_from_slice(&flush_frame());
            client.write_all(&b).await.unwrap();
            loop {
                let (t, _) = read_one_frame(&mut client).await.unwrap();
                if matches!(t, b'C' | b'I') {
                    break;
                }
            }
        }
        // Trailing BeforeMain UPDATE in the closing Sync burst after Flush
        let mut sync_upd = Vec::new();
        sync_upd.extend_from_slice(&parse_frame("fu", "UPDATE t SET a = 3 WHERE a = 1", &[]));
        sync_upd.extend_from_slice(&bind_frame("fu", "fu", &[], &[]));
        sync_upd.extend_from_slice(&execute_frame("fu", 0));
        sync_upd.extend_from_slice(&sync_frame());
        client.write_all(&sync_upd).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        // 4. Flush error followed by second Flush before Sync (must not deadlock)
        let mut fe = Vec::new();
        fe.extend_from_slice(&parse_frame("s_err", "SELECT TRIGGER_ERR", &[]));
        fe.extend_from_slice(&bind_frame("p_err", "s_err", &[], &[]));
        fe.extend_from_slice(&execute_frame("p_err", 0));
        fe.extend_from_slice(&flush_frame());
        client.write_all(&fe).await.unwrap();
        loop {
            let (t, _) = read_one_frame(&mut client).await.unwrap();
            if t == b'E' {
                break;
            }
        }
        let mut fe2 = Vec::new();
        fe2.extend_from_slice(&parse_frame("ignored", "SELECT 1", &[]));
        fe2.extend_from_slice(&flush_frame());
        client.write_all(&fe2).await.unwrap();
        client.write_all(&sync_frame()).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert_eq!(r.last().unwrap().0, b'Z');

        // 5. Failed Parse preserves existing prepared statement + trailing Parse after Execute
        let mut p_keep = Vec::new();
        p_keep.extend_from_slice(&parse_frame("s_keep", "SELECT a FROM t WHERE a > 5", &[]));
        p_keep.extend_from_slice(&sync_frame());
        client.write_all(&p_keep).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        let mut p_fail = Vec::new();
        p_fail.extend_from_slice(&parse_frame("s_keep", "PARSE_ERR bad", &[]));
        p_fail.extend_from_slice(&sync_frame());
        client.write_all(&p_fail).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert!(r.iter().any(|(t, _)| *t == b'E'));

        let mut tail_parse = Vec::new();
        tail_parse.extend_from_slice(&bind_frame("", "s_keep", &[], &[]));
        tail_parse.extend_from_slice(&execute_frame("", 0));
        tail_parse.extend_from_slice(&parse_frame("s_tail", "SELECT a FROM t WHERE a < 9", &[]));
        tail_parse.extend_from_slice(&sync_frame());
        client.write_all(&tail_parse).await.unwrap();
        let _ = read_until_ready(&mut client).await;

        // 6. Un-synced Parse followed immediately by Simple Query 'Q'
        let mut unsync = Vec::new();
        unsync.extend_from_slice(&parse_frame("s_unsync", "SELECT 1", &[]));
        unsync.extend_from_slice(&query_frame("SELECT 2"));
        client.write_all(&unsync).await.unwrap();
        let r = read_until_ready(&mut client).await;
        assert!(r.iter().any(|(t, _)| *t == b'1'));

        // 7. SAVEPOINT + DDL + ROLLBACK TO SAVEPOINT + RESET search_path + CREATE TEMP TABLE
        for sql in [
            "BEGIN",
            "SAVEPOINT sp1",
            "CREATE TABLE t_sp (id int NOT NULL)",
            "ROLLBACK TO SAVEPOINT sp1",
            "ROLLBACK",
            "CREATE TEMP TABLE tmp_only (id int NOT NULL)",
            "SET search_path = s1",
            "CREATE TABLE t_custom (id int NOT NULL)",
            "RESET search_path",
            "BEGIN",
            "CREATE TABLE t_err (id int NOT NULL)",
            "TRIGGER_ERR",
            "ROLLBACK TO SAVEPOINT sp_recover",
            "COMMIT",
        ] {
            client.write_all(&query_frame(sql)).await.unwrap();
            let _ = read_until_ready(&mut client).await;
        }

        // 8. Leave an open client connected and call shutdown() -> connections_active drops to 0
        let _idle = connect_client(proxy.listen_addr(), false, false).await;
        assert!(proxy.stats().connections_active >= 2);
        proxy.stop().await.unwrap();
        assert_eq!(proxy.stats().connections_active, 0);
        drop(client);
    });
}
