//! Zero-hydration PostgreSQL binary wire -> UTF-8 JSON serializer.
//!
//! Encodes `QueryResult` rows straight from compact binary `DataRow` slices into a single
//! contiguous UTF-8 JSON buffer (`Vec<u8>`) without allocating Python row objects, dicts, or
//! intermediate `serde_json::Value` trees.

pub mod numeric;
pub mod scalars;

use std::fmt::Write as _;

use pgdorm_ir::types::oid;
use pgdorm_ir::{PgRange, Value};
use uuid::Uuid;

use crate::codec::decode_value;
use crate::error::WireError;
use crate::row::{PgRow, QueryResult};

pub use numeric::{write_pg_numeric_ascii, write_pg_numeric_buf};
pub use scalars::civil_from_pg_micros;
use scalars::{
    write_json_base64, write_json_date, write_json_f64, write_json_str, write_json_time,
    write_json_timestamptz,
};

/// Encode every row of `res` directly into a JSON array `[{...}, ...]`.
pub fn query_result_to_json_array(res: &QueryResult) -> Result<Vec<u8>, WireError> {
    let key_prefixes = precompute_key_prefixes(res);
    let est_row = (res.columns.len() * 24).max(32);
    let mut out = Vec::with_capacity(res.rows.len().saturating_mul(est_row) + 2);
    out.push(b'[');
    for (idx, row) in res.rows.iter().enumerate() {
        if idx > 0 {
            out.push(b',');
        }
        write_row_object(row, &key_prefixes, &mut out)?;
    }
    out.push(b']');
    Ok(out)
}

/// Encode a single-row `QueryResult` directly into a JSON object `{...}`.
pub fn query_result_to_json_object(res: &QueryResult) -> Result<Vec<u8>, WireError> {
    if res.rows.len() != 1 {
        return Err(WireError::Protocol(format!(
            "Expected exactly 1 row for json_one(), got {}",
            res.rows.len()
        )));
    }
    let key_prefixes = precompute_key_prefixes(res);
    let mut out = Vec::with_capacity((res.columns.len() * 24).max(32));
    write_row_object(&res.rows[0], &key_prefixes, &mut out)?;
    Ok(out)
}

fn precompute_key_prefixes(res: &QueryResult) -> Vec<Vec<u8>> {
    res.columns
        .iter()
        .enumerate()
        .map(|(i, col)| {
            let mut key = Vec::with_capacity(col.name.len() + 4);
            if i > 0 {
                key.push(b',');
            }
            write_json_str(&col.name, &mut key);
            key.push(b':');
            key
        })
        .collect()
}

fn write_row_object(
    row: &PgRow,
    key_prefixes: &[Vec<u8>],
    out: &mut Vec<u8>,
) -> Result<(), WireError> {
    out.push(b'{');
    for (i, prefix) in key_prefixes.iter().enumerate() {
        out.extend_from_slice(prefix);
        match row.raw_col_with_format(i)? {
            None => out.extend_from_slice(b"null"),
            Some(col) => {
                if col.format == 0 {
                    let s = std::str::from_utf8(col.bytes)
                        .map_err(|e| WireError::Codec(format!("invalid UTF-8 text: {e}")))?;
                    write_json_str(s, out);
                } else {
                    write_raw_pg_value(col.bytes, col.pg_oid, out)?;
                }
            }
        }
    }
    out.push(b'}');
    Ok(())
}

fn write_raw_int_or_float(slice: &[u8], pg_oid: u32, out: &mut Vec<u8>) -> Result<bool, WireError> {
    match pg_oid {
        oid::BOOL => {
            if slice.len() != 1 {
                return Err(WireError::Codec("invalid bool length".into()));
            }
            out.extend_from_slice(if slice[0] != 0 { b"true" } else { b"false" });
        }
        2278 /* VOID */ => out.extend_from_slice(b"null"),
        oid::INT2 => {
            let arr: [u8; 2] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid int2 length".into()))?;
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(i16::from_be_bytes(arr)).as_bytes());
        }
        oid::INT4 => {
            let arr: [u8; 4] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid int4 length".into()))?;
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(i32::from_be_bytes(arr)).as_bytes());
        }
        26 /* OID */ => {
            let arr: [u8; 4] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid oid length".into()))?;
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(u32::from_be_bytes(arr)).as_bytes());
        }
        oid::INT8 => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid int8 length".into()))?;
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(i64::from_be_bytes(arr)).as_bytes());
        }
        oid::FLOAT4 => {
            let arr: [u8; 4] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid float4 length".into()))?;
            write_json_f64(f64::from(f32::from_be_bytes(arr)), out);
        }
        oid::FLOAT8 => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid float8 length".into()))?;
            write_json_f64(f64::from_be_bytes(arr), out);
        }
        _ => return Ok(false),
    }
    Ok(true)
}

