//! Composite PostgreSQL binary wire codecs: arbitrary-precision NUMERIC, ranges, arrays, and RECORD.

use bytes::{BufMut, BytesMut};
use pgdorm_ir::{
    PgNumeric, PgRange, RangeSubType, Value, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF, NUMERIC_PINF,
    NUMERIC_POS,
};

use crate::codec::array::read_be_i32;
use crate::codec::{decode_value, encode_value};
use crate::error::WireError;

const RANGE_EMPTY: u8 = 0x01;
const RANGE_LB_INC: u8 = 0x02;
const RANGE_UB_INC: u8 = 0x04;
const RANGE_LB_INF: u8 = 0x08;
const RANGE_UB_INF: u8 = 0x10;

pub(super) fn decode_record(bytes: &[u8]) -> Result<Value, WireError> {
    if bytes.len() < 4 {
        return Err(WireError::Codec("record header truncated".into()));
    }
    let count = i32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
    if count < 0 {
        return Err(WireError::Codec(format!(
            "negative record field count: {count}"
        )));
    }
    let count = count as usize;
    let remaining = bytes.len() - 4;
    if count
        .checked_mul(8)
        .is_none_or(|min_bytes| min_bytes > remaining)
    {
        return Err(WireError::Codec(format!(
            "record field count {count} exceeds remaining {remaining} bytes"
        )));
    }
    let mut fields = Vec::with_capacity(count);
    let mut pos = 4usize;
    for _ in 0..count {
        if pos.checked_add(8).is_none_or(|end| end > bytes.len()) {
            return Err(WireError::Codec("record field header truncated".into()));
        }
        let field_oid =
            u32::from_be_bytes([bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]]);
        let field_len = i32::from_be_bytes([
            bytes[pos + 4],
            bytes[pos + 5],
            bytes[pos + 6],
            bytes[pos + 7],
        ]);
        pos += 8;
        if field_len < 0 {
            fields.push(Value::Null);
        } else {
            let len = field_len as usize;
            if pos.checked_add(len).is_none_or(|end| end > bytes.len()) {
                return Err(WireError::Codec("record field payload truncated".into()));
            }
            let val = decode_value(&bytes[pos..pos + len], field_oid)?;
            fields.push(val);
            pos += len;
        }
    }
    Ok(Value::Record(fields))
}

/// Encode arbitrary-precision `PgNumeric` into PostgreSQL binary `NUMERIC` (base-10000 digits).
pub(super) fn encode_numeric(n: &PgNumeric, buf: &mut BytesMut) -> Result<(), WireError> {
    let special = match n {
        PgNumeric::NaN => Some(NUMERIC_NAN),
        PgNumeric::PosInfinity => Some(NUMERIC_PINF),
        PgNumeric::NegInfinity => Some(NUMERIC_NINF),
        PgNumeric::Finite { .. } => None,
    };
    if let Some(sign) = special {
        buf.put_u16(0);
        buf.put_i16(0);
        buf.put_u16(sign);
        buf.put_u16(0);
        return Ok(());
    }
    if let PgNumeric::Finite {
        negative,
        weight,
        dscale,
        digits,
    } = n
    {
        let ndigits = i16::try_from(digits.len()).map_err(|_| {
            WireError::Codec(format!(
                "NUMERIC digit count {} exceeds PostgreSQL int16 limit ({})",
                digits.len(),
                i16::MAX
            ))
        })?;
        let sign = if *negative && !digits.is_empty() {
            NUMERIC_NEG
        } else {
            NUMERIC_POS
        };
        buf.put_i16(ndigits);
        buf.put_i16(if digits.is_empty() { 0 } else { *weight });
        buf.put_u16(sign);
        buf.put_u16(*dscale);
        for &digit in digits {
            buf.put_u16(digit);
        }
    }
    Ok(())
}

