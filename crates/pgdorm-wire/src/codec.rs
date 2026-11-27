//! PostgreSQL v3 binary wire format encoders and decoders.

use bytes::{BufMut, BytesMut};
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgRange, PgType, RangeSubType, Value};
use postgres_protocol::IsNull;
use rust_decimal::Decimal;
use uuid::Uuid;

use crate::error::WireError;

const RANGE_EMPTY: u8 = 0x01;
const RANGE_LB_INC: u8 = 0x02;
const RANGE_UB_INC: u8 = 0x04;
const RANGE_LB_INF: u8 = 0x08;
const RANGE_UB_INF: u8 = 0x10;

/// Encode a `Value` into PostgreSQL binary wire format.
pub fn encode_value(value: &Value, buf: &mut BytesMut) -> Result<IsNull, WireError> {
    match value {
        Value::Null => Ok(IsNull::Yes),
        Value::Bool(b) => {
            buf.put_u8(u8::from(*b));
            Ok(IsNull::No)
        }
        Value::Int2(v) => {
            buf.put_i16(*v);
            Ok(IsNull::No)
        }
        Value::Int4(v) => {
            buf.put_i32(*v);
            Ok(IsNull::No)
        }
        Value::Int8(v) => {
            buf.put_i64(*v);
            Ok(IsNull::No)
        }
        Value::Float8(v) => {
            buf.put_f64(*v);
            Ok(IsNull::No)
        }
        Value::Text(s) => {
            buf.put_slice(s.as_bytes());
            Ok(IsNull::No)
        }
        Value::Bytea(b) => {
            buf.put_slice(b);
            Ok(IsNull::No)
        }
        Value::Uuid(u) => {
            buf.put_slice(u.as_bytes());
            Ok(IsNull::No)
        }
        Value::TimestamptzMicros(us) => {
            buf.put_i64(*us);
            Ok(IsNull::No)
        }
        Value::Numeric(d) => {
            encode_numeric(*d, buf);
            Ok(IsNull::No)
        }
        Value::Jsonb(s) => {
            buf.put_u8(1); // PostgreSQL binary JSONB version byte = 1
            buf.put_slice(s.as_bytes());
            Ok(IsNull::No)
        }
        Value::Range(_, range) => {
            encode_range(range, buf)?;
            Ok(IsNull::No)
        }
        Value::Array(elem_ty, items) => {
            encode_array(elem_ty, items, buf)?;
            Ok(IsNull::No)
        }
    }
}

/// Decode a PostgreSQL binary wire slice using the column's OID.
pub fn decode_value(bytes: &[u8], pg_oid: u32) -> Result<Value, WireError> {
    match pg_oid {
        oid::BOOL => {
            if bytes.len() != 1 {
                return Err(WireError::Codec("invalid bool length".into()));
            }
            Ok(Value::Bool(bytes[0] != 0))
        }
        2278 /* VOID */ => Ok(Value::Null),
        oid::INT2 => {
            let arr: [u8; 2] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid int2 length".into()))?;
            Ok(Value::Int2(i16::from_be_bytes(arr)))
        }
        oid::INT4 => {
            let arr: [u8; 4] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid int4 length".into()))?;
            Ok(Value::Int4(i32::from_be_bytes(arr)))
        }
        26 /* OID */ => {
            let arr: [u8; 4] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid oid length".into()))?;
            Ok(Value::Int8(i64::from(u32::from_be_bytes(arr))))
        }
        18 /* "char" (internal 1-byte pg_catalog enum tag) */ => {
            if bytes.len() != 1 {
                return Err(WireError::Codec("invalid pg_catalog char length".into()));
            }
            if bytes[0] == 0 {
                Ok(Value::Text(String::new()))
            } else {
                Ok(Value::Text(String::from(bytes[0] as char)))
            }
        }
        oid::INT8 => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid int8 length".into()))?;
            Ok(Value::Int8(i64::from_be_bytes(arr)))
        }
        oid::FLOAT8 => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid float8 length".into()))?;
            Ok(Value::Float8(f64::from_be_bytes(arr)))
        }
        oid::TEXT | 19 /* NAME */ | 1042 /* BPCHAR */ | 1043 /* VARCHAR */ | 114 /* JSON */ => {
            let s = std::str::from_utf8(bytes)
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 text: {e}")))?;
            Ok(Value::Text(s.to_owned()))
        }
        oid::BYTEA => Ok(Value::Bytea(bytes.to_vec())),
        oid::UUID => {
            let arr: [u8; 16] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid uuid length".into()))?;
            Ok(Value::Uuid(Uuid::from_bytes(arr)))
        }
        oid::TIMESTAMPTZ => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid timestamptz length".into()))?;
            Ok(Value::TimestamptzMicros(i64::from_be_bytes(arr)))
        }
        oid::NUMERIC => decode_numeric(bytes).map(Value::Numeric),
        oid::JSONB => {
            if bytes.is_empty() || bytes[0] != 1 {
                return Err(WireError::Codec("unsupported JSONB binary version".into()));
            }
            let s = std::str::from_utf8(&bytes[1..])
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 jsonb: {e}")))?;
            Ok(Value::Jsonb(s.to_owned()))
        }
        oid::INT4RANGE => decode_range(bytes, RangeSubType::Int4),
        oid::INT8RANGE => decode_range(bytes, RangeSubType::Int8),
        oid::TSTZRANGE => decode_range(bytes, RangeSubType::Timestamptz),
        oid::BOOL_ARRAY
        | 22 /* INT2VECTOR (uses identical 1D int2 array wire format) */
        | oid::INT2_ARRAY
        | oid::INT4_ARRAY
        | oid::INT8_ARRAY
        | oid::FLOAT8_ARRAY
        | oid::TEXT_ARRAY
        | oid::BYTEA_ARRAY
        | oid::UUID_ARRAY
        | oid::TIMESTAMPTZ_ARRAY
        | oid::NUMERIC_ARRAY
        | oid::JSONB_ARRAY
        | oid::INT4RANGE_ARRAY
        | oid::INT8RANGE_ARRAY
        | oid::TSTZRANGE_ARRAY => decode_array(bytes),
        other => Err(WireError::Codec(format!(
            "unsupported PostgreSQL OID {other} in binary decoder"
        ))),
    }
}

