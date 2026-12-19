//! Fast zero-allocation scalar formatters for JSON and Python wire decoding.

use pgdorm_ir::{
    civil_from_pg_days, civil_from_pg_micros, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF, NUMERIC_PINF,
    NUMERIC_POS,
};

use crate::error::WireError;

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

pub(crate) fn write_json_str(s: &str, out: &mut Vec<u8>) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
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
            out.extend_from_slice(&[
                b'\\',
                b'u',
                b'0',
                b'0',
                HEX[(b >> 4) as usize],
                HEX[(b & 0x0f) as usize],
            ]);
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

trait NumericSink {
    fn push_byte(&mut self, b: u8) -> bool;
    fn push_slice(&mut self, s: &[u8]) -> bool;
    fn push_zeros(&mut self, n: usize) -> bool;
}

impl NumericSink for Vec<u8> {
    #[inline]
    fn push_byte(&mut self, b: u8) -> bool {
        self.push(b);
        true
    }
    #[inline]
    fn push_slice(&mut self, s: &[u8]) -> bool {
        self.extend_from_slice(s);
        true
    }
    #[inline]
    fn push_zeros(&mut self, n: usize) -> bool {
        self.resize(self.len() + n, b'0');
        true
    }
}

struct StackBuf<'a> {
    buf: &'a mut [u8],
    len: usize,
}

impl NumericSink for StackBuf<'_> {
    #[inline]
    fn push_byte(&mut self, b: u8) -> bool {
        if self.len >= self.buf.len() {
            return false;
        }
        self.buf[self.len] = b;
        self.len += 1;
        true
    }
    #[inline]
    fn push_slice(&mut self, s: &[u8]) -> bool {
        if self.len + s.len() > self.buf.len() {
            return false;
        }
        self.buf[self.len..self.len + s.len()].copy_from_slice(s);
        self.len += s.len();
        true
    }
    #[inline]
    fn push_zeros(&mut self, n: usize) -> bool {
        if self.len + n > self.buf.len() {
            return false;
        }
        self.buf[self.len..self.len + n].fill(b'0');
        self.len += n;
        true
    }
}

#[inline]
fn digits4(val: u16) -> [u8; 4] {
    [
        b'0' + (val / 1000) as u8,
        b'0' + ((val / 100) % 10) as u8,
        b'0' + ((val / 10) % 10) as u8,
        b'0' + (val % 10) as u8,
    ]
}

fn write_int_part(
    bytes: &[u8],
    ndigits: usize,
    int_groups: usize,
    out: &mut impl NumericSink,
) -> bool {
    if int_groups == 0 {
        return out.push_byte(b'0');
    }
    for i in 0..int_groups {
        let g = if i < ndigits {
            u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]])
        } else {
            0
        };
        if i == 0 {
            let mut ibuf = itoa::Buffer::new();
            if !out.push_slice(ibuf.format(g).as_bytes()) {
                return false;
            }
        } else if !out.push_slice(&digits4(g)) {
            return false;
        }
    }
    true
}

fn write_frac_part(
    bytes: &[u8],
    ndigits: usize,
    weight: i16,
    int_groups: usize,
    dscale: usize,
    out: &mut impl NumericSink,
) -> bool {
    if !out.push_byte(b'.') {
        return false;
    }
    let mut rem = dscale;
    if weight < -1 {
        let z = ((-i32::from(weight) - 1) as usize)
            .saturating_mul(4)
            .min(rem);
        if !out.push_zeros(z) {
            return false;
        }
        rem -= z;
    }
    for i in int_groups..ndigits {
        if rem == 0 {
            break;
        }
        let g = u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]]);
        let buf = digits4(g);
        let take = rem.min(4);
        if !out.push_slice(&buf[..take]) {
            return false;
        }
        rem -= take;
    }
    rem == 0 || out.push_zeros(rem)
}

const SPARSE_ZERO_GROUPS: usize = 32;

fn write_sparse_int(
    bytes: &[u8],
    ndigits: usize,
    negative: bool,
    trailing_groups: usize,
    out: &mut impl NumericSink,
) -> bool {
    if negative && !out.push_byte(b'-') {
        return false;
    }
    let mut ibuf = itoa::Buffer::new();
    for i in 0..ndigits {
        let g = u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]]);
        let ok = if i == 0 {
            out.push_slice(ibuf.format(g).as_bytes())
        } else {
            out.push_slice(&digits4(g))
        };
        if !ok {
            return false;
        }
    }
    out.push_slice(b"E+") && out.push_slice(ibuf.format(trailing_groups * 4).as_bytes())
}

fn write_sparse_frac(
    bytes: &[u8],
    ndigits: usize,
    negative: bool,
    leading_zeros: usize,
    dscale: usize,
    out: &mut impl NumericSink,
) -> bool {
    let mut ibuf = itoa::Buffer::new();
    if dscale == 0 {
        return out.push_byte(b'0');
    }
    if dscale <= leading_zeros {
        return out.push_slice(b"0E-") && out.push_slice(ibuf.format(dscale).as_bytes());
    }
    let mut rem = dscale - leading_zeros;
    let mut started = false;
    for i in 0..ndigits {
        if rem == 0 {
            break;
        }
        let g = u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]]);
        let buf = digits4(g);
        let take = rem.min(4);
        let slice = &buf[..take];
        if !started {
            if let Some(first_nz) = slice.iter().position(|&b| b != b'0') {
                if negative && !out.push_byte(b'-') {
                    return false;
                }
                started = true;
                if !out.push_slice(&slice[first_nz..]) {
                    return false;
                }
            }
        } else if !out.push_slice(slice) {
            return false;
        }
        rem -= take;
    }
    if !started {
        return out.push_slice(b"0E-") && out.push_slice(ibuf.format(dscale).as_bytes());
    }
    if rem > 0 && !out.push_zeros(rem) {
        return false;
    }
    out.push_slice(b"E-") && out.push_slice(ibuf.format(dscale).as_bytes())
}

