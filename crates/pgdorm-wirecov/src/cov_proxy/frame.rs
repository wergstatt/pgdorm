//! PostgreSQL v3 raw wire framing, startup/cancel codecs, and proxy DSN rewriting.

use std::sync::Arc;

use bytes::{BufMut, BytesMut};
use postgres_protocol::message::backend::Message;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};

use pgdorm_wire::error::WireError;
use pgdorm_wire::row::{ColumnMeta, PgRow};

pub(crate) const SSL_REQUEST_CODE: i32 = 80_877_103;
pub(crate) const GSSENC_REQUEST_CODE: i32 = 80_877_104;
pub(crate) const CANCEL_REQUEST_CODE: i32 = 80_877_102;
pub(crate) const PROTOCOL_V3_CODE: i32 = 196_608;
pub(crate) const PROXY_STMT_NAME: &str = "_pgdorm_cov_p";

const MAX_FRAME_LEN: usize = 256 * 1024 * 1024;
const MAX_STARTUP_LEN: usize = 10_000;

/// One raw PostgreSQL v3 tagged wire frame (`tag: u8`, `len: i32`, `payload`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct RawFrame {
    pub(crate) tag: u8,
    pub(crate) payload: Vec<u8>,
}

impl RawFrame {
    pub(crate) fn new(tag: u8, payload: Vec<u8>) -> Self {
        Self { tag, payload }
    }

    pub(crate) fn write_to_buf(&self, out: &mut Vec<u8>) {
        out.push(self.tag);
        let len = (self.payload.len() + 4) as i32;
        out.extend_from_slice(&len.to_be_bytes());
        out.extend_from_slice(&self.payload);
    }

    pub(crate) fn encode(&self) -> Vec<u8> {
        let mut out = Vec::with_capacity(5 + self.payload.len());
        self.write_to_buf(&mut out);
        out
    }

    pub(crate) async fn read_from<R: AsyncRead + Unpin>(
        reader: &mut R,
    ) -> Result<Option<Self>, WireError> {
        let mut header = [0u8; 5];
        let mut filled = 0usize;
        while filled < 5 {
            let n = reader.read(&mut header[filled..]).await?;
            if n == 0 {
                if filled == 0 {
                    return Ok(None);
                }
                return Err(WireError::Protocol(
                    "connection closed mid-frame header".into(),
                ));
            }
            filled += n;
        }
        let tag = header[0];
        let raw_len = i32::from_be_bytes([header[1], header[2], header[3], header[4]]);
        if raw_len < 4 {
            return Err(WireError::Protocol(format!(
                "invalid PG v3 frame length {raw_len} for tag 0x{tag:02x}"
            )));
        }
        let payload_len = (raw_len - 4) as usize;
        if payload_len > MAX_FRAME_LEN {
            return Err(WireError::Protocol(format!(
                "PG v3 frame length {payload_len} exceeds safety limit"
            )));
        }
        let mut payload = vec![0u8; payload_len];
        if payload_len > 0 {
            reader.read_exact(&mut payload).await?;
        }
        Ok(Some(Self { tag, payload }))
    }
}

pub(crate) async fn write_frame<W: AsyncWrite + Unpin>(
    writer: &mut W,
    frame: &RawFrame,
) -> Result<(), WireError> {
    let bytes = frame.encode();
    writer.write_all(&bytes).await?;
    writer.flush().await?;
    Ok(())
}

pub(crate) async fn write_frames<W: AsyncWrite + Unpin>(
    writer: &mut W,
    frames: &[RawFrame],
) -> Result<(), WireError> {
    let total: usize = frames.iter().map(|f| 5 + f.payload.len()).sum();
    let mut out = Vec::with_capacity(total);
    for frame in frames {
        frame.write_to_buf(&mut out);
    }
    writer.write_all(&out).await?;
    writer.flush().await?;
    Ok(())
}

/// Initial untagged client packet before protocol 3.0 frames begin.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum StartupPacket {
    SslRequest,
    GssEncRequest,
    CancelRequest { pid: i32, secret_key: i32 },
    StartupV3 { raw: Vec<u8> },
}

