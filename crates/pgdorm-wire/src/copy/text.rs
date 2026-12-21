//! PostgreSQL `COPY ... FROM STDIN WITH (FORMAT text)` cell formatter for custom/extension types.

use std::fmt::Write as _;

use bytes::{BufMut, BytesMut};
use pgdorm_ir::{format_inet_addr, PgRange, PgType, Value};

use crate::error::WireError;
use crate::json::scalars::{write_json_date, write_json_time, write_json_timestamp};

const HEX_LOWER: &[u8; 16] = b"0123456789abcdef";

fn push_copy_escaped_bytes(bytes: &[u8], out: &mut BytesMut) {
    let mut start = 0usize;
    for (i, &b) in bytes.iter().enumerate() {
        let esc: &[u8] = match b {
            b'\\' => b"\\\\",
            b'\t' => b"\\t",
            b'\n' => b"\\n",
            b'\r' => b"\\r",
            0x08 => b"\\b",
            0x0c => b"\\f",
            0x0b => b"\\v",
            _ => continue,
        };
        if start < i {
            out.put_slice(&bytes[start..i]);
        }
        out.put_slice(esc);
        start = i + 1;
    }
    if start < bytes.len() {
        out.put_slice(&bytes[start..]);
    }
}

fn push_bytea_hex(bytes: &[u8], out: &mut String) {
    out.push_str("\\x");
    for &b in bytes {
        out.push(HEX_LOWER[(b >> 4) as usize] as char);
        out.push(HEX_LOWER[(b & 0x0f) as usize] as char);
    }
}

fn leaf_type(mut ty: &PgType) -> &PgType {
    while let PgType::Array(inner) = ty {
        ty = inner;
    }
    ty
}

fn format_f64_str(v: f64, out: &mut String) {
    if v.is_nan() {
        out.push_str("NaN");
    } else if v.is_infinite() {
        out.push_str(if v.is_sign_negative() {
            "-Infinity"
        } else {
            "Infinity"
        });
    } else {
        let mut buf = ryu::Buffer::new();
        out.push_str(buf.format_finite(v));
    }
}

fn push_unquoted_json_str(raw: &[u8], out: &mut String) {
    let s = std::str::from_utf8(raw).unwrap_or("");
    out.push_str(s.trim_matches('"'));
}

fn format_plain_scalar(val: &Value, out: &mut String) -> Result<(), WireError> {
    match val {
        Value::Bool(b) => out.push(if *b { 't' } else { 'f' }),
        Value::Int2(v) => out.push_str(itoa::Buffer::new().format(*v)),
        Value::Int4(v) => out.push_str(itoa::Buffer::new().format(*v)),
        Value::Int8(v) => out.push_str(itoa::Buffer::new().format(*v)),
        Value::Float4(v) => format_f64_str(f64::from(*v), out),
        Value::Float8(v) => format_f64_str(*v, out),
        Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => out.push_str(s),
        Value::Bytea(b) => push_bytea_hex(b, out),
        Value::Uuid(u) => {
            let mut hex = [0u8; 36];
            out.push_str(u.hyphenated().encode_lower(&mut hex));
        }
        Value::DateDays(d) => {
            let mut tmp = Vec::with_capacity(16);
            write_json_date(*d, &mut tmp);
            push_unquoted_json_str(&tmp, out);
        }
        Value::TimeMicros(us) => {
            let mut tmp = Vec::with_capacity(20);
            write_json_time(*us, &mut tmp)?;
            push_unquoted_json_str(&tmp, out);
        }
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            let mut tmp = Vec::with_capacity(32);
            write_json_timestamp(*us, matches!(val, Value::TimestamptzMicros(_)), &mut tmp)?;
            push_unquoted_json_str(&tmp, out);
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            if (*months, *days, *micros) == (i32::MAX, i32::MAX, i64::MAX) {
                out.push_str("infinity");
            } else if (*months, *days, *micros) == (i32::MIN, i32::MIN, i64::MIN) {
                out.push_str("-infinity");
            } else {
                let _ = write!(out, "{months} mons {days} days {micros} us");
            }
        }
        Value::Numeric(n) => {
            let _ = write!(out, "{n}");
        }
        Value::Inet { family, bits, addr } | Value::Cidr { family, bits, addr } => {
            let s = format_inet_addr(*family, *bits, addr, matches!(val, Value::Cidr { .. }))
                .ok_or_else(|| WireError::Codec("invalid inet/cidr value for COPY text".into()))?;
            out.push_str(&s);
        }
        Value::Range(_, range) => format_range_str(range, out)?,
        Value::Xid(v) => out.push_str(itoa::Buffer::new().format(*v)),
        Value::Oid8(v) | Value::Xid8(v) => out.push_str(itoa::Buffer::new().format(*v)),
        Value::PgLsn(v) => {
            let _ = write!(out, "{:X}/{:X}", (v >> 32) as u32, *v as u32);
        }
        Value::Tid(b, o) => {
            let _ = write!(out, "({b},{o})");
        }
        Value::Array(elem_ty, items) => format_array_str(elem_ty, items, out)?,
        Value::Null => out.push_str("NULL"),
        Value::Record(_) => {
            return Err(WireError::Codec(
                "encoding anonymous RECORD values in COPY FROM STDIN is not supported".into(),
            ));
        }
    }
    Ok(())
}

