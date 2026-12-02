//! Composite PostgreSQL binary wire codecs: arbitrary-precision NUMERIC, ranges, arrays, and RECORD.

use bytes::{BufMut, BytesMut};
use pgdorm_ir::{
    PgNumeric, PgRange, PgType, RangeSubType, Value, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF,
    NUMERIC_PINF, NUMERIC_POS,
};
use postgres_protocol::IsNull;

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
    let mut fields = Vec::with_capacity(count);
    let mut pos = 4usize;
    for _ in 0..count {
        if pos + 8 > bytes.len() {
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
            if pos + len > bytes.len() {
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
pub(super) fn encode_numeric(n: &PgNumeric, buf: &mut BytesMut) {
    match n {
        PgNumeric::NaN => {
            buf.put_u16(0);
            buf.put_i16(0);
            buf.put_u16(NUMERIC_NAN);
            buf.put_u16(0);
        }
        PgNumeric::PosInfinity => {
            buf.put_u16(0);
            buf.put_i16(0);
            buf.put_u16(NUMERIC_PINF);
            buf.put_u16(0);
        }
        PgNumeric::NegInfinity => {
            buf.put_u16(0);
            buf.put_i16(0);
            buf.put_u16(NUMERIC_NINF);
            buf.put_u16(0);
        }
        PgNumeric::Finite {
            negative,
            weight,
            dscale,
            digits,
        } => {
            let sign = if *negative && !digits.is_empty() {
                NUMERIC_NEG
            } else {
                NUMERIC_POS
            };
            buf.put_u16(digits.len() as u16);
            buf.put_i16(if digits.is_empty() { 0 } else { *weight });
            buf.put_u16(sign);
            buf.put_u16(*dscale);
            for &digit in digits {
                buf.put_u16(digit);
            }
        }
    }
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

pub(super) fn encode_array(
    elem_ty: &PgType,
    items: &[Value],
    buf: &mut BytesMut,
) -> Result<(), WireError> {
    let has_null = items.iter().any(|v| matches!(v, Value::Null));
    let wire_elem_oid = match elem_ty {
        PgType::Custom(_) => PgType::Text.pg_oid(),
        _ => elem_ty.pg_oid(),
    };
    if items.is_empty() {
        buf.put_i32(0); // ndim = 0
        buf.put_i32(0); // has_null = 0
        buf.put_u32(wire_elem_oid);
        return Ok(());
    }

    buf.put_i32(1); // ndim = 1
    buf.put_i32(i32::from(has_null));
    buf.put_u32(wire_elem_oid);
    buf.put_i32(items.len() as i32); // dim length
    buf.put_i32(1); // lower bound = 1

    let mut elem_buf = BytesMut::new();
    for item in items {
        elem_buf.clear();
        match encode_value(item, &mut elem_buf)? {
            IsNull::Yes => buf.put_i32(-1),
            IsNull::No => {
                buf.put_i32(elem_buf.len() as i32);
                buf.put_slice(&elem_buf);
            }
        }
    }
    Ok(())
}

fn read_be_i32(bytes: &[u8], offset: usize, err: &'static str) -> Result<i32, WireError> {
    let arr: [u8; 4] = bytes
        .get(offset..offset + 4)
        .ok_or_else(|| WireError::Codec(err.into()))?
        .try_into()
        .map_err(|_| WireError::Codec(err.into()))?;
    Ok(i32::from_be_bytes(arr))
}

fn read_be_u32(bytes: &[u8], offset: usize, err: &'static str) -> Result<u32, WireError> {
    let arr: [u8; 4] = bytes
        .get(offset..offset + 4)
        .ok_or_else(|| WireError::Codec(err.into()))?
        .try_into()
        .map_err(|_| WireError::Codec(err.into()))?;
    Ok(u32::from_be_bytes(arr))
}

pub(super) fn decode_array(bytes: &[u8]) -> Result<Value, WireError> {
    if bytes.len() < 12 {
        return Err(WireError::Codec("array header truncated".into()));
    }
    let ndim = read_be_i32(bytes, 0, "array header truncated")?;
    let elem_oid = read_be_u32(bytes, 8, "array header truncated")?;
    let elem_ty = PgType::from_oid(elem_oid)
        .ok_or_else(|| WireError::Codec(format!("unsupported array element OID {elem_oid}")))?;

    if ndim == 0 {
        return Ok(Value::Array(elem_ty, Vec::new()));
    }
    if ndim != 1 {
        return Err(WireError::Codec(format!(
            "only 1D arrays are supported, got {ndim}D"
        )));
    }
    if bytes.len() < 20 {
        return Err(WireError::Codec("array dim header truncated".into()));
    }
    let len = read_be_i32(bytes, 12, "array dim header truncated")? as usize;
    let mut pos = 20;
    let mut items = Vec::with_capacity(len);
    for _ in 0..len {
        let elen = read_be_i32(bytes, pos, "array element length truncated")?;
        pos += 4;
        if elen < 0 {
            items.push(Value::Null);
        } else {
            let elen = elen as usize;
            if pos + elen > bytes.len() {
                return Err(WireError::Codec("array element data truncated".into()));
            }
            items.push(decode_value(&bytes[pos..pos + elen], elem_oid)?);
            pos += elen;
        }
    }
    Ok(Value::Array(elem_ty, items))
}

pub(super) fn encode_range(range: &PgRange, buf: &mut BytesMut) -> Result<(), WireError> {
    if range.empty {
        buf.put_u8(RANGE_EMPTY);
        return Ok(());
    }
    let mut flags: u8 = 0;
    if range.lower.is_none() {
        flags |= RANGE_LB_INF;
    } else if range.lower_inc {
        flags |= RANGE_LB_INC;
    }
    if range.upper.is_none() {
        flags |= RANGE_UB_INF;
    } else if range.upper_inc {
        flags |= RANGE_UB_INC;
    }
    buf.put_u8(flags);

    let mut elem_buf = BytesMut::new();
    if let Some(lower) = &range.lower {
        elem_buf.clear();
        encode_value(lower, &mut elem_buf)?;
        buf.put_i32(elem_buf.len() as i32);
        buf.put_slice(&elem_buf);
    }
    if let Some(upper) = &range.upper {
        elem_buf.clear();
        encode_value(upper, &mut elem_buf)?;
        buf.put_i32(elem_buf.len() as i32);
        buf.put_slice(&elem_buf);
    }
    Ok(())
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
    let lower = if (flags & RANGE_LB_INF) == 0 {
        let len = read_be_i32(bytes, pos, "range lower len truncated")? as usize;
        pos += 4;
        if pos + len > bytes.len() {
            return Err(WireError::Codec("range lower value truncated".into()));
        }
        let v = decode_value(&bytes[pos..pos + len], elem_oid)?;
        pos += len;
        Some(Box::new(v))
    } else {
        None
    };
    let upper = if (flags & RANGE_UB_INF) == 0 {
        let len = read_be_i32(bytes, pos, "range upper len truncated")? as usize;
        pos += 4;
        if pos + len > bytes.len() {
            return Err(WireError::Codec("range upper value truncated".into()));
        }
        let v = decode_value(&bytes[pos..pos + len], elem_oid)?;
        Some(Box::new(v))
    } else {
        None
    };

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