pub(crate) struct NumericHeader {
    pub(crate) ndigits: usize,
    pub(crate) weight: i16,
    pub(crate) sign: u16,
    pub(crate) dscale: u16,
}

pub(crate) fn parse_numeric_header(bytes: &[u8]) -> Result<NumericHeader, WireError> {
    if bytes.len() < 8 {
        return Err(WireError::Codec("numeric header truncated".into()));
    }
    let ndigits = u16::from_be_bytes([bytes[0], bytes[1]]) as usize;
    let weight = i16::from_be_bytes([bytes[2], bytes[3]]);
    let sign = u16::from_be_bytes([bytes[4], bytes[5]]);
    let dscale = u16::from_be_bytes([bytes[6], bytes[7]]);
    if bytes.len() != 8 + ndigits * 2 {
        return Err(WireError::Codec("numeric body length mismatch".into()));
    }
    Ok(NumericHeader {
        ndigits,
        weight,
        sign,
        dscale,
    })
}

pub(crate) fn read_checked_numeric_digit(bytes: &[u8], idx: usize) -> Result<u16, WireError> {
    let d = u16::from_be_bytes([bytes[8 + idx * 2], bytes[9 + idx * 2]]);
    if d >= 10_000 {
        return Err(WireError::Codec(format!(
            "invalid NUMERIC base-10000 digit {d}"
        )));
    }
    Ok(d)
}

fn write_numeric_to_sink(bytes: &[u8], out: &mut impl NumericSink) -> Result<bool, WireError> {
    let NumericHeader {
        ndigits,
        weight,
        sign,
        dscale,
    } = parse_numeric_header(bytes)?;
    let dscale = dscale as usize;
    match sign {
        NUMERIC_NAN => return Ok(out.push_slice(b"NaN")),
        NUMERIC_PINF => return Ok(out.push_slice(b"Infinity")),
        NUMERIC_NINF => return Ok(out.push_slice(b"-Infinity")),
        NUMERIC_POS | NUMERIC_NEG => {}
        other => {
            return Err(WireError::Codec(format!(
                "unknown PostgreSQL NUMERIC sign 0x{other:04X}"
            )));
        }
    }
    if ndigits == 0 {
        if dscale >= SPARSE_ZERO_GROUPS * 4 {
            let mut ibuf = itoa::Buffer::new();
            return Ok(out.push_slice(b"0E-") && out.push_slice(ibuf.format(dscale).as_bytes()));
        }
        return Ok(
            out.push_byte(b'0') && (dscale == 0 || (out.push_byte(b'.') && out.push_zeros(dscale)))
        );
    }
    for i in 0..ndigits {
        let _ = read_checked_numeric_digit(bytes, i)?;
    }
    let negative = sign == NUMERIC_NEG;
    let int_groups = (i32::from(weight) + 1).max(0) as usize;
    if dscale == 0 {
        let trailing_groups = int_groups.saturating_sub(ndigits);
        if trailing_groups >= SPARSE_ZERO_GROUPS {
            return Ok(write_sparse_int(
                bytes,
                ndigits,
                negative,
                trailing_groups,
                out,
            ));
        }
    }
    if int_groups == 0 {
        let leading_zero_groups = (-i32::from(weight) - 1).max(0) as usize;
        if leading_zero_groups >= SPARSE_ZERO_GROUPS {
            return Ok(write_sparse_frac(
                bytes,
                ndigits,
                negative,
                leading_zero_groups * 4,
                dscale,
                out,
            ));
        }
    }
    if negative && !out.push_byte(b'-') {
        return Ok(false);
    }
    if !write_int_part(bytes, ndigits, int_groups, out) {
        return Ok(false);
    }
    if dscale > 0 && !write_frac_part(bytes, ndigits, weight, int_groups, dscale, out) {
        return Ok(false);
    }
    Ok(true)
}

/// Format a PostgreSQL binary `NUMERIC` wire slice directly into ASCII decimal bytes in `out`.
pub fn write_pg_numeric_ascii(bytes: &[u8], out: &mut Vec<u8>) -> Result<(), WireError> {
    let _ = write_numeric_to_sink(bytes, out)?;
    Ok(())
}

/// Format a PostgreSQL binary `NUMERIC` wire slice into a caller-provided stack buffer.
/// Returns `Ok(Some(len))` if it fit, or `Ok(None)` if the caller should fall back to `Vec<u8>`.
pub fn write_pg_numeric_buf(bytes: &[u8], buf: &mut [u8]) -> Result<Option<usize>, WireError> {
    let mut sink = StackBuf { buf, len: 0 };
    if write_numeric_to_sink(bytes, &mut sink)? {
        Ok(Some(sink.len))
    } else {
        Ok(None)
    }
}
