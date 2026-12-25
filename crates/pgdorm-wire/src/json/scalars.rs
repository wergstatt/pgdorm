//! Fast zero-allocation scalar formatters for JSON and Python wire decoding.

use pgdorm_ir::{civil_from_pg_days, civil_from_pg_micros};

use crate::error::WireError;

pub(crate) use super::numeric::{parse_numeric_header, read_checked_numeric_digit, NumericHeader};
pub use super::numeric::{write_pg_numeric_ascii, write_pg_numeric_buf};

const BASE64_TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

#[inline]
fn push_2digits(val: u8, out: &mut [u8], pos: usize) {
    out[pos] = b'0' + (val / 10);
    out[pos + 1] = b'0' + (val % 10);
}

#[inline]
fn push_4digits(val: u16, out: &mut [u8], pos: usize) {
    out[pos] = b'0' + (val / 1000) as u8;
    out[pos + 1] = b'0' + ((val / 100) % 10) as u8;
    out[pos + 2] = b'0' + ((val / 10) % 10) as u8;
    out[pos + 3] = b'0' + (val % 10) as u8;
}

#[inline]
fn push_6digits(val: u32, out: &mut [u8], pos: usize) {
    out[pos] = b'0' + (val / 100_000) as u8;
    out[pos + 1] = b'0' + ((val / 10_000) % 10) as u8;
    out[pos + 2] = b'0' + ((val / 1_000) % 10) as u8;
    out[pos + 3] = b'0' + ((val / 100) % 10) as u8;
    out[pos + 4] = b'0' + ((val / 10) % 10) as u8;
    out[pos + 5] = b'0' + (val % 10) as u8;
}

fn push_pg_year(year: i32, out: &mut Vec<u8>) -> bool {
    let is_bc = year <= 0;
    let display_year = if is_bc { 1 - year } else { year };
    if (0..=9999).contains(&display_year) {
        let mut buf = [0u8; 4];
        push_4digits(display_year as u16, &mut buf, 0);
        out.extend_from_slice(&buf);
    } else {
        let mut ibuf = itoa::Buffer::new();
        out.extend_from_slice(ibuf.format(display_year).as_bytes());
    }
    is_bc
}

#[cfg(test)]
pub(crate) fn write_json_timestamptz(pg_micros: i64, out: &mut Vec<u8>) -> Result<(), WireError> {
    write_json_timestamp(pg_micros, true, out)
}

/// Format PostgreSQL `TIMESTAMPTZ` (`with_tz=true`, trailing `Z`) or naive `TIMESTAMP` (`with_tz=false`)
/// as a quoted ISO-8601 string matching PostgreSQL `to_json(...)`.
pub(crate) fn write_json_timestamp(
    pg_micros: i64,
    with_tz: bool,
    out: &mut Vec<u8>,
) -> Result<(), WireError> {
    if pg_micros == i64::MAX {
        out.extend_from_slice(b"\"infinity\"");
        return Ok(());
    }
    if pg_micros == i64::MIN {
        out.extend_from_slice(b"\"-infinity\"");
        return Ok(());
    }
    let (year, month, day, hour, minute, second, micros) = civil_from_pg_micros(pg_micros)
        .ok_or_else(|| {
            WireError::Codec(
                "PostgreSQL TIMESTAMP out-of-range value cannot be represented as ISO-8601".into(),
            )
        })?;
    out.push(b'"');
    let is_bc = push_pg_year(year, out);
    let mut tail = [0u8; 22];
    tail[0] = b'-';
    push_2digits(month, &mut tail, 1);
    tail[3] = b'-';
    push_2digits(day, &mut tail, 4);
    tail[6] = b'T';
    push_2digits(hour, &mut tail, 7);
    tail[9] = b':';
    push_2digits(minute, &mut tail, 10);
    tail[12] = b':';
    push_2digits(second, &mut tail, 13);
    if micros == 0 {
        out.extend_from_slice(&tail[..15]);
    } else {
        tail[15] = b'.';
        push_6digits(micros, &mut tail, 16);
        out.extend_from_slice(&tail);
    }
    if with_tz {
        out.push(b'Z');
    }
    if is_bc {
        out.extend_from_slice(b" BC");
    }
    out.push(b'"');
    Ok(())
}