pub(crate) async fn read_startup_packet<R: AsyncRead + Unpin>(
    reader: &mut R,
) -> Result<Option<StartupPacket>, WireError> {
    let mut header = [0u8; 8];
    let mut filled = 0usize;
    while filled < 8 {
        let n = reader.read(&mut header[filled..]).await?;
        if n == 0 {
            if filled == 0 {
                return Ok(None);
            }
            return Err(WireError::Protocol(
                "connection closed mid-startup header".into(),
            ));
        }
        filled += n;
    }
    let len = i32::from_be_bytes([header[0], header[1], header[2], header[3]]);
    let code = i32::from_be_bytes([header[4], header[5], header[6], header[7]]);
    match code {
        SSL_REQUEST_CODE if len == 8 => Ok(Some(StartupPacket::SslRequest)),
        GSSENC_REQUEST_CODE if len == 8 => Ok(Some(StartupPacket::GssEncRequest)),
        CANCEL_REQUEST_CODE if len == 16 => {
            let mut key_bytes = [0u8; 8];
            reader.read_exact(&mut key_bytes).await?;
            let pid = i32::from_be_bytes([key_bytes[0], key_bytes[1], key_bytes[2], key_bytes[3]]);
            let secret_key =
                i32::from_be_bytes([key_bytes[4], key_bytes[5], key_bytes[6], key_bytes[7]]);
            Ok(Some(StartupPacket::CancelRequest { pid, secret_key }))
        }
        PROTOCOL_V3_CODE if (8..=MAX_STARTUP_LEN as i32).contains(&len) => {
            let total = len as usize;
            let mut raw = vec![0u8; total];
            raw[..8].copy_from_slice(&header);
            if total > 8 {
                reader.read_exact(&mut raw[8..]).await?;
            }
            Ok(Some(StartupPacket::StartupV3 { raw }))
        }
        _ => Err(WireError::Protocol(format!(
            "unsupported startup packet (len={len}, code={code})"
        ))),
    }
}

pub(crate) fn encode_query_frame(sql: &str) -> RawFrame {
    let mut payload = Vec::with_capacity(sql.len() + 1);
    payload.extend_from_slice(sql.as_bytes());
    payload.push(0);
    RawFrame::new(b'Q', payload)
}

pub(crate) fn encode_sync_frame() -> RawFrame {
    RawFrame::new(b'S', Vec::new())
}

pub(crate) fn encode_ready_frame(status: u8) -> RawFrame {
    RawFrame::new(b'Z', vec![status])
}

pub(crate) fn parse_cstr(buf: &[u8], pos: &mut usize) -> Result<String, WireError> {
    let slice = buf
        .get(*pos..)
        .ok_or_else(|| WireError::Protocol("unexpected EOF reading C-string".into()))?;
    let nul = slice
        .iter()
        .position(|&b| b == 0)
        .ok_or_else(|| WireError::Protocol("unterminated C-string in PG frame".into()))?;
    let text = String::from_utf8_lossy(&slice[..nul]).into_owned();
    *pos += nul + 1;
    Ok(text)
}

fn read_i16_at(buf: &[u8], pos: &mut usize) -> Result<i16, WireError> {
    let bytes: [u8; 2] = buf
        .get(*pos..*pos + 2)
        .and_then(|s| s.try_into().ok())
        .ok_or_else(|| WireError::Protocol("truncated i16 in PG frame".into()))?;
    *pos += 2;
    Ok(i16::from_be_bytes(bytes))
}

fn read_i32_at(buf: &[u8], pos: &mut usize) -> Result<i32, WireError> {
    let bytes: [u8; 4] = buf
        .get(*pos..*pos + 4)
        .and_then(|s| s.try_into().ok())
        .ok_or_else(|| WireError::Protocol("truncated i32 in PG frame".into()))?;
    *pos += 4;
    Ok(i32::from_be_bytes(bytes))
}

pub(crate) fn parse_query_sql(payload: &[u8]) -> Result<String, WireError> {
    let mut pos = 0usize;
    parse_cstr(payload, &mut pos)
}