fn write_raw_pg_value(slice: &[u8], pg_oid: u32, out: &mut Vec<u8>) -> Result<(), WireError> {
    if write_raw_int_or_float(slice, pg_oid, out)? {
        return Ok(());
    }
    match pg_oid {
        18 /* "char" */ => {
            if slice.len() != 1 {
                return Err(WireError::Codec("invalid pg_catalog char length".into()));
            }
            if slice[0] == 0 {
                out.extend_from_slice(b"\"\"");
            } else {
                let s = String::from(slice[0] as char);
                write_json_str(&s, out);
            }
        }
        oid::TEXT | 19 /* NAME */ | 1042 /* BPCHAR */ | 1043 /* VARCHAR */ => {
            let s = std::str::from_utf8(slice)
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 text: {e}")))?;
            write_json_str(s, out);
        }
        114 /* JSON */ => {
            let s = std::str::from_utf8(slice)
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 json: {e}")))?;
            out.extend_from_slice(s.as_bytes());
        }
        oid::JSONB => {
            if slice.is_empty() || slice[0] != 1 {
                return Err(WireError::Codec("unsupported JSONB binary version".into()));
            }
            let s = std::str::from_utf8(&slice[1..])
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 jsonb: {e}")))?;
            out.extend_from_slice(s.as_bytes());
        }
        oid::UUID => {
            let arr: [u8; 16] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid uuid length".into()))?;
            let mut hex = [0u8; 36];
            let s = Uuid::from_bytes(arr).hyphenated().encode_lower(&mut hex);
            out.push(b'"');
            out.extend_from_slice(s.as_bytes());
            out.push(b'"');
        }
        oid::NUMERIC => {
            out.push(b'"');
            write_pg_numeric_ascii(slice, out)?;
            out.push(b'"');
        }
        oid::DATE => {
            let arr: [u8; 4] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid date length".into()))?;
            write_json_date(i32::from_be_bytes(arr), out);
        }
        oid::TIME => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid time length".into()))?;
            write_json_time(i64::from_be_bytes(arr), out);
        }
        oid::TIMESTAMP | oid::TIMESTAMPTZ => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid timestamptz length".into()))?;
            write_json_timestamptz(i64::from_be_bytes(arr), out)?;
        }
        oid::BYTEA => write_json_base64(slice, out),
        _ => {
            let val = decode_value(slice, pg_oid)?;
            write_json_value(&val, out)?;
        }
    }
    Ok(())
}

fn write_json_value(val: &Value, out: &mut Vec<u8>) -> Result<(), WireError> {
    match val {
        Value::Null => out.extend_from_slice(b"null"),
        Value::Bool(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        Value::Int2(v) => out.extend_from_slice(itoa::Buffer::new().format(*v).as_bytes()),
        Value::Int4(v) => out.extend_from_slice(itoa::Buffer::new().format(*v).as_bytes()),
        Value::Int8(v) => out.extend_from_slice(itoa::Buffer::new().format(*v).as_bytes()),
        Value::Float4(v) => write_json_f64(f64::from(*v), out),
        Value::Float8(v) => write_json_f64(*v, out),
        Value::Text(s) => write_json_str(s, out),
        Value::Bytea(b) => write_json_base64(b, out),
        Value::Uuid(u) => {
            let mut hex = [0u8; 36];
            let s = u.hyphenated().encode_lower(&mut hex);
            out.push(b'"');
            out.extend_from_slice(s.as_bytes());
            out.push(b'"');
        }
        Value::DateDays(d) => write_json_date(*d, out),
        Value::TimeMicros(us) => write_json_time(*us, out),
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            write_json_timestamptz(*us, out)?;
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            let _ = write!(
                ByteWriter(out),
                "{{\"months\":{months},\"days\":{days},\"microseconds\":{micros}}}"
            );
        }
        Value::Numeric(d) => {
            out.push(b'"');
            let _ = write!(ByteWriter(out), "{d}");
            out.push(b'"');
        }
        Value::Json(s) | Value::Jsonb(s) => out.extend_from_slice(s.as_bytes()),
        Value::Inet { family, bits, addr } => {
            let ip_str = format_inet(*family, *bits, addr);
            write_json_str(&ip_str, out);
        }
        Value::Range(_, range) => write_json_range(range, out)?,
        Value::Array(_, items) | Value::Record(items) => {
            out.push(b'[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                write_json_value(item, out)?;
            }
            out.push(b']');
        }
    }
    Ok(())
}

fn format_inet(family: u8, bits: u8, addr: &[u8]) -> String {
    match (family, addr.len()) {
        (2, 4) => {
            let ip = std::net::Ipv4Addr::new(addr[0], addr[1], addr[2], addr[3]);
            if bits == 32 {
                ip.to_string()
            } else {
                format!("{ip}/{bits}")
            }
        }
        (3, 16) => {
            let Ok(arr) = <[u8; 16]>::try_from(addr) else {
                return String::new();
            };
            let ip = std::net::Ipv6Addr::from(arr);
            if bits == 128 {
                ip.to_string()
            } else {
                format!("{ip}/{bits}")
            }
        }
        _ => String::new(),
    }
}

fn write_json_range(range: &PgRange, out: &mut Vec<u8>) -> Result<(), WireError> {
    out.extend_from_slice(b"{\"lower\":");
    match &range.lower {
        Some(v) => write_json_value(v, out)?,
        None => out.extend_from_slice(b"null"),
    }
    out.extend_from_slice(b",\"upper\":");
    match &range.upper {
        Some(v) => write_json_value(v, out)?,
        None => out.extend_from_slice(b"null"),
    }
    out.extend_from_slice(b",\"lower_inc\":");
    out.extend_from_slice(if range.lower_inc { b"true" } else { b"false" });
    out.extend_from_slice(b",\"upper_inc\":");
    out.extend_from_slice(if range.upper_inc { b"true" } else { b"false" });
    out.extend_from_slice(b",\"empty\":");
    out.extend_from_slice(if range.empty { b"true" } else { b"false" });
    out.push(b'}');
    Ok(())
}

struct ByteWriter<'a>(&'a mut Vec<u8>);

impl std::fmt::Write for ByteWriter<'_> {
    fn write_str(&mut self, s: &str) -> std::fmt::Result {
        self.0.extend_from_slice(s.as_bytes());
        Ok(())
    }
}

#[cfg(test)]
mod tests;
