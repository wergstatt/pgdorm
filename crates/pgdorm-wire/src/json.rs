//! Zero-hydration PostgreSQL binary wire -> UTF-8 JSON serializer.
//!
//! Encodes `QueryResult` rows straight from compact binary `DataRow` slices into a single
//! contiguous UTF-8 JSON buffer (`Vec<u8>`) without allocating Python row objects, dicts, or
//! intermediate `serde_json::Value` trees.

use std::fmt::Write as _;

use pgdorm_ir::types::oid;
use pgdorm_ir::value::PG_EPOCH_UNIX_SECS;
use pgdorm_ir::{PgRange, Value};
use uuid::Uuid;

use crate::codec::decode_value;
use crate::error::WireError;
use crate::row::{PgRow, QueryResult};

const BASE64_TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/// Convert PostgreSQL microseconds since `2000-01-01T00:00:00Z` into UTC civil components:
/// `(year, month, day, hour, minute, second, microsecond)`.
///
/// Uses Howard Hinnant's civil-from-days algorithm (exact across the proleptic Gregorian
/// calendar) and rejects PG `+/-infinity` (`i64::MAX` / `i64::MIN`).
pub fn civil_from_pg_micros(pg_micros: i64) -> Option<(i32, u8, u8, u8, u8, u8, u32)> {
    if pg_micros == i64::MAX || pg_micros == i64::MIN {
        return None;
    }
    let unix_micros = pg_micros.checked_add(PG_EPOCH_UNIX_SECS * 1_000_000)?;
    let total_secs = unix_micros.div_euclid(1_000_000);
    let micros = unix_micros.rem_euclid(1_000_000) as u32;
    let days = total_secs.div_euclid(86_400);
    let secs_of_day = total_secs.rem_euclid(86_400) as u32;

    let hour = (secs_of_day / 3_600) as u8;
    let minute = ((secs_of_day % 3_600) / 60) as u8;
    let second = (secs_of_day % 60) as u8;

    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = (z - era * 146_097) as u32;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let mut year = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u8;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u8;
    if month <= 2 {
        year += 1;
    }
    let year_i32 = i32::try_from(year).ok()?;
    Some((year_i32, month, day, hour, minute, second, micros))
}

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
        match row.raw_col(i)? {
            None => out.extend_from_slice(b"null"),
            Some((slice, pg_oid)) => {
                if row.columns()[i].format == 0 {
                    let s = std::str::from_utf8(slice)
                        .map_err(|e| WireError::Codec(format!("invalid UTF-8 text: {e}")))?;
                    write_json_str(s, out);
                } else {
                    write_raw_pg_value(slice, pg_oid, out)?;
                }
            }
        }
    }
    out.push(b'}');
    Ok(())
}

fn write_raw_pg_value(slice: &[u8], pg_oid: u32, out: &mut Vec<u8>) -> Result<(), WireError> {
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
        oid::INT8 => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid int8 length".into()))?;
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(i64::from_be_bytes(arr)).as_bytes());
        }
        oid::FLOAT8 => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid float8 length".into()))?;
            write_json_f64(f64::from_be_bytes(arr), out);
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
        oid::TIMESTAMPTZ => {
            let arr: [u8; 8] = slice
                .try_into()
                .map_err(|_| WireError::Codec("invalid timestamptz length".into()))?;
            write_json_timestamptz(i64::from_be_bytes(arr), out)?;
        }
        oid::BYTEA => {
            write_json_base64(slice, out);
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
        Value::Int2(v) => {
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(*v).as_bytes());
        }
        Value::Int4(v) => {
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(*v).as_bytes());
        }
        Value::Int8(v) => {
            let mut buf = itoa::Buffer::new();
            out.extend_from_slice(buf.format(*v).as_bytes());
        }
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
        Value::DateDays(d) => {
            let pg_us = i64::from(*d) * 86_400 * 1_000_000;
            if let Some((y, mo, da, ..)) = civil_from_pg_micros(pg_us) {
                let _ = write!(ByteWriter(out), "\"{y:04}-{mo:02}-{da:02}\"");
            } else {
                write_json_str("infinity", out);
            }
        }
        Value::TimeMicros(us) => {
            let secs = us.div_euclid(1_000_000);
            let rem = us.rem_euclid(1_000_000);
            let h = secs / 3_600;
            let m = (secs % 3_600) / 60;
            let s = secs % 60;
            let _ = write!(ByteWriter(out), "\"{h:02}:{m:02}:{s:02}.{rem:06}\"");
        }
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
            let arr: [u8; 16] = addr.try_into().unwrap();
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

