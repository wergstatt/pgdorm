//! Silent same-connection shadow probe execution over dedicated `"_pgdorm_cov_p"`.

use bytes::BytesMut;
use pgdorm_compiler::{CompiledQuery, CoverageProbe};
use pgdorm_ir::{types::oid, PgType, Value};
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};

use crate::cov_proxy::catalog::{read_silent_results, recover_savepoint_on_stream};
use crate::cov_proxy::frame::{
    push_proxy_control_stmt, push_proxy_query_stmt, push_sync, BoundRawParam,
};
use pgdorm_wire::codec::encode_value;
use pgdorm_wire::conn::probe::{decode_probe_result, WireProbeOutcome};
use pgdorm_wire::error::WireError;

const COV_SAVEPOINT: &str = "SAVEPOINT _pgdorm_cov";
const COV_RELEASE: &str = "RELEASE SAVEPOINT _pgdorm_cov";

/// Execute a single silent control statement (`BEGIN`, `COMMIT`, `ROLLBACK`, etc.) using `"_pgdorm_cov_p"`.
pub(crate) async fn exec_silent_control<S, C>(
    backend: &mut S,
    client: &mut C,
    tx_status: &mut u8,
    sql: &str,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncWrite + Unpin,
{
    let mut buf = BytesMut::with_capacity(128);
    push_proxy_control_stmt(&mut buf, sql);
    push_sync(&mut buf);
    backend.write_all(&buf).await?;
    backend.flush().await?;
    let (_, err_msg) = read_silent_results(backend, client, tx_status).await?;
    if let Some(msg) = err_msg {
        return Err(WireError::Protocol(format!(
            "proxy control `{sql}` failed: {msg}"
        )));
    }
    Ok(())
}

/// Execute `probe` inside an active transaction (`*tx_status == b'T'`) wrapped in `SAVEPOINT _pgdorm_cov`.
///
/// Any PostgreSQL error raised by the shadow probe is automatically rolled back to `_pgdorm_cov`
/// and reported as `WireProbeOutcome::Error(...)` without affecting the client's transaction.
pub(crate) async fn run_shadow_probe<S, C>(
    backend: &mut S,
    client: &mut C,
    tx_status: &mut u8,
    probe: &CoverageProbe,
    client_params: &[BoundRawParam],
    client_param_oids: &[u32],
) -> Result<WireProbeOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncWrite + Unpin,
{
    if *tx_status != b'T' {
        return Ok(WireProbeOutcome::Skipped);
    }
    let Some(probe_query) = probe.probe_query.as_ref() else {
        return Ok(WireProbeOutcome::Skipped);
    };
    let encoded = match encode_probe_params(probe_query, client_params, client_param_oids) {
        Ok(enc) => enc,
        Err(err) => return Ok(WireProbeOutcome::Error(err.to_string())),
    };

    let mut buf = BytesMut::with_capacity(512 + probe_query.sql.len());
    push_proxy_control_stmt(&mut buf, COV_SAVEPOINT);
    push_proxy_query_stmt(
        &mut buf,
        &probe_query.sql,
        &encoded.oids,
        &encoded.formats,
        &encoded.values,
        true,
        true,
    );
    push_proxy_control_stmt(&mut buf, COV_RELEASE);
    push_sync(&mut buf);

    backend.write_all(&buf).await?;
    backend.flush().await?;

    let (results, err_msg) = read_silent_results(backend, client, tx_status).await?;
    if let Some(msg) = err_msg {
        if *tx_status == b'E' {
            recover_savepoint_on_stream(backend, client, tx_status).await?;
        }
        return Ok(WireProbeOutcome::Error(msg));
    }
    match results.get(1) {
        Some(res) => Ok(decode_probe_result(res, probe.needs_attempted_count)
            .unwrap_or_else(|e| WireProbeOutcome::Error(e.to_string()))),
        None => Ok(WireProbeOutcome::Error(
            "coverage probe returned no result".into(),
        )),
    }
}

struct EncodedProbeParams {
    oids: Vec<u32>,
    formats: Vec<i16>,
    values: Vec<Option<Vec<u8>>>,
}

fn parse_slot_index(slot: &str) -> Option<usize> {
    slot.strip_prefix('$')?
        .parse::<usize>()
        .ok()?
        .checked_sub(1)
}

fn encode_probe_params(
    probe_query: &CompiledQuery,
    client_params: &[BoundRawParam],
    client_param_oids: &[u32],
) -> Result<EncodedProbeParams, WireError> {
    let n = probe_query.param_types.len();
    let mut oids = Vec::with_capacity(n);
    let mut formats = Vec::with_capacity(n);
    let mut values = Vec::with_capacity(n);

    for i in 0..n {
        if let Some(slot_name) = probe_query.param_slots.get(i).and_then(Option::as_deref) {
            let idx = parse_slot_index(slot_name).ok_or_else(|| {
                WireError::Protocol(format!("invalid ParamSlot name {slot_name:?}"))
            })?;
            let raw = client_params.get(idx).ok_or_else(|| {
                WireError::Protocol(format!(
                    "ParamSlot {slot_name} out of range for {} client params",
                    client_params.len()
                ))
            })?;
            let oid_val = client_param_oids.get(idx).copied().unwrap_or(0);
            oids.push(oid_val);
            formats.push(raw.format);
            values.push(raw.bytes.clone());
            continue;
        }
        let ty = &probe_query.param_types[i];
        let val = probe_query.params.get(i).unwrap_or(&Value::Null);
        let (oid_val, fmt, raw_bytes) = encode_hoisted_param(ty, val)?;
        oids.push(oid_val);
        formats.push(fmt);
        values.push(raw_bytes);
    }
    Ok(EncodedProbeParams {
        oids,
        formats,
        values,
    })
}

fn encode_hoisted_param(
    ty: &PgType,
    val: &Value,
) -> Result<(u32, i16, Option<Vec<u8>>), WireError> {
    if matches!(val, Value::Null) {
        let fmt = i16::from(!ty.uses_text_param_format());
        return Ok((ty.pg_oid(), fmt, None));
    }
    if matches!(ty, PgType::Unknown) {
        let bytes = match val {
            Value::Text(s) => s.as_bytes().to_vec(),
            other => {
                let mut buf = BytesMut::new();
                encode_value(other, &mut buf)?;
                buf.to_vec()
            }
        };
        return Ok((0, 0, Some(bytes)));
    }
    if matches!(ty, PgType::Array(inner) if matches!(inner.as_ref(), PgType::Unknown)) {
        let Value::Array(_, items) = val else {
            return Err(WireError::Codec(format!(
                "expected Value::Array for Unknown[], got {val:?}"
            )));
        };
        return Ok((0, 0, Some(encode_pg_text_array(items))));
    }
    let fmt = i16::from(!ty.uses_text_param_format());
    let mut buf = BytesMut::new();
    encode_value(val, &mut buf)?;
    Ok((ty.pg_oid(), fmt, Some(buf.to_vec())))
}

/// Encode a `Value::Array(PgType::Unknown, items)` into a PostgreSQL text array literal
/// (`{"a","b",NULL}`) so PostgreSQL infers the target element type cleanly with `oid=0, format=0`.
pub(crate) fn encode_pg_text_array(items: &[Value]) -> Vec<u8> {
    let mut out = String::from("{");
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        match item {
            Value::Null => out.push_str("NULL"),
            Value::Text(s) => push_quoted_array_elem(&mut out, s),
            Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            Value::Int2(n) => push_i64_str(&mut out, i64::from(*n)),
            Value::Int4(n) => push_i64_str(&mut out, i64::from(*n)),
            Value::Int8(n) => push_i64_str(&mut out, *n),
            other => push_quoted_array_elem(&mut out, &format!("{other:?}")),
        }
    }
    out.push('}');
    out.into_bytes()
}

