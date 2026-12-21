//! Shared SASL, extended-protocol reply builders, and batch readers for `protocol_faults`.

use pgdorm_wire::{PgConfig, PoolMode};
use tokio::io::AsyncWriteExt;
use tokio::net::TcpStream;

use crate::harness::{
    command_complete_frame, data_row_int8_text, data_row_single_text, error_frame_with_routine,
    push_cmd_ok, put_msg, read_pg_msg, ready_frame, row_desc_int8_text, row_desc_single,
};

pub(crate) fn sasl_offer(mechs: &[&str]) -> Vec<u8> {
    let mut p = 10i32.to_be_bytes().to_vec();
    for m in mechs {
        p.extend_from_slice(m.as_bytes());
        p.push(0);
    }
    p.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &p);
    out
}

pub(crate) fn sasl_continue(data: &[u8]) -> Vec<u8> {
    let mut p = 11i32.to_be_bytes().to_vec();
    p.extend_from_slice(data);
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &p);
    out
}

pub(crate) fn sasl_final(data: &[u8]) -> Vec<u8> {
    let mut p = 12i32.to_be_bytes().to_vec();
    p.extend_from_slice(data);
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &p);
    out
}

pub(crate) async fn read_sasl_msg(s: &mut TcpStream) -> Vec<u8> {
    let (tag, body) = read_pg_msg(s).await.unwrap();
    assert_eq!(tag, b'p');
    body
}

pub(crate) fn error_frame_rich(
    sqlstate: &str,
    message: &str,
    detail: Option<&str>,
    position: Option<u32>,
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
    if let Some(d) = detail {
        payload.push(b'D');
        payload.extend_from_slice(d.as_bytes());
        payload.push(0);
    }
    if let Some(pos) = position {
        payload.push(b'P');
        payload.extend_from_slice(pos.to_string().as_bytes());
        payload.push(0);
    }
    payload.push(0);
    let mut out = Vec::new();
    put_msg(&mut out, b'E', &payload);
    out
}

pub(crate) fn push_select_int8_text_ok(buf: &mut Vec<u8>, id: i64, name: &str) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    buf.extend_from_slice(&row_desc_int8_text());
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&data_row_int8_text(id, name));
    buf.extend_from_slice(&command_complete_frame("SELECT 1"));
    put_msg(buf, b'3', &[]);
}

pub(crate) fn push_select_single_ok(
    buf: &mut Vec<u8>,
    col: &str,
    oid: i32,
    fmt: i16,
    val: &str,
    tag: &str,
) {
    put_msg(buf, b'1', &[]);
    put_msg(buf, b't', &0i16.to_be_bytes());
    buf.extend_from_slice(&row_desc_single(col, oid, fmt));
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&data_row_single_text(val));
    buf.extend_from_slice(&command_complete_frame(tag));
    put_msg(buf, b'3', &[]);
}

pub(crate) fn push_cached_cmd_ok(buf: &mut Vec<u8>, tag: &str) {
    put_msg(buf, b'2', &[]);
    put_msg(buf, b'n', &[]);
    buf.extend_from_slice(&command_complete_frame(tag));
    put_msg(buf, b'3', &[]);
}

pub(crate) fn push_cached_select_row(buf: &mut Vec<u8>, col: &str, oid: i32, fmt: i16, val: &str) {
    put_msg(buf, b'2', &[]);
    buf.extend_from_slice(&row_desc_single(col, oid, fmt));
    buf.extend_from_slice(&data_row_single_text(val));
    buf.extend_from_slice(&command_complete_frame("SELECT 1"));
    put_msg(buf, b'3', &[]);
}

pub(crate) fn push_stale_plan_err(buf: &mut Vec<u8>) {
    buf.extend_from_slice(&error_frame_with_routine(
        "0A000",
        "cached plan must not change result type",
        "RevalidateCachedQuery",
    ));
}

pub(crate) fn extract_parse_sqls(msgs: &[(u8, Vec<u8>)]) -> Vec<String> {
    msgs.iter()
        .filter(|(tag, _)| *tag == b'P')
        .map(|(_, body)| {
            let parts: Vec<&[u8]> = body.split(|&b| b == 0).collect();
            String::from_utf8_lossy(parts.get(1).copied().unwrap_or(&[])).into_owned()
        })
        .collect()
}

pub(crate) async fn write_ready_wave(s: &mut TcpStream, buf: &mut Vec<u8>, status: u8) {
    buf.extend_from_slice(&ready_frame(status));
    s.write_all(buf).await.unwrap();
}

pub(crate) async fn reply_simple_cmd(s: &mut TcpStream, tag: &str, status: u8) {
    let mut resp = command_complete_frame(tag);
    write_ready_wave(s, &mut resp, status).await;
}

pub(crate) async fn reply_ext_cmd(s: &mut TcpStream, tag: &str, status: u8) {
    let mut resp = Vec::new();
    push_cmd_ok(&mut resp, tag);
    write_ready_wave(s, &mut resp, status).await;
}

pub(crate) async fn read_batch_msgs(
    s: &mut TcpStream,
    stop_on_flush: bool,
) -> Option<Vec<(u8, Vec<u8>)>> {
    let first = read_pg_msg(s).await?;
    let mut msgs = vec![first];
    let first_tag = msgs[0].0;
    if first_tag == b'Q' || first_tag == b'S' || (stop_on_flush && first_tag == b'H') {
        return Some(msgs);
    }
    loop {
        let (tag, body) = read_pg_msg(s).await?;
        msgs.push((tag, body));
        if tag == b'S' || (stop_on_flush && tag == b'H') {
            return Some(msgs);
        }
    }
}

pub(crate) fn loopback_cfg(port: u16, schema: Option<&str>, mode: Option<PoolMode>) -> PgConfig {
    let mut cfg = PgConfig::from_dsn(
        &format!("postgresql://u:p@127.0.0.1:{port}/db"),
        schema.map(str::to_owned),
    )
    .unwrap();
    if let Some(m) = mode {
        cfg = cfg.with_pool_mode(m);
    }
    cfg
}
