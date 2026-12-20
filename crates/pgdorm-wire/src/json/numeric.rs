//! Zero-allocation binary PostgreSQL `NUMERIC` wire formatter (`Vec<u8>` and stack-buffer sinks).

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