/// Encode `rust_decimal::Decimal` into PostgreSQL binary `NUMERIC` (base-10000 digits).
fn encode_numeric(d: Decimal, buf: &mut BytesMut) {
    if d.is_zero() {
        buf.put_u16(0); // ndigits
        buf.put_i16(0); // weight
        buf.put_u16(0x0000); // sign = pos
        buf.put_u16(d.scale() as u16); // dscale
        return;
    }

    let sign: u16 = if d.is_sign_negative() { 0x4000 } else { 0x0000 };
    let scale = d.scale() as usize;
    let mut mantissa = d.mantissa().unsigned_abs();

    // Pad fractional digits so scale is a multiple of 4 (base-10000 alignment)
    let frac_rem = scale % 4;
    let pad = if frac_rem == 0 { 0 } else { 4 - frac_rem };
    for _ in 0..pad {
        mantissa *= 10;
    }
    let frac_groups = (scale + pad) / 4;

    let mut digits_rev: Vec<u16> = Vec::new();
    while mantissa > 0 {
        digits_rev.push((mantissa % 10_000) as u16);
        mantissa /= 10_000;
    }
    let weight = (digits_rev.len() as i16) - (frac_groups as i16) - 1;
    digits_rev.reverse();

    // Strip trailing zero base-10000 groups (PostgreSQL canonical form)
    while digits_rev.last() == Some(&0) {
        digits_rev.pop();
    }

    buf.put_u16(digits_rev.len() as u16);
    buf.put_i16(weight);
    buf.put_u16(sign);
    buf.put_u16(scale as u16);
    for digit in digits_rev {
        buf.put_u16(digit);
    }
}

/// Decode PostgreSQL binary `NUMERIC` into `rust_decimal::Decimal`.
fn decode_numeric(bytes: &[u8]) -> Result<Decimal, WireError> {
    if bytes.len() < 8 {
        return Err(WireError::Codec("numeric header truncated".into()));
    }
    let ndigits = u16::from_be_bytes([bytes[0], bytes[1]]) as usize;
    let weight = i16::from_be_bytes([bytes[2], bytes[3]]);
    let sign = u16::from_be_bytes([bytes[4], bytes[5]]);
    let dscale = u16::from_be_bytes([bytes[6], bytes[7]]);

    match sign {
        0x0000 | 0x4000 => {}
        0xC000 => {
            return Err(WireError::Codec(
                "NaN NUMERIC cannot be represented in Decimal".into(),
            ));
        }
        0xD000 => {
            return Err(WireError::Codec(
                "+Infinity NUMERIC cannot be represented in Decimal".into(),
            ));
        }
        0xF000 => {
            return Err(WireError::Codec(
                "-Infinity NUMERIC cannot be represented in Decimal".into(),
            ));
        }
        other => {
            return Err(WireError::Codec(format!(
                "unknown PostgreSQL NUMERIC sign 0x{other:04X}"
            )));
        }
    }
    if bytes.len() != 8 + ndigits * 2 {
        return Err(WireError::Codec("numeric body length mismatch".into()));
    }
    if ndigits == 0 {
        return Ok(Decimal::new(0, u32::from(dscale)));
    }

    // Reconstruct decimal string cleanly from base-10000 groups
    let mut s = String::new();
    if sign == 0x4000 {
        s.push('-');
    }

    let int_groups = (weight + 1).max(0) as usize;
    if int_groups == 0 {
        s.push('0');
    } else {
        for i in 0..int_groups {
            let group = if i < ndigits {
                u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]])
            } else {
                0
            };
            if i == 0 {
                s.push_str(&group.to_string());
            } else {
                s.push_str(&format!("{group:04}"));
            }
        }
    }

    if dscale > 0 {
        s.push('.');
        let mut frac = String::new();
        if weight < -1 {
            for _ in 0..((-weight - 1) as usize) {
                frac.push_str("0000");
            }
        }
        let frac_start = int_groups;
        for i in frac_start..ndigits {
            let group = u16::from_be_bytes([bytes[8 + i * 2], bytes[9 + i * 2]]);
            frac.push_str(&format!("{group:04}"));
        }
        while frac.len() < usize::from(dscale) {
            frac.push('0');
        }
        frac.truncate(usize::from(dscale));
        s.push_str(&frac);
    }

    s.parse::<Decimal>()
        .map_err(|e| WireError::Codec(format!("failed to parse numeric '{s}': {e}")))
}