/// Returns `true` if a `StartupV3` packet sets a custom `search_path` (either directly or via `options`).
pub(crate) fn startup_sets_search_path(raw: &[u8]) -> bool {
    let mut pos = 8usize;
    while pos < raw.len() {
        if raw[pos] == 0 {
            break;
        }
        let Ok(key) = parse_cstr(raw, &mut pos) else {
            break;
        };
        let Ok(val) = parse_cstr(raw, &mut pos) else {
            break;
        };
        if key.eq_ignore_ascii_case("search_path")
            || (key.eq_ignore_ascii_case("options")
                && val.to_ascii_lowercase().contains("search_path"))
        {
            return true;
        }
    }
    false
}

#[derive(Debug, Clone)]
pub(crate) struct ParsedParseMsg {
    pub(crate) stmt_name: String,
    pub(crate) sql: String,
    pub(crate) param_oids: Vec<u32>,
}

pub(crate) fn parse_parse_msg(payload: &[u8]) -> Result<ParsedParseMsg, WireError> {
    let mut pos = 0usize;
    let stmt_name = parse_cstr(payload, &mut pos)?;
    let sql = parse_cstr(payload, &mut pos)?;
    let count = read_i16_at(payload, &mut pos)?;
    if count < 0 {
        return Err(WireError::Protocol(
            "negative param OID count in Parse".into(),
        ));
    }
    let mut param_oids = Vec::with_capacity(count as usize);
    for _ in 0..count {
        param_oids.push(read_i32_at(payload, &mut pos)? as u32);
    }
    Ok(ParsedParseMsg {
        stmt_name,
        sql,
        param_oids,
    })
}

/// Raw bound parameter payload captured verbatim from a client Extended Query `Bind` frame.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct BoundRawParam {
    pub(crate) format: i16,
    pub(crate) bytes: Option<Vec<u8>>,
}

#[derive(Debug, Clone)]
pub(crate) struct ParsedBindMsg {
    pub(crate) portal_name: String,
    pub(crate) stmt_name: String,
    pub(crate) params: Vec<BoundRawParam>,
}

pub(crate) fn parse_bind_msg(payload: &[u8]) -> Result<ParsedBindMsg, WireError> {
    let mut pos = 0usize;
    let portal_name = parse_cstr(payload, &mut pos)?;
    let stmt_name = parse_cstr(payload, &mut pos)?;
    let fmt_count = read_i16_at(payload, &mut pos)?;
    if fmt_count < 0 {
        return Err(WireError::Protocol("negative format count in Bind".into()));
    }
    let mut formats = Vec::with_capacity(fmt_count as usize);
    for _ in 0..fmt_count {
        formats.push(read_i16_at(payload, &mut pos)?);
    }
    let param_count = read_i16_at(payload, &mut pos)?;
    if param_count < 0 {
        return Err(WireError::Protocol("negative param count in Bind".into()));
    }
    let mut params = Vec::with_capacity(param_count as usize);
    for idx in 0..(param_count as usize) {
        let len = read_i32_at(payload, &mut pos)?;
        let fmt = match formats.len() {
            0 => 0,
            1 => formats[0],
            _ => formats.get(idx).copied().unwrap_or(0),
        };
        let bytes = if len < 0 {
            None
        } else {
            let n = len as usize;
            let slice = payload
                .get(pos..pos + n)
                .ok_or_else(|| WireError::Protocol("truncated Bind param value".into()))?;
            pos += n;
            Some(slice.to_vec())
        };
        params.push(BoundRawParam { format: fmt, bytes });
    }
    Ok(ParsedBindMsg {
        portal_name,
        stmt_name,
        params,
    })
}

pub(crate) fn parse_describe_or_close(payload: &[u8]) -> Result<(u8, String), WireError> {
    let Some(&kind) = payload.first() else {
        return Err(WireError::Protocol("empty Describe/Close frame".into()));
    };
    let mut pos = 1usize;
    let name = parse_cstr(payload, &mut pos)?;
    Ok((kind, name))
}

