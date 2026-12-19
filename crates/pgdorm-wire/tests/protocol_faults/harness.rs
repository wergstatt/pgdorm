//! Shared loopback `TcpListener` fault-injector helpers for `protocol_faults`.

use std::future::Future;

use pgdorm_compiler::{compile_raw, CompiledQuery};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

pub(crate) fn block_on<F: Future>(f: F) -> F::Output {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
        .block_on(f)
}

pub(crate) fn put_msg(buf: &mut Vec<u8>, tag: u8, payload: &[u8]) {
    buf.push(tag);
    buf.extend_from_slice(&((payload.len() + 4) as i32).to_be_bytes());
    buf.extend_from_slice(payload);
}

pub(crate) fn auth_ok_frame() -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &0i32.to_be_bytes());
    out
}

pub(crate) fn param_status_frame(k: &str, v: &str) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(k.as_bytes());
    payload.push(0);
    payload.extend_from_slice(v.as_bytes());
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'S', &payload);
    out
}

pub(crate) fn backend_key_frame(pid: i32, key: i32) -> Vec<u8> {
    let mut payload = Vec::with_capacity(8);
    payload.extend_from_slice(&pid.to_be_bytes());
    payload.extend_from_slice(&key.to_be_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'K', &payload);
    out
}

pub(crate) fn ready_frame(status: u8) -> Vec<u8> {
    let mut out = Vec::new();
    put_msg(&mut out, b'Z', &[status]);
    out
}

pub(crate) fn error_frame(sqlstate: &str, message: &str) -> Vec<u8> {
    error_frame_opt_routine(sqlstate, message, None)
}

pub(crate) fn error_frame_with_routine(sqlstate: &str, message: &str, routine: &str) -> Vec<u8> {
    error_frame_opt_routine(sqlstate, message, Some(routine))
}

pub(crate) fn error_frame_opt_routine(
    sqlstate: &str,
    message: &str,
    routine: Option<&str>,
) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.push(b'S');
    payload.extend_from_slice(b"ERROR\0");
    payload.push(b'C');
    payload.extend_from_slice(sqlstate.as_bytes());
    payload.push(0);
    payload.push(b'M');
    payload.extend_from_slice(message.as_bytes());
    payload.push(0);
    if let Some(r) = routine {
        payload.push(b'R');
        payload.extend_from_slice(r.as_bytes());
        payload.push(0);
    }
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'E', &payload);
    out
}

pub(crate) fn row_desc_int8_text() -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(&2i16.to_be_bytes());
    payload.extend_from_slice(b"id\0");
    payload.extend_from_slice(&0i32.to_be_bytes());
    payload.extend_from_slice(&0i16.to_be_bytes());
    payload.extend_from_slice(&20i32.to_be_bytes()); // int8 oid
    payload.extend_from_slice(&8i16.to_be_bytes());
    payload.extend_from_slice(&(-1i32).to_be_bytes());
    payload.extend_from_slice(&1i16.to_be_bytes()); // binary
    payload.extend_from_slice(b"name\0");
    payload.extend_from_slice(&0i32.to_be_bytes());
    payload.extend_from_slice(&0i16.to_be_bytes());
    payload.extend_from_slice(&25i32.to_be_bytes()); // text oid
    payload.extend_from_slice(&(-1i16).to_be_bytes());
    payload.extend_from_slice(&(-1i32).to_be_bytes());
    payload.extend_from_slice(&1i16.to_be_bytes()); // binary
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &payload);
    out
}

pub(crate) fn data_row_int8_text(id: i64, name: &str) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(&2i16.to_be_bytes());
    payload.extend_from_slice(&8i32.to_be_bytes());
    payload.extend_from_slice(&id.to_be_bytes());
    payload.extend_from_slice(&(name.len() as i32).to_be_bytes());
    payload.extend_from_slice(name.as_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &payload);
    out
}

pub(crate) fn data_row_single_text(val: &str) -> Vec<u8> {
    let mut payload = Vec::new();
    payload.extend_from_slice(&1i16.to_be_bytes());
    payload.extend_from_slice(&(val.len() as i32).to_be_bytes());
    payload.extend_from_slice(val.as_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &payload);
    out
}

pub(crate) fn command_complete_frame(tag: &str) -> Vec<u8> {
    let mut payload = tag.as_bytes().to_vec();
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'C', &payload);
    out
}