fn write_json_timestamptz(pg_micros: i64, out: &mut Vec<u8>) -> Result<(), WireError> {
    let (year, month, day, hour, minute, second, micros) = civil_from_pg_micros(pg_micros)
        .ok_or_else(|| {
            WireError::Codec(
                "PostgreSQL TIMESTAMPTZ 'infinity'/'-infinity' cannot be represented as ISO-8601"
                    .into(),
            )
        })?;
    out.push(b'"');
    if micros == 0 {
        let _ = write!(
            ByteWriter(out),
            "{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z"
        );
    } else {
        let _ = write!(
            ByteWriter(out),
            "{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}.{micros:06}Z"
        );
    }
    out.push(b'"');
    Ok(())
}

fn write_json_f64(v: f64, out: &mut Vec<u8>) {
    if v.is_finite() {
        let mut buf = ryu::Buffer::new();
        out.extend_from_slice(buf.format_finite(v).as_bytes());
    } else {
        out.extend_from_slice(b"null");
    }
}

fn write_json_str(s: &str, out: &mut Vec<u8>) {
    out.push(b'"');
    let bytes = s.as_bytes();
    let mut start = 0;
    for (i, &b) in bytes.iter().enumerate() {
        let esc: Option<&[u8]> = match b {
            b'"' => Some(b"\\\""),
            b'\\' => Some(b"\\\\"),
            b'\x08' => Some(b"\\b"),
            b'\x0c' => Some(b"\\f"),
            b'\n' => Some(b"\\n"),
            b'\r' => Some(b"\\r"),
            b'\t' => Some(b"\\t"),
            0..=0x1f => None,
            _ => continue,
        };
        if start < i {
            out.extend_from_slice(&bytes[start..i]);
        }
        if let Some(seq) = esc {
            out.extend_from_slice(seq);
        } else {
            let _ = write!(ByteWriter(out), "\\u{b:04x}");
        }
        start = i + 1;
    }
    if start < bytes.len() {
        out.extend_from_slice(&bytes[start..]);
    }
    out.push(b'"');
}

fn write_json_base64(bytes: &[u8], out: &mut Vec<u8>) {
    out.push(b'"');
    let (chunks, rem) = bytes.as_chunks::<3>();
    for chunk in chunks {
        let n = ((chunk[0] as u32) << 16) | ((chunk[1] as u32) << 8) | (chunk[2] as u32);
        out.push(BASE64_TABLE[((n >> 18) & 0x3f) as usize]);
        out.push(BASE64_TABLE[((n >> 12) & 0x3f) as usize]);
        out.push(BASE64_TABLE[((n >> 6) & 0x3f) as usize]);
        out.push(BASE64_TABLE[(n & 0x3f) as usize]);
    }
    match rem {
        [a] => {
            let n = (*a as u32) << 16;
            out.push(BASE64_TABLE[((n >> 18) & 0x3f) as usize]);
            out.push(BASE64_TABLE[((n >> 12) & 0x3f) as usize]);
            out.extend_from_slice(b"==");
        }
        [a, b] => {
            let n = ((*a as u32) << 16) | ((*b as u32) << 8);
            out.push(BASE64_TABLE[((n >> 18) & 0x3f) as usize]);
            out.push(BASE64_TABLE[((n >> 12) & 0x3f) as usize]);
            out.push(BASE64_TABLE[((n >> 6) & 0x3f) as usize]);
            out.push(b'=');
        }
        _ => {}
    }
    out.push(b'"');
}