pub(crate) fn parse_execute_msg(payload: &[u8]) -> Result<(String, i32), WireError> {
    let mut pos = 0usize;
    let portal_name = parse_cstr(payload, &mut pos)?;
    let max_rows = read_i32_at(payload, &mut pos)?;
    Ok((portal_name, max_rows))
}

pub(crate) fn parse_auth_code(payload: &[u8]) -> Option<i32> {
    let bytes: [u8; 4] = payload.get(..4)?.try_into().ok()?;
    Some(i32::from_be_bytes(bytes))
}

/// Strip `SCRAM-SHA-256-PLUS` from `AuthenticationSASL` when upstream uses TLS but client uses
/// plaintext loopback, preventing channel-binding failure on the client.
pub(crate) fn strip_scram_plus_from_auth_sasl(frame: &RawFrame) -> RawFrame {
    if frame.tag != b'R' || parse_auth_code(&frame.payload) != Some(10) {
        return frame.clone();
    }
    let mut mechs: Vec<&[u8]> = Vec::new();
    let mut pos = 4usize;
    while pos < frame.payload.len() {
        let Some(rel) = frame.payload[pos..].iter().position(|&b| b == 0) else {
            return frame.clone();
        };
        if rel == 0 {
            break;
        }
        mechs.push(&frame.payload[pos..pos + rel]);
        pos += rel + 1;
    }
    let has_plain = mechs.iter().any(|m| *m == b"SCRAM-SHA-256");
    let has_plus = mechs.iter().any(|m| *m == b"SCRAM-SHA-256-PLUS");
    if !(has_plain && has_plus) {
        return frame.clone();
    }
    let mut new_payload = Vec::with_capacity(frame.payload.len());
    new_payload.extend_from_slice(&10i32.to_be_bytes());
    for mech in mechs {
        if mech != b"SCRAM-SHA-256-PLUS" {
            new_payload.extend_from_slice(mech);
            new_payload.push(0);
        }
    }
    new_payload.push(0);
    RawFrame::new(b'R', new_payload)
}

pub(crate) fn parse_param_description(payload: &[u8]) -> Result<Vec<u32>, WireError> {
    let mut pos = 0usize;
    let count = read_i16_at(payload, &mut pos)?;
    if count < 0 {
        return Err(WireError::Protocol(
            "negative count in ParameterDescription".into(),
        ));
    }
    let mut oids = Vec::with_capacity(count as usize);
    for _ in 0..count {
        oids.push(read_i32_at(payload, &mut pos)? as u32);
    }
    Ok(oids)
}

pub(crate) fn parse_command_complete_tag(payload: &[u8]) -> String {
    let end = payload
        .iter()
        .position(|&b| b == 0)
        .unwrap_or(payload.len());
    String::from_utf8_lossy(&payload[..end]).into_owned()
}

pub(crate) fn parse_param_status(payload: &[u8]) -> Option<(String, String)> {
    let mut pos = 0usize;
    let key = parse_cstr(payload, &mut pos).ok()?;
    let val = parse_cstr(payload, &mut pos).ok()?;
    Some((key, val))
}

pub(crate) fn parse_error_summary(payload: &[u8]) -> String {
    let mut sqlstate = String::new();
    let mut message = String::new();
    let mut pos = 0usize;
    while pos < payload.len() {
        let code = payload[pos];
        pos += 1;
        if code == 0 {
            break;
        }
        let Ok(val) = parse_cstr(payload, &mut pos) else {
            break;
        };
        match code {
            b'C' => sqlstate = val,
            b'M' => message = val,
            _ => {}
        }
    }
    if sqlstate.is_empty() {
        message
    } else {
        format!("PostgreSQL error [{sqlstate}]: {message}")
    }
}