fn push_i64_str(out: &mut String, n: i64) {
    let mut buf = itoa::Buffer::new();
    out.push_str(buf.format(n));
}

fn push_quoted_array_elem(out: &mut String, text: &str) {
    out.push('"');
    for ch in text.chars() {
        if ch == '\\' || ch == '"' {
            out.push('\\');
        }
        out.push(ch);
    }
    out.push('"');
}

/// Decode a client `Bind` parameter into `i64` for dynamic `LIMIT $k` / `OFFSET $k` binding.
pub(crate) fn decode_bound_i64(param: &BoundRawParam, pg_oid: u32) -> Option<i64> {
    let raw = param.bytes.as_deref()?;
    if param.format == 0 {
        return std::str::from_utf8(raw).ok()?.trim().parse::<i64>().ok();
    }
    match (pg_oid, raw.len()) {
        (oid::INT2, 2) | (_, 2) => Some(i64::from(i16::from_be_bytes([raw[0], raw[1]]))),
        (oid::INT4, 4) | (_, 4) => Some(i64::from(i32::from_be_bytes([
            raw[0], raw[1], raw[2], raw[3],
        ]))),
        (oid::INT8, 8) | (_, 8) => Some(i64::from_be_bytes([
            raw[0], raw[1], raw[2], raw[3], raw[4], raw[5], raw[6], raw[7],
        ])),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_pg_text_array_with_escaping_and_nulls() {
        let raw = encode_pg_text_array(&[
            Value::Text("a\"b\\c".into()),
            Value::Null,
            Value::Bool(true),
            Value::Int4(42),
        ]);
        assert_eq!(
            String::from_utf8(raw).unwrap(),
            r#"{"a\"b\\c",NULL,true,42}"#
        );
    }

    #[test]
    fn decodes_bound_i64_text_and_binary() {
        let txt = BoundRawParam {
            format: 0,
            bytes: Some(b" 123 ".to_vec()),
        };
        assert_eq!(decode_bound_i64(&txt, 0), Some(123));
        let b2 = BoundRawParam {
            format: 1,
            bytes: Some(7i16.to_be_bytes().to_vec()),
        };
        assert_eq!(decode_bound_i64(&b2, oid::INT2), Some(7));
        let b4 = BoundRawParam {
            format: 1,
            bytes: Some(99i32.to_be_bytes().to_vec()),
        };
        assert_eq!(decode_bound_i64(&b4, oid::INT4), Some(99));
        let b8 = BoundRawParam {
            format: 1,
            bytes: Some(5000i64.to_be_bytes().to_vec()),
        };
        assert_eq!(decode_bound_i64(&b8, oid::INT8), Some(5000));
        let null_p = BoundRawParam {
            format: 1,
            bytes: None,
        };
        assert_eq!(decode_bound_i64(&null_p, oid::INT8), None);
    }
}