pub(crate) async fn read_startup(stream: &mut TcpStream) -> Vec<u8> {
    loop {
        let mut len_buf = [0u8; 4];
        stream.read_exact(&mut len_buf).await.unwrap();
        let len = i32::from_be_bytes(len_buf) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        // Decline PostgreSQL SSLRequest (code 80877103) like a non-TLS server so
        // default `sslmode=prefer` connections proceed cleanly with StartupMessage.
        if body == 80_877_103i32.to_be_bytes() {
            stream.write_all(b"N").await.unwrap();
            continue;
        }
        return body;
    }
}

pub(crate) async fn read_until_sync(stream: &mut TcpStream) -> Vec<u8> {
    let mut tags = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        tags.push(tag);
        if tag == b'S' || tag == b'Q' {
            break;
        }
    }
    tags
}

pub(crate) async fn write_handshake(stream: &mut TcpStream, version: &str) {
    let mut bytes = Vec::new();
    bytes.extend_from_slice(&auth_ok_frame());
    bytes.extend_from_slice(&param_status_frame("server_version", version));
    bytes.extend_from_slice(&backend_key_frame(4242, 9999));
    bytes.extend_from_slice(&ready_frame(b'I'));
    stream.write_all(&bytes).await.unwrap();
}

pub(crate) fn simple_select_query(sql: &str) -> CompiledQuery {
    compile_raw(sql.to_string(), vec![], vec![], true)
}

pub(crate) fn notification_frame(pid: i32, channel: &str, payload: &str) -> Vec<u8> {
    let mut body = Vec::new();
    body.extend_from_slice(&pid.to_be_bytes());
    body.extend_from_slice(channel.as_bytes());
    body.push(0);
    body.extend_from_slice(payload.as_bytes());
    body.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'A', &body);
    out
}

pub(crate) fn row_desc_single(name: &str, oid: i32, fmt: i16) -> Vec<u8> {
    let mut p = Vec::new();
    p.extend_from_slice(&1i16.to_be_bytes());
    p.extend_from_slice(name.as_bytes());
    p.push(0);
    p.extend_from_slice(&0i32.to_be_bytes());
    p.extend_from_slice(&0i16.to_be_bytes());
    p.extend_from_slice(&oid.to_be_bytes());
    p.extend_from_slice(&(-1i16).to_be_bytes());
    p.extend_from_slice(&(-1i32).to_be_bytes());
    p.extend_from_slice(&fmt.to_be_bytes());
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &p);
    out
}

pub(crate) fn encode_bool_array_bin(bools: &[bool]) -> Vec<u8> {
    let mut b = Vec::new();
    b.extend_from_slice(&1i32.to_be_bytes()); // ndim
    b.extend_from_slice(&0i32.to_be_bytes()); // has_null
    b.extend_from_slice(&16i32.to_be_bytes()); // BOOL oid
    b.extend_from_slice(&(bools.len() as i32).to_be_bytes()); // dim len
    b.extend_from_slice(&1i32.to_be_bytes()); // lower bound
    for &v in bools {
        b.extend_from_slice(&1i32.to_be_bytes());
        b.push(u8::from(v));
    }
    b
}