pub(crate) fn parse_row_description_cols(payload: &[u8]) -> Result<Vec<ColumnMeta>, WireError> {
    let mut pos = 0usize;
    let count = read_i16_at(payload, &mut pos)?;
    if count < 0 {
        return Err(WireError::Protocol(
            "negative column count in RowDescription".into(),
        ));
    }
    let mut cols = Vec::with_capacity(count as usize);
    for _ in 0..count {
        let name = parse_cstr(payload, &mut pos)?;
        let _table_oid = read_i32_at(payload, &mut pos)?;
        let _col_id = read_i16_at(payload, &mut pos)?;
        let pg_oid = read_i32_at(payload, &mut pos)? as u32;
        let _type_size = read_i16_at(payload, &mut pos)?;
        let _type_mod = read_i32_at(payload, &mut pos)?;
        let format = read_i16_at(payload, &mut pos)?;
        cols.push(ColumnMeta {
            name,
            pg_oid,
            format,
        });
    }
    Ok(cols)
}

pub(crate) fn parse_data_row_to_pg_row(
    payload: &[u8],
    columns: &Arc<Vec<ColumnMeta>>,
) -> Result<PgRow, WireError> {
    let mut raw = BytesMut::with_capacity(5 + payload.len());
    raw.put_u8(b'D');
    raw.put_i32((payload.len() + 4) as i32);
    raw.put_slice(payload);
    match Message::parse(&mut raw)
        .map_err(|e| WireError::Protocol(format!("invalid DataRow: {e}")))?
    {
        Some(Message::DataRow(body)) => PgRow::from_body(Arc::clone(columns), &body),
        _ => Err(WireError::Protocol("failed to parse DataRow frame".into())),
    }
}

fn push_framed(buf: &mut BytesMut, tag: u8, body: &[u8]) {
    buf.put_u8(tag);
    buf.put_i32((body.len() + 4) as i32);
    buf.put_slice(body);
}

fn push_cstr(buf: &mut BytesMut, text: &str) {
    buf.put_slice(text.as_bytes());
    buf.put_u8(0);
}

fn push_proxy_close(buf: &mut BytesMut, target: u8) {
    let mut body = BytesMut::with_capacity(2 + PROXY_STMT_NAME.len());
    body.put_u8(target);
    push_cstr(&mut body, PROXY_STMT_NAME);
    push_framed(buf, b'C', &body);
}

/// Append Extended Query `Parse`+`Bind`+`Execute`+`Close(P)`+`Close(S)` using dedicated `"_pgdorm_cov_p"`.
pub(crate) fn push_proxy_control_stmt(buf: &mut BytesMut, sql: &str) {
    push_proxy_query_stmt(buf, sql, &[], &[], &[], false, false);
}

/// Append a parameterized Extended Query pipeline step using dedicated `"_pgdorm_cov_p"`.
pub(crate) fn push_proxy_query_stmt(
    buf: &mut BytesMut,
    sql: &str,
    param_oids: &[u32],
    param_formats: &[i16],
    param_values: &[Option<Vec<u8>>],
    describe_portal: bool,
    binary_result: bool,
) {
    let mut parse_body =
        BytesMut::with_capacity(PROXY_STMT_NAME.len() + sql.len() + 8 + param_oids.len() * 4);
    push_cstr(&mut parse_body, PROXY_STMT_NAME);
    push_cstr(&mut parse_body, sql);
    parse_body.put_i16(param_oids.len() as i16);
    for &oid in param_oids {
        parse_body.put_i32(oid as i32);
    }
    push_framed(buf, b'P', &parse_body);

    let mut bind_body = BytesMut::with_capacity(64 + param_values.len() * 16);
    push_cstr(&mut bind_body, PROXY_STMT_NAME);
    push_cstr(&mut bind_body, PROXY_STMT_NAME);
    bind_body.put_i16(param_formats.len() as i16);
    for &fmt in param_formats {
        bind_body.put_i16(fmt);
    }
    bind_body.put_i16(param_values.len() as i16);
    for val in param_values {
        match val {
            Some(raw) => {
                bind_body.put_i32(raw.len() as i32);
                bind_body.put_slice(raw);
            }
            None => bind_body.put_i32(-1),
        }
    }
    if binary_result {
        bind_body.put_i16(1);
        bind_body.put_i16(1);
    } else {
        bind_body.put_i16(0);
    }
    push_framed(buf, b'B', &bind_body);

    if describe_portal {
        let mut desc = BytesMut::with_capacity(2 + PROXY_STMT_NAME.len());
        desc.put_u8(b'P');
        push_cstr(&mut desc, PROXY_STMT_NAME);
        push_framed(buf, b'D', &desc);
    }

    let mut exec_body = BytesMut::with_capacity(5 + PROXY_STMT_NAME.len());
    push_cstr(&mut exec_body, PROXY_STMT_NAME);
    exec_body.put_i32(0);
    push_framed(buf, b'E', &exec_body);

    push_proxy_close(buf, b'P');
    push_proxy_close(buf, b'S');
}

