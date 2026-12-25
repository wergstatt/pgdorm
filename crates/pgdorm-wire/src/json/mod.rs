//! Zero-hydration PostgreSQL binary wire -> UTF-8 JSON serializer.
//!
//! Encodes `QueryResult` rows straight from compact binary `DataRow` slices into a single
//! contiguous UTF-8 JSON buffer (`Vec<u8>`) without allocating Python row objects, dicts, or
//! intermediate `serde_json::Value` trees.

pub mod nested;
pub(crate) mod numeric;
pub mod scalars;

use std::fmt::Write as _;

use pgdorm_ir::types::oid;
use pgdorm_ir::{format_inet_addr, PgRange, Value};
use uuid::Uuid;

use crate::codec::{decode_value, is_array_oid};
use crate::error::WireError;
use crate::row::{PgRow, QueryResult};

pub use nested::parse_json_array_elements;
pub use pgdorm_ir::civil_from_pg_micros;
#[cfg(test)]
use scalars::write_json_timestamptz;
use scalars::{
    write_json_base64, write_json_date, write_json_f64, write_json_time, write_json_timestamp,
};
pub use scalars::{write_json_str, write_pg_numeric_ascii, write_pg_numeric_buf};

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

pub fn write_cell_json(row: &PgRow, col_idx: usize, out: &mut Vec<u8>) -> Result<(), WireError> {
    match row.raw_col_with_format(col_idx)? {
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
    Ok(())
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

struct KeyPrefixes {
    buf: Vec<u8>,
    ranges: Vec<(usize, usize)>,
}

fn precompute_key_prefixes(res: &QueryResult) -> KeyPrefixes {
    let total_est = res.columns.iter().map(|c| c.name.len() + 4).sum();
    let mut buf = Vec::with_capacity(total_est);
    let mut ranges = Vec::with_capacity(res.columns.len());
    for (i, col) in res.columns.iter().enumerate() {
        let start = buf.len();
        if i > 0 {
            buf.push(b',');
        }
        write_json_str(&col.name, &mut buf);
        buf.push(b':');
        ranges.push((start, buf.len()));
    }
    KeyPrefixes { buf, ranges }
}

fn write_row_object(
    row: &PgRow,
    key_prefixes: &KeyPrefixes,
    out: &mut Vec<u8>,
) -> Result<(), WireError> {
    out.push(b'{');
    for (i, &(start, end)) in key_prefixes.ranges.iter().enumerate() {
        out.extend_from_slice(&key_prefixes.buf[start..end]);
        write_cell_json(row, i, out)?;
    }
    out.push(b'}');
    Ok(())
}

#[inline]
fn write_json_uuid(u: Uuid, out: &mut Vec<u8>) {
    let mut hex = [0u8; 36];
    let s = u.hyphenated().encode_lower(&mut hex);
    out.push(b'"');
    out.extend_from_slice(s.as_bytes());
    out.push(b'"');
}

#[inline]
fn write_json_lsn(v: u64, out: &mut Vec<u8>) {
    out.push(b'"');
    let _ = write!(ByteWriter(out), "{:X}/{:X}", (v >> 32) as u32, v as u32);
    out.push(b'"');
}

#[inline]
fn write_json_tid(block: u32, offset: u16, out: &mut Vec<u8>) {
    out.push(b'"');
    let _ = write!(ByteWriter(out), "({block},{offset})");
    out.push(b'"');
}

fn fixed_slice<const N: usize>(slice: &[u8], label: &str) -> Result<[u8; N], WireError> {
    slice
        .try_into()
        .map_err(|_| WireError::Codec(format!("invalid {label} length")))
}

#[inline]
fn write_itoa<I: itoa::Integer>(val: I, out: &mut Vec<u8>) {
    let mut ibuf = itoa::Buffer::new();
    out.extend_from_slice(ibuf.format(val).as_bytes());
}

fn write_raw_int_or_float(slice: &[u8], pg_oid: u32, out: &mut Vec<u8>) -> Result<bool, WireError> {
    match pg_oid {
        oid::BOOL => {
            let [b] = fixed_slice::<1>(slice, "bool")?;
            out.extend_from_slice(if b != 0 { b"true" } else { b"false" });
        }
        2278 /* VOID */ => out.extend_from_slice(b"null"),
        oid::INT2 => write_itoa(i16::from_be_bytes(fixed_slice(slice, "int2")?), out),
        oid::INT4 => write_itoa(i32::from_be_bytes(fixed_slice(slice, "int4")?), out),
        oid::OID | oid::XID | oid::CID => {
            write_itoa(u32::from_be_bytes(fixed_slice(slice, "oid/xid")?), out);
        }
        oid::OID8 | oid::XID8 => {
            write_itoa(u64::from_be_bytes(fixed_slice(slice, "oid8/xid8")?), out);
        }
        oid::INT8 => write_itoa(i64::from_be_bytes(fixed_slice(slice, "int8")?), out),
        oid::FLOAT4 => write_json_f64(f64::from(f32::from_be_bytes(fixed_slice(slice, "float4")?)), out),
        oid::FLOAT8 => write_json_f64(f64::from_be_bytes(fixed_slice(slice, "float8")?), out),
        _ => return Ok(false),
    }
    Ok(true)
}

fn write_raw_1d_array_json(bytes: &[u8], out: &mut Vec<u8>) -> Result<bool, WireError> {
    if bytes.len() < 12 {
        return Err(WireError::Codec("array header truncated".into()));
    }
    let ndim = i32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
    if ndim == 0 {
        out.extend_from_slice(b"[]");
        return Ok(true);
    }
    if ndim != 1 {
        return Ok(false);
    }
    if bytes.len() < 20 {
        return Err(WireError::Codec("array dim header truncated".into()));
    }
    let elem_oid = u32::from_be_bytes([bytes[8], bytes[9], bytes[10], bytes[11]]);
    let dim_len = i32::from_be_bytes([bytes[12], bytes[13], bytes[14], bytes[15]]);
    let count = usize::try_from(dim_len)
        .map_err(|_| WireError::Codec(format!("negative array dimension length: {dim_len}")))?;
    let remaining = bytes.len() - 20;
    if count.checked_mul(4).is_none_or(|min_b| min_b > remaining) {
        return Err(WireError::Codec(format!(
            "array element count {count} exceeds remaining {remaining} bytes"
        )));
    }
    out.push(b'[');
    let mut pos = 20usize;
    for i in 0..count {
        if i > 0 {
            out.push(b',');
        }
        let hdr_end = pos
            .checked_add(4)
            .filter(|&e| e <= bytes.len())
            .ok_or_else(|| WireError::Codec("array element length truncated".into()))?;
        let elen = i32::from_be_bytes([bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]]);
        pos = hdr_end;
        if elen < 0 {
            out.extend_from_slice(b"null");
            continue;
        }
        let end = pos
            .checked_add(elen as usize)
            .filter(|&e| e <= bytes.len())
            .ok_or_else(|| WireError::Codec("array element data truncated".into()))?;
        write_raw_pg_value(&bytes[pos..end], elem_oid, out)?;
        pos = end;
    }
    out.push(b']');
    Ok(true)
}

pub fn write_raw_pg_value(slice: &[u8], pg_oid: u32, out: &mut Vec<u8>) -> Result<(), WireError> {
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
                let mut utf8 = [0u8; 4];
                write_json_str((slice[0] as char).encode_utf8(&mut utf8), out);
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
            write_json_uuid(Uuid::from_bytes(arr), out);
        }
        oid::NUMERIC => {
            out.push(b'"');
            write_pg_numeric_ascii(slice, out)?;
            out.push(b'"');
        }
        oid::DATE => write_json_date(i32::from_be_bytes(fixed_slice(slice, "date")?), out),
        oid::TIME => write_json_time(i64::from_be_bytes(fixed_slice(slice, "time")?), out)?,
        oid::TIMESTAMP | oid::TIMESTAMPTZ => {
            write_json_timestamp(
                i64::from_be_bytes(fixed_slice(slice, "timestamp")?),
                pg_oid == oid::TIMESTAMPTZ,
                out,
            )?;
        }
        oid::BYTEA => write_json_base64(slice, out),
        oid::PG_LSN => write_json_lsn(u64::from_be_bytes(fixed_slice(slice, "pg_lsn")?), out),
        oid::TID => {
            let raw = fixed_slice::<6>(slice, "tid")?;
            let b = u32::from_be_bytes([raw[0], raw[1], raw[2], raw[3]]);
            let o = u16::from_be_bytes([raw[4], raw[5]]);
            write_json_tid(b, o, out);
        }
        id if is_array_oid(id) => {
            if !write_raw_1d_array_json(slice, out)? {
                let val = decode_value(slice, pg_oid)?;
                write_json_value(&val, out)?;
            }
        }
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
        Value::Uuid(u) => write_json_uuid(*u, out),
        Value::DateDays(d) => write_json_date(*d, out),
        Value::TimeMicros(us) => write_json_time(*us, out)?,
        Value::TimestampMicros(us) => write_json_timestamp(*us, false, out)?,
        Value::TimestamptzMicros(us) => write_json_timestamp(*us, true, out)?,
        Value::Interval {
            micros,
            days,
            months,
        } => {
            if (*months, *days, *micros) == (i32::MAX, i32::MAX, i64::MAX) {
                out.extend_from_slice(b"\"infinity\"");
            } else if (*months, *days, *micros) == (i32::MIN, i32::MIN, i64::MIN) {
                out.extend_from_slice(b"\"-infinity\"");
            } else {
                let _ = write!(
                    ByteWriter(out),
                    "{{\"months\":{months},\"days\":{days},\"microseconds\":{micros}}}"
                );
            }
        }
        Value::Numeric(d) => {
            out.push(b'"');
            let _ = write!(ByteWriter(out), "{d}");
            out.push(b'"');
        }
        Value::Json(s) | Value::Jsonb(s) => out.extend_from_slice(s.as_bytes()),
        Value::Inet { family, bits, addr } | Value::Cidr { family, bits, addr } => {
            let is_cidr = matches!(val, Value::Cidr { .. });
            let ip_str = format_inet_addr(*family, *bits, addr, is_cidr).unwrap_or_default();
            write_json_str(&ip_str, out);
        }
        Value::Range(_, range) => write_json_range(range, out)?,
        Value::Xid(v) => {
            out.extend_from_slice(itoa::Buffer::new().format(*v).as_bytes());
        }
        Value::Oid8(v) | Value::Xid8(v) => {
            out.extend_from_slice(itoa::Buffer::new().format(*v).as_bytes());
        }
        Value::PgLsn(v) => write_json_lsn(*v, out),
        Value::Tid(b, o) => write_json_tid(*b, *o, out),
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