struct ByteWriter<'a>(&'a mut Vec<u8>);

impl std::fmt::Write for ByteWriter<'_> {
    fn write_str(&mut self, s: &str) -> std::fmt::Result {
        self.0.extend_from_slice(s.as_bytes());
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use pgdorm_ir::PgNumeric;
    use pgdorm_ir::{PgType, RangeSubType};

    #[test]
    fn civil_date_matches_known_utc_timestamps() {
        // 2000-01-01T00:00:00Z (PG epoch)
        assert_eq!(civil_from_pg_micros(0), Some((2000, 1, 1, 0, 0, 0, 0)));
        // 1970-01-01T00:00:00Z (Unix epoch)
        assert_eq!(
            civil_from_pg_micros(-PG_EPOCH_UNIX_SECS * 1_000_000),
            Some((1970, 1, 1, 0, 0, 0, 0))
        );
        // 2026-06-01T12:34:56.789012Z
        let secs_2026_06_01 = 1_780_317_296_i64 - PG_EPOCH_UNIX_SECS;
        assert_eq!(
            civil_from_pg_micros(secs_2026_06_01 * 1_000_000 + 789_012),
            Some((2026, 6, 1, 12, 34, 56, 789_012))
        );
        // Leap day 2024-02-29T23:59:59Z
        let leap_secs = 1_709_251_199_i64 - PG_EPOCH_UNIX_SECS;
        assert_eq!(
            civil_from_pg_micros(leap_secs * 1_000_000),
            Some((2024, 2, 29, 23, 59, 59, 0))
        );
        assert_eq!(civil_from_pg_micros(i64::MAX), None);
    }

    #[test]
    fn json_escapes_strings_and_formats_values() {
        let mut out = Vec::new();
        write_json_str("hi \"quote\" \\\n\t\x01", &mut out);
        assert_eq!(
            std::str::from_utf8(&out).unwrap(),
            "\"hi \\\"quote\\\" \\\\\\n\\t\\u0001\""
        );

        let mut num_out = Vec::new();
        write_json_value(
            &Value::Numeric("150.00".parse::<PgNumeric>().unwrap()),
            &mut num_out,
        )
        .unwrap();
        assert_eq!(std::str::from_utf8(&num_out).unwrap(), "\"150.00\"");

        let mut arr_out = Vec::new();
        write_json_value(
            &Value::Array(
                PgType::Int4,
                vec![Value::Int4(1), Value::Null, Value::Int4(3)],
            ),
            &mut arr_out,
        )
        .unwrap();
        assert_eq!(std::str::from_utf8(&arr_out).unwrap(), "[1,null,3]");

        let mut rng_out = Vec::new();
        write_json_value(
            &Value::Range(
                RangeSubType::Int4,
                PgRange {
                    empty: false,
                    lower: Some(Box::new(Value::Int4(10))),
                    upper: Some(Box::new(Value::Int4(20))),
                    lower_inc: true,
                    upper_inc: false,
                },
            ),
            &mut rng_out,
        )
        .unwrap();
        assert_eq!(
            std::str::from_utf8(&rng_out).unwrap(),
            "{\"lower\":10,\"upper\":20,\"lower_inc\":true,\"upper_inc\":false,\"empty\":false}"
        );

        let mut float_out = Vec::new();
        write_json_f64(3.25, &mut float_out);
        assert_eq!(std::str::from_utf8(&float_out).unwrap(), "3.25");
        float_out.clear();
        write_json_f64(f64::NAN, &mut float_out);
        assert_eq!(std::str::from_utf8(&float_out).unwrap(), "null");
        float_out.clear();
        write_json_f64(f64::INFINITY, &mut float_out);
        assert_eq!(std::str::from_utf8(&float_out).unwrap(), "null");
    }
}