pub(crate) fn push_sync(buf: &mut BytesMut) {
    push_framed(buf, b'S', &[]);
}

/// Rewrite an upstream PostgreSQL DSN to point at `listen_host:listen_port` with `sslmode=disable`.
pub(crate) fn rewrite_proxy_dsn(
    upstream_dsn: &str,
    listen_host: &str,
    listen_port: u16,
) -> Result<String, WireError> {
    let (scheme, rest) = if let Some(r) = upstream_dsn.strip_prefix("postgresql://") {
        ("postgresql://", r)
    } else if let Some(r) = upstream_dsn.strip_prefix("postgres://") {
        ("postgres://", r)
    } else {
        return Err(WireError::InvalidDsn(
            "DSN must start with postgresql:// or postgres://".into(),
        ));
    };
    let (creds_and_host, db_and_query) = rest
        .split_once('/')
        .ok_or_else(|| WireError::InvalidDsn("DSN missing /database".into()))?;
    let (db_raw, query_opt) = match db_and_query.split_once('?') {
        Some((d, q)) => (d, Some(q)),
        None => (db_and_query, None),
    };
    let creds = creds_and_host
        .rsplit_once('@')
        .map(|(c, _)| c)
        .ok_or_else(|| WireError::InvalidDsn("DSN missing user@host".into()))?;

    let host_fmt = if listen_host.contains(':') && !listen_host.starts_with('[') {
        format!("[{listen_host}]")
    } else {
        listen_host.to_owned()
    };

    let mut kept_params: Vec<&str> = Vec::new();
    if let Some(q) = query_opt {
        for pair in q.split('&') {
            if pair.is_empty() {
                continue;
            }
            let key = pair.split_once('=').map_or(pair, |(k, _)| k);
            if matches!(
                key,
                "sslmode"
                    | "sslnegotiation"
                    | "sslrootcert"
                    | "sslcert"
                    | "sslkey"
                    | "channel_binding"
                    | "host"
                    | "port"
            ) {
                continue;
            }
            kept_params.push(pair);
        }
    }
    kept_params.push("sslmode=disable");
    let query_str = kept_params.join("&");
    Ok(format!(
        "{scheme}{creds}@{host_fmt}:{listen_port}/{db_raw}?{query_str}"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rewrite_proxy_dsn_rewrites_host_port_and_strips_tls_params() {
        let out = rewrite_proxy_dsn(
            "postgresql://u:p@db.example.com:6432/app?sslmode=require&sslnegotiation=direct&channel_binding=require&application_name=svc&options=-c%20x=1",
            "127.0.0.1",
            15432,
        )
        .unwrap();
        assert_eq!(
            out,
            "postgresql://u:p@127.0.0.1:15432/app?application_name=svc&options=-c%20x=1&sslmode=disable"
        );
        let ipv6 = rewrite_proxy_dsn("postgres://u@host/db", "::1", 5555).unwrap();
        assert_eq!(ipv6, "postgres://u@[::1]:5555/db?sslmode=disable");
        assert!(rewrite_proxy_dsn("mysql://u@h/db", "127.0.0.1", 1).is_err());
        assert!(rewrite_proxy_dsn("postgresql://u@h", "127.0.0.1", 1).is_err());
        assert!(rewrite_proxy_dsn("postgresql://h/db", "127.0.0.1", 1).is_err());
    }

    #[test]
    fn strip_scram_plus_removes_channel_binding_when_plain_scram_present() {
        let mut payload = Vec::new();
        payload.extend_from_slice(&10i32.to_be_bytes());
        payload.extend_from_slice(b"SCRAM-SHA-256-PLUS\0SCRAM-SHA-256\0\0");
        let stripped = strip_scram_plus_from_auth_sasl(&RawFrame::new(b'R', payload));
        let mut expected = Vec::new();
        expected.extend_from_slice(&10i32.to_be_bytes());
        expected.extend_from_slice(b"SCRAM-SHA-256\0\0");
        assert_eq!(stripped.payload, expected);

        let md5 = RawFrame::new(b'R', 5i32.to_be_bytes().to_vec());
        assert_eq!(strip_scram_plus_from_auth_sasl(&md5), md5);
    }

    #[test]
    fn parses_error_summary_and_param_status() {
        let err_payload = b"SERROR\0C42601\0Mbad sql\0\0";
        assert_eq!(
            parse_error_summary(err_payload),
            "PostgreSQL error [42601]: bad sql"
        );
        assert_eq!(
            parse_param_status(b"server_version\x0019.0\x00"),
            Some(("server_version".into(), "19.0".into()))
        );
    }

    #[test]
    fn rejects_malformed_frames_and_parsers() {
        assert!(parse_cstr(b"no-nul", &mut 0).is_err());
        assert!(parse_parse_msg(b"s\x00SELECT 1\x00\xff\xff").is_err());
        assert!(parse_bind_msg(b"p\x00s\x00\xff\xff").is_err());
        assert!(parse_bind_msg(b"p\x00s\x00\x00\x00\xff\xff").is_err());
        assert!(parse_bind_msg(b"p\x00s\x00\x00\x00\x00\x01\x00\x00\x00\x05ab").is_err());
        assert!(parse_describe_or_close(b"").is_err());
        assert!(parse_param_description(b"\xff\xff").is_err());
        assert!(parse_row_description_cols(b"\xff\xff").is_err());

        // Single-element broadcast format code + NULL param in Bind
        let mut bind_payload = Vec::new();
        bind_payload.extend_from_slice(b"p\x00s\x00");
        bind_payload.extend_from_slice(&1i16.to_be_bytes());
        bind_payload.extend_from_slice(&1i16.to_be_bytes());
        bind_payload.extend_from_slice(&2i16.to_be_bytes());
        bind_payload.extend_from_slice(&(-1i32).to_be_bytes());
        bind_payload.extend_from_slice(&1i32.to_be_bytes());
        bind_payload.push(42);
        let parsed = parse_bind_msg(&bind_payload).unwrap();
        assert_eq!(parsed.params.len(), 2);
        assert_eq!(parsed.params[0].format, 1);
        assert!(parsed.params[0].bytes.is_none());
        assert_eq!(parsed.params[1].bytes.as_deref(), Some(&[42u8][..]));
    }

    #[test]
    fn detects_startup_search_path_parameter_and_options() {
        let mut raw = Vec::new();
        raw.extend_from_slice(&0i32.to_be_bytes());
        raw.extend_from_slice(&PROTOCOL_V3_CODE.to_be_bytes());
        raw.extend_from_slice(b"user\0pg\0database\0db\0options\0-c search_path=s1\0\0");
        assert!(startup_sets_search_path(&raw));

        let mut direct = Vec::new();
        direct.extend_from_slice(&0i32.to_be_bytes());
        direct.extend_from_slice(&PROTOCOL_V3_CODE.to_be_bytes());
        direct.extend_from_slice(b"user\0pg\0search_path\0custom\0\0");
        assert!(startup_sets_search_path(&direct));

        let mut plain = Vec::new();
        plain.extend_from_slice(&0i32.to_be_bytes());
        plain.extend_from_slice(&PROTOCOL_V3_CODE.to_be_bytes());
        plain.extend_from_slice(b"user\0pg\0database\0db\0\0");
        assert!(!startup_sets_search_path(&plain));
    }
}
