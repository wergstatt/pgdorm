//! Zero-allocation PostgreSQL binary `NUMERIC` -> ASCII decimal formatter.

use pgdorm_ir::{NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF, NUMERIC_PINF, NUMERIC_POS};

use crate::error::WireError;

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

fn write_numeric_to_sink(bytes: &[u8], out: &mut impl NumericSink) -> Result<bool, WireError> {
    if bytes.len() < 8 {
        return Err(WireError::Codec("numeric header truncated".into()));
    }
    let ndigits = u16::from_be_bytes([bytes[0], bytes[1]]) as usize;
    let weight = i16::from_be_bytes([bytes[2], bytes[3]]);
    let sign = u16::from_be_bytes([bytes[4], bytes[5]]);
    let dscale = u16::from_be_bytes([bytes[6], bytes[7]]) as usize;
    if bytes.len() != 8 + ndigits * 2 {
        return Err(WireError::Codec("numeric body length mismatch".into()));
    }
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
        return Ok(
            out.push_byte(b'0') && (dscale == 0 || (out.push_byte(b'.') && out.push_zeros(dscale)))
        );
    }
    for i in 0..ndigits {
        let d = u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]]);
        if d >= 10_000 {
            return Err(WireError::Codec(format!(
                "invalid NUMERIC base-10000 digit {d}"
            )));
        }
    }
    if sign == NUMERIC_NEG && !out.push_byte(b'-') {
        return Ok(false);
    }
    let int_groups = (i32::from(weight) + 1).max(0) as usize;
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