/// Decode PostgreSQL binary `NUMERIC` directly into arbitrary-precision `PgNumeric`.
pub(super) fn decode_numeric(bytes: &[u8]) -> Result<PgNumeric, WireError> {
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

    match sign {
        NUMERIC_NAN => Ok(PgNumeric::NaN),
        NUMERIC_PINF => Ok(PgNumeric::PosInfinity),
        NUMERIC_NINF => Ok(PgNumeric::NegInfinity),
        NUMERIC_POS | NUMERIC_NEG => {
            if ndigits == 0 {
                return Ok(PgNumeric::zero(dscale));
            }
            let mut digits = Vec::with_capacity(ndigits);
            for i in 0..ndigits {
                let d = u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]]);
                if d >= 10_000 {
                    return Err(WireError::Codec(format!(
                        "invalid NUMERIC base-10000 digit {d}"
                    )));
                }
                digits.push(d);
            }
            Ok(PgNumeric::Finite {
                negative: sign == NUMERIC_NEG,
                weight,
                dscale,
                digits,
            })
        }
        other => Err(WireError::Codec(format!(
            "unknown PostgreSQL NUMERIC sign 0x{other:04X}"
        ))),
    }
}

pub(super) fn encode_range(range: &PgRange, buf: &mut BytesMut) -> Result<(), WireError> {
    if range.empty {
        buf.put_u8(RANGE_EMPTY);
        return Ok(());
    }
    let mut flags: u8 = 0;
    flags |= match (&range.lower, range.lower_inc) {
        (None, _) => RANGE_LB_INF,
        (Some(_), true) => RANGE_LB_INC,
        (Some(_), false) => 0,
    };
    flags |= match (&range.upper, range.upper_inc) {
        (None, _) => RANGE_UB_INF,
        (Some(_), true) => RANGE_UB_INC,
        (Some(_), false) => 0,
    };
    buf.put_u8(flags);

    let mut elem_buf = BytesMut::new();
    for bound in [&range.lower, &range.upper].into_iter().flatten() {
        elem_buf.clear();
        encode_value(bound, &mut elem_buf)?;
        buf.put_i32(elem_buf.len() as i32);
        buf.put_slice(&elem_buf);
    }
    Ok(())
}

fn decode_range_bound(
    bytes: &[u8],
    pos: &mut usize,
    is_inf: bool,
    elem_oid: u32,
) -> Result<Option<Box<Value>>, WireError> {
    if is_inf {
        return Ok(None);
    }
    let raw_len = read_be_i32(bytes, *pos, "range bound len truncated")?;
    let len = usize::try_from(raw_len)
        .map_err(|_| WireError::Codec(format!("negative range bound length: {raw_len}")))?;
    *pos += 4;
    if pos.checked_add(len).is_none_or(|end| end > bytes.len()) {
        return Err(WireError::Codec("range bound value truncated".into()));
    }
    let v = decode_value(&bytes[*pos..*pos + len], elem_oid)?;
    *pos += len;
    Ok(Some(Box::new(v)))
}

pub(super) fn decode_range(bytes: &[u8], sub: RangeSubType) -> Result<Value, WireError> {
    if bytes.is_empty() {
        return Err(WireError::Codec("empty range buffer".into()));
    }
    let flags = bytes[0];
    if (flags & RANGE_EMPTY) != 0 {
        return Ok(Value::Range(
            sub,
            PgRange {
                empty: true,
                lower: None,
                upper: None,
                lower_inc: false,
                upper_inc: false,
            },
        ));
    }
    let mut pos = 1usize;
    let elem_oid = sub.elem_oid();
    let lower = decode_range_bound(bytes, &mut pos, (flags & RANGE_LB_INF) != 0, elem_oid)?;
    let upper = decode_range_bound(bytes, &mut pos, (flags & RANGE_UB_INF) != 0, elem_oid)?;

    Ok(Value::Range(
        sub,
        PgRange {
            empty: false,
            lower,
            upper,
            lower_inc: (flags & RANGE_LB_INC) != 0,
            upper_inc: (flags & RANGE_UB_INC) != 0,
        },
    ))
}