fn encode_array(elem_ty: &PgType, items: &[Value], buf: &mut BytesMut) -> Result<(), WireError> {
    let has_null = items.iter().any(|v| matches!(v, Value::Null));
    if items.is_empty() {
        buf.put_i32(0); // ndim = 0
        buf.put_i32(0); // has_null = 0
        buf.put_u32(elem_ty.pg_oid());
        return Ok(());
    }

    buf.put_i32(1); // ndim = 1
    buf.put_i32(i32::from(has_null));
    buf.put_u32(elem_ty.pg_oid());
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

fn decode_array(bytes: &[u8]) -> Result<Value, WireError> {
    if bytes.len() < 12 {
        return Err(WireError::Codec("array header truncated".into()));
    }
    let ndim = i32::from_be_bytes(bytes[0..4].try_into().unwrap());
    let elem_oid = u32::from_be_bytes(bytes[8..12].try_into().unwrap());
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
    let len = i32::from_be_bytes(bytes[12..16].try_into().unwrap()) as usize;
    let mut pos = 20;
    let mut items = Vec::with_capacity(len);
    for _ in 0..len {
        if pos + 4 > bytes.len() {
            return Err(WireError::Codec("array element length truncated".into()));
        }
        let elen = i32::from_be_bytes(bytes[pos..pos + 4].try_into().unwrap());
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

fn encode_range(range: &PgRange, buf: &mut BytesMut) -> Result<(), WireError> {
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

fn decode_range(bytes: &[u8], sub: RangeSubType) -> Result<Value, WireError> {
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
        if pos + 4 > bytes.len() {
            return Err(WireError::Codec("range lower len truncated".into()));
        }
        let len = i32::from_be_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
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
        if pos + 4 > bytes.len() {
            return Err(WireError::Codec("range upper len truncated".into()));
        }
        let len = i32::from_be_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn range_binary_roundtrip() {
        let orig = Value::Range(
            RangeSubType::Int8,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Int8(10))),
                upper: Some(Box::new(Value::Int8(20))),
                lower_inc: true,
                upper_inc: false,
            },
        );
        let mut buf = BytesMut::new();
        encode_value(&orig, &mut buf).unwrap();
        let decoded = decode_value(&buf, oid::INT8RANGE).unwrap();
        assert_eq!(decoded, orig);
    }

    #[test]
    fn numeric_binary_roundtrip() {
        for raw in [
            "0",
            "0.00",
            "42",
            "-12345.6789",
            "0.00000001",
            "0.00001234",
            "99999999.99",
            "1000000000000.00000001",
            "100000000000000000000",
        ] {
            let d: Decimal = raw.parse().unwrap();
            let mut buf = BytesMut::new();
            encode_value(&Value::Numeric(d), &mut buf).unwrap();
            let decoded = decode_value(&buf, oid::NUMERIC).unwrap();
            assert_eq!(decoded, Value::Numeric(d));
        }
    }

    #[test]
    fn numeric_rejects_nan_and_infinities() {
        for (sign, expected_substr) in [
            (0xC000u16, "NaN"),
            (0xD000u16, "+Infinity"),
            (0xF000u16, "-Infinity"),
        ] {
            let mut buf = BytesMut::new();
            buf.put_u16(0); // ndigits
            buf.put_i16(0); // weight
            buf.put_u16(sign);
            buf.put_u16(0); // dscale
            let err = decode_value(&buf, oid::NUMERIC).unwrap_err();
            assert!(
                err.to_string().contains(expected_substr),
                "expected {expected_substr} in {err}"
            );
        }
    }

    #[test]
    fn int2_binary_roundtrip() {
        for v in [i16::MIN, -1, 0, 1, 42, i16::MAX] {
            let mut buf = BytesMut::new();
            encode_value(&Value::Int2(v), &mut buf).unwrap();
            assert_eq!(buf.len(), 2);
            assert_eq!(decode_value(&buf, oid::INT2).unwrap(), Value::Int2(v));
        }
    }

    #[test]
    fn array_binary_roundtrip() {
        let orig = Value::Array(
            PgType::Text,
            vec![
                Value::Text("a".into()),
                Value::Null,
                Value::Text("pg18".into()),
            ],
        );
        let mut buf = BytesMut::new();
        encode_value(&orig, &mut buf).unwrap();
        let decoded = decode_value(&buf, oid::TEXT_ARRAY).unwrap();
        assert_eq!(decoded, orig);
    }
}