fn push_pg_quoted_elem(raw: &str, out: &mut String) {
    out.push('"');
    for ch in raw.chars() {
        if ch == '"' || ch == '\\' {
            out.push('\\');
        }
        out.push(ch);
    }
    out.push('"');
}

fn format_range_str(range: &PgRange, out: &mut String) -> Result<(), WireError> {
    if range.empty {
        out.push_str("empty");
        return Ok(());
    }
    out.push(if range.lower_inc { '[' } else { '(' });
    if let Some(low) = range.lower.as_deref() {
        let mut buf = String::new();
        format_plain_scalar(low, &mut buf)?;
        push_pg_quoted_elem(&buf, out);
    }
    out.push(',');
    if let Some(high) = range.upper.as_deref() {
        let mut buf = String::new();
        format_plain_scalar(high, &mut buf)?;
        push_pg_quoted_elem(&buf, out);
    }
    out.push(if range.upper_inc { ']' } else { ')' });
    Ok(())
}

fn is_pg_box_type(ty: &PgType) -> bool {
    let PgType::Custom(name) = leaf_type(ty) else {
        return false;
    };
    let (schema, base) = match name.rsplit_once('.') {
        Some((s, b)) => (Some(s.trim().trim_matches('"')), b),
        None => (None, name.as_str()),
    };
    let schema_ok = schema.is_none_or(|s| s.eq_ignore_ascii_case("pg_catalog"));
    schema_ok && base.trim().trim_matches('"').eq_ignore_ascii_case("box")
}

fn format_array_str(elem_ty: &PgType, items: &[Value], out: &mut String) -> Result<(), WireError> {
    let delim = if is_pg_box_type(elem_ty) { ';' } else { ',' };
    out.push('{');
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push(delim);
        }
        match item {
            Value::Null => out.push_str("NULL"),
            Value::Array(sub_ty, sub_items) => format_array_str(sub_ty, sub_items, out)?,
            other => {
                let mut elem = String::new();
                format_plain_scalar(other, &mut elem)?;
                push_pg_quoted_elem(&elem, out);
            }
        }
    }
    out.push('}');
    Ok(())
}

/// Encode one `Value` as a PostgreSQL `COPY ... WITH (FORMAT text)` column cell.
pub(super) fn encode_copy_text_value(val: &Value, out: &mut BytesMut) -> Result<(), WireError> {
    match val {
        Value::Null => out.put_slice(b"\\N"),
        Value::Bool(b) => out.put_u8(if *b { b't' } else { b'f' }),
        Value::Int2(v) => out.put_slice(itoa::Buffer::new().format(*v).as_bytes()),
        Value::Int4(v) => out.put_slice(itoa::Buffer::new().format(*v).as_bytes()),
        Value::Int8(v) => out.put_slice(itoa::Buffer::new().format(*v).as_bytes()),
        Value::Xid(v) => {
            out.put_slice(itoa::Buffer::new().format(*v).as_bytes());
        }
        Value::Oid8(v) | Value::Xid8(v) => {
            out.put_slice(itoa::Buffer::new().format(*v).as_bytes());
        }
        Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => {
            push_copy_escaped_bytes(s.as_bytes(), out);
        }
        other => {
            let mut plain = String::new();
            format_plain_scalar(other, &mut plain)?;
            push_copy_escaped_bytes(plain.as_bytes(), out);
        }
    }
    Ok(())
}