pub(crate) fn row_desc_probe(with_count: bool) -> Vec<u8> {
    let mut payload = Vec::new();
    let ncols: i16 = if with_count { 2 } else { 1 };
    payload.extend_from_slice(&ncols.to_be_bytes());
    payload.extend_from_slice(b"b\0");
    payload.extend_from_slice(&0i32.to_be_bytes());
    payload.extend_from_slice(&0i16.to_be_bytes());
    payload.extend_from_slice(&1000i32.to_be_bytes()); // BOOL_ARRAY oid
    payload.extend_from_slice(&(-1i16).to_be_bytes());
    payload.extend_from_slice(&(-1i32).to_be_bytes());
    payload.extend_from_slice(&1i16.to_be_bytes());
    if with_count {
        payload.extend_from_slice(b"n\0");
        payload.extend_from_slice(&0i32.to_be_bytes());
        payload.extend_from_slice(&0i16.to_be_bytes());
        payload.extend_from_slice(&20i32.to_be_bytes()); // INT8 oid
        payload.extend_from_slice(&8i16.to_be_bytes());
        payload.extend_from_slice(&(-1i32).to_be_bytes());
        payload.extend_from_slice(&1i16.to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'T', &payload);
    out
}

pub(crate) fn data_row_probe(bools: &[bool], attempted: Option<i64>) -> Vec<u8> {
    let mut payload = Vec::new();
    let ncols: i16 = if attempted.is_some() { 2 } else { 1 };
    payload.extend_from_slice(&ncols.to_be_bytes());
    let arr = encode_bool_array_bin(bools);
    payload.extend_from_slice(&(arr.len() as i32).to_be_bytes());
    payload.extend_from_slice(&arr);
    if let Some(n) = attempted {
        payload.extend_from_slice(&8i32.to_be_bytes());
        payload.extend_from_slice(&n.to_be_bytes());
    }
    let mut out = Vec::new();
    put_msg(&mut out, b'D', &payload);
    out
}

pub(crate) async fn read_wave_sqls(stream: &mut TcpStream) -> Vec<String> {
    let mut sqls = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        if tag == b'P' {
            // Parse: stmt_name\0sql\0...
            let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
            if parts.len() >= 2 {
                sqls.push(String::from_utf8_lossy(parts[1]).into_owned());
            }
        } else if tag == b'Q' {
            let trimmed = body.split(|&b| b == 0).next().unwrap_or(&[]);
            sqls.push(String::from_utf8_lossy(trimmed).into_owned());
            break;
        } else if tag == b'S' {
            break;
        }
    }
    sqls
}

pub(crate) fn push_cmd_ok(buf: &mut Vec<u8>, tag: &str) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    put_msg(buf, b'n', &[]);
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&command_complete_frame(tag));
    put_msg(buf, b'3', &[]);
}

pub(crate) fn push_select_text_ok(buf: &mut Vec<u8>, val: &str) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    buf.extend_from_slice(&row_desc_single("v", 25, 1));
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&data_row_single_text(val));
    buf.extend_from_slice(&command_complete_frame("SELECT 1"));
    put_msg(buf, b'3', &[]);
}

pub(crate) fn push_probe_ok(buf: &mut Vec<u8>, bools: &[bool], attempted: Option<i64>) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    buf.extend_from_slice(&row_desc_probe(attempted.is_some()));
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&data_row_probe(bools, attempted));
    buf.extend_from_slice(&command_complete_frame("SELECT 1"));
    put_msg(buf, b'3', &[]);
}

pub(crate) async fn read_wave_parses(stream: &mut TcpStream) -> Vec<(String, String)> {
    let mut parses = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        if tag == b'P' {
            let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
            if parts.len() >= 2 {
                parses.push((
                    String::from_utf8_lossy(parts[0]).into_owned(),
                    String::from_utf8_lossy(parts[1]).into_owned(),
                ));
            }
        } else if tag == b'Q' {
            let trimmed = body.split(|&b| b == 0).next().unwrap_or(&[]);
            parses.push((String::new(), String::from_utf8_lossy(trimmed).into_owned()));
            break;
        } else if tag == b'S' {
            break;
        }
    }
    parses
}

pub(crate) async fn read_pg_msg(s: &mut TcpStream) -> Option<(u8, Vec<u8>)> {
    let mut hdr = [0u8; 5];
    if s.read_exact(&mut hdr).await.is_err() {
        return None;
    }
    let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
    let mut body = vec![0u8; len.saturating_sub(4)];
    if !body.is_empty() && s.read_exact(&mut body).await.is_err() {
        return None;
    }
    Some((hdr[0], body))
}

pub(crate) async fn accept_and_handshake(listener: &TcpListener) -> TcpStream {
    let (mut s, _) = listener.accept().await.unwrap();
    let _ = read_startup(&mut s).await;
    let mut greet = Vec::new();
    greet.extend_from_slice(&auth_ok_frame());
    greet.extend_from_slice(&param_status_frame("server_version", "19.0"));
    greet.extend_from_slice(&backend_key_frame(1234, 5678));
    greet.extend_from_slice(&ready_frame(b'I'));
    s.write_all(&greet).await.unwrap();
    s
}

pub(crate) async fn read_wave_msgs(stream: &mut TcpStream) -> Vec<(u8, Vec<u8>)> {
    let mut msgs = Vec::new();
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let tag = hdr[0];
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len.saturating_sub(4)];
        if !body.is_empty() {
            stream.read_exact(&mut body).await.unwrap();
        }
        msgs.push((tag, body));
        if tag == b'S' || tag == b'Q' {
            break;
        }
    }
    msgs
}