pub(crate) fn write_json_date(days: i32, out: &mut Vec<u8>) {
    if days == i32::MAX {
        out.extend_from_slice(b"\"infinity\"");
        return;
    }
    if days == i32::MIN {
        out.extend_from_slice(b"\"-infinity\"");
        return;
    }
    let (year, month, day) = civil_from_pg_days(days);
    out.push(b'"');
    let is_bc = push_pg_year(year, out);
    let mut tail = [0u8; 6];
    tail[0] = b'-';
    push_2digits(month, &mut tail, 1);
    tail[3] = b'-';
    push_2digits(day, &mut tail, 4);
    out.extend_from_slice(&tail);
    if is_bc {
        out.extend_from_slice(b" BC");
    }
    out.push(b'"');
}

const PG_TIME_MAX_MICROS: i64 = 86_400_000_000;

pub(crate) fn write_json_time(us: i64, out: &mut Vec<u8>) -> Result<(), WireError> {
    if !(0..=PG_TIME_MAX_MICROS).contains(&us) {
        return Err(WireError::Codec(format!(
            "PostgreSQL TIME microseconds {us} out of valid range 0..={PG_TIME_MAX_MICROS}"
        )));
    }
    let secs = us / 1_000_000;
    let rem = (us % 1_000_000) as u32;
    let h = (secs / 3_600) as u8;
    let m = ((secs % 3_600) / 60) as u8;
    let s = (secs % 60) as u8;
    let mut buf = [0u8; 17];
    buf[0] = b'"';
    push_2digits(h, &mut buf, 1);
    buf[3] = b':';
    push_2digits(m, &mut buf, 4);
    buf[6] = b':';
    push_2digits(s, &mut buf, 7);
    buf[9] = b'.';
    push_6digits(rem, &mut buf, 10);
    buf[16] = b'"';
    out.extend_from_slice(&buf);
    Ok(())
}

pub(crate) fn write_json_f64(v: f64, out: &mut Vec<u8>) {
    if v.is_finite() {
        let mut buf = ryu::Buffer::new();
        out.extend_from_slice(buf.format_finite(v).as_bytes());
    } else {
        out.extend_from_slice(b"null");
    }
}

pub fn write_json_str(s: &str, out: &mut Vec<u8>) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    out.push(b'"');
    let bytes = s.as_bytes();
    let mut start = 0usize;
    while let Some(rel) = bytes[start..]
        .iter()
        .position(|&b| b < 0x20 || b == b'"' || b == b'\\')
    {
        let i = start + rel;
        if start < i {
            out.extend_from_slice(&bytes[start..i]);
        }
        let b = bytes[i];
        match b {
            b'"' => out.extend_from_slice(b"\\\""),
            b'\\' => out.extend_from_slice(b"\\\\"),
            b'\x08' => out.extend_from_slice(b"\\b"),
            b'\x0c' => out.extend_from_slice(b"\\f"),
            b'\n' => out.extend_from_slice(b"\\n"),
            b'\r' => out.extend_from_slice(b"\\r"),
            b'\t' => out.extend_from_slice(b"\\t"),
            _ => out.extend_from_slice(&[
                b'\\',
                b'u',
                b'0',
                b'0',
                HEX[(b >> 4) as usize],
                HEX[(b & 0x0f) as usize],
            ]),
        }
        start = i + 1;
    }
    if start < bytes.len() {
        out.extend_from_slice(&bytes[start..]);
    }
    out.push(b'"');
}

pub(crate) fn write_json_base64(bytes: &[u8], out: &mut Vec<u8>) {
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
