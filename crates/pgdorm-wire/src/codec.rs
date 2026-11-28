//! PostgreSQL v3 binary wire format encoders and decoders.

use bytes::{BufMut, BytesMut};
use pgdorm_ir::types::oid;
use pgdorm_ir::{
    PgNumeric, PgRange, PgType, RangeSubType, Value, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF,
    NUMERIC_PINF, NUMERIC_POS,
};
use postgres_protocol::IsNull;
use uuid::Uuid;

use crate::error::WireError;

const RANGE_EMPTY: u8 = 0x01;
const RANGE_LB_INC: u8 = 0x02;
const RANGE_UB_INC: u8 = 0x04;
const RANGE_LB_INF: u8 = 0x08;
const RANGE_UB_INF: u8 = 0x10;

/// Return true iff `pg_oid` has a native binary decoder in `decode_value`.
/// Columns with unknown/extension OIDs fall back to PostgreSQL text format (`format = 0`, E1).
pub const fn is_binary_supported_oid(pg_oid: u32) -> bool {
    matches!(
        pg_oid,
        oid::BOOL
            | 2278 /* VOID */
            | oid::INT2
            | oid::INT4
            | 26 /* OID */
            | oid::XID
            | oid::CID
            | 18 /* "char" */
            | oid::INT8
            | oid::FLOAT4
            | oid::FLOAT8
            | oid::TEXT
            | 19 /* NAME */
            | 1042 /* BPCHAR */
            | 1043 /* VARCHAR */
            | oid::JSON
            | oid::BYTEA
            | oid::UUID
            | oid::DATE
            | oid::TIME
            | oid::TIMESTAMP
            | oid::TIMESTAMPTZ
            | oid::INTERVAL
            | oid::NUMERIC
            | oid::JSONB
            | oid::INET
            | oid::CIDR
            | oid::INT4RANGE
            | oid::INT8RANGE
            | oid::TSTZRANGE
            | oid::DATERANGE
            | oid::BOOL_ARRAY
            | 22 /* INT2VECTOR */
            | oid::INT2_ARRAY
            | oid::INT4_ARRAY
            | oid::INT8_ARRAY
            | oid::FLOAT4_ARRAY
            | oid::FLOAT8_ARRAY
            | oid::TEXT_ARRAY
            | oid::BYTEA_ARRAY
            | oid::UUID_ARRAY
            | oid::DATE_ARRAY
            | oid::TIME_ARRAY
            | oid::TIMESTAMP_ARRAY
            | oid::TIMESTAMPTZ_ARRAY
            | oid::INTERVAL_ARRAY
            | oid::NUMERIC_ARRAY
            | oid::JSON_ARRAY
            | oid::JSONB_ARRAY
            | oid::INET_ARRAY
            | oid::INT4RANGE_ARRAY
            | oid::INT8RANGE_ARRAY
            | oid::TSTZRANGE_ARRAY
            | oid::DATERANGE_ARRAY
            | oid::RECORD
            | oid::RECORD_ARRAY
    )
}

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
        Value::Float4(v) => {
            buf.put_f32(*v);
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
        Value::DateDays(d) => {
            buf.put_i32(*d);
            Ok(IsNull::No)
        }
        Value::TimeMicros(us) | Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            buf.put_i64(*us);
            Ok(IsNull::No)
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            buf.put_i64(*micros);
            buf.put_i32(*days);
            buf.put_i32(*months);
            Ok(IsNull::No)
        }
        Value::Numeric(n) => {
            encode_numeric(n, buf);
            Ok(IsNull::No)
        }
        Value::Json(s) => {
            buf.put_slice(s.as_bytes());
            Ok(IsNull::No)
        }
        Value::Jsonb(s) => {
            buf.put_u8(1); // PostgreSQL binary JSONB version byte = 1
            buf.put_slice(s.as_bytes());
            Ok(IsNull::No)
        }
        Value::Inet { family, bits, addr } => {
            buf.put_u8(*family);
            buf.put_u8(*bits);
            buf.put_u8(0); // is_cidr = 0
            buf.put_u8(addr.len() as u8);
            buf.put_slice(addr);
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
        Value::Record(_) => Err(WireError::Codec(
            "encoding anonymous RECORD bind parameters is not supported".into(),
        )),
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
        26 /* OID */ | oid::XID | oid::CID => {
            let arr: [u8; 4] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid oid/xid length".into()))?;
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
        oid::FLOAT4 => {
            let arr: [u8; 4] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid float4 length".into()))?;
            Ok(Value::Float4(f32::from_be_bytes(arr)))
        }
        oid::FLOAT8 => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid float8 length".into()))?;
            Ok(Value::Float8(f64::from_be_bytes(arr)))
        }
        oid::TEXT | 19 /* NAME */ | 1042 /* BPCHAR */ | 1043 /* VARCHAR */ => {
            let s = std::str::from_utf8(bytes)
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 text: {e}")))?;
            Ok(Value::Text(s.to_owned()))
        }
        oid::JSON => {
            let s = std::str::from_utf8(bytes)
                .map_err(|e| WireError::Codec(format!("invalid UTF-8 json: {e}")))?;
            Ok(Value::Json(s.to_owned()))
        }
        oid::BYTEA => Ok(Value::Bytea(bytes.to_vec())),
        oid::UUID => {
            let arr: [u8; 16] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid uuid length".into()))?;
            Ok(Value::Uuid(Uuid::from_bytes(arr)))
        }
        oid::DATE => {
            let arr: [u8; 4] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid date length".into()))?;
            Ok(Value::DateDays(i32::from_be_bytes(arr)))
        }
        oid::TIME => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid time length".into()))?;
            Ok(Value::TimeMicros(i64::from_be_bytes(arr)))
        }
        oid::TIMESTAMP => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid timestamp length".into()))?;
            Ok(Value::TimestampMicros(i64::from_be_bytes(arr)))
        }
        oid::TIMESTAMPTZ => {
            let arr: [u8; 8] = bytes
                .try_into()
                .map_err(|_| WireError::Codec("invalid timestamptz length".into()))?;
            Ok(Value::TimestamptzMicros(i64::from_be_bytes(arr)))
        }
        oid::INTERVAL => {
            if bytes.len() != 16 {
                return Err(WireError::Codec("invalid interval length".into()));
            }
            let micros = i64::from_be_bytes(bytes[0..8].try_into().unwrap());
            let days = i32::from_be_bytes(bytes[8..12].try_into().unwrap());
            let months = i32::from_be_bytes(bytes[12..16].try_into().unwrap());
            Ok(Value::Interval {
                micros,
                days,
                months,
            })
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
        oid::INET | oid::CIDR => {
            if bytes.len() < 4 {
                return Err(WireError::Codec("inet header truncated".into()));
            }
            let family = bytes[0];
            let bits = bytes[1];
            let addr_len = bytes[3] as usize;
            if bytes.len() != 4 + addr_len || (addr_len != 4 && addr_len != 16) {
                return Err(WireError::Codec("invalid inet address length".into()));
            }
            Ok(Value::Inet {
                family,
                bits,
                addr: bytes[4..].to_vec(),
            })
        }
        oid::INT4RANGE => decode_range(bytes, RangeSubType::Int4),
        oid::INT8RANGE => decode_range(bytes, RangeSubType::Int8),
        oid::TSTZRANGE => decode_range(bytes, RangeSubType::Timestamptz),
        oid::DATERANGE => decode_range(bytes, RangeSubType::Date),
        oid::RECORD => decode_record(bytes),
        oid::BOOL_ARRAY
        | 22 /* INT2VECTOR (uses identical 1D int2 array wire format) */
        | oid::INT2_ARRAY
        | oid::INT4_ARRAY
        | oid::INT8_ARRAY
        | oid::FLOAT4_ARRAY
        | oid::FLOAT8_ARRAY
        | oid::TEXT_ARRAY
        | oid::BYTEA_ARRAY
        | oid::UUID_ARRAY
        | oid::DATE_ARRAY
        | oid::TIME_ARRAY
        | oid::TIMESTAMP_ARRAY
        | oid::TIMESTAMPTZ_ARRAY
        | oid::INTERVAL_ARRAY
        | oid::NUMERIC_ARRAY
        | oid::JSON_ARRAY
        | oid::JSONB_ARRAY
        | oid::INET_ARRAY
        | oid::INT4RANGE_ARRAY
        | oid::INT8RANGE_ARRAY
        | oid::TSTZRANGE_ARRAY
        | oid::DATERANGE_ARRAY
        | oid::RECORD_ARRAY => decode_array(bytes),
        other => {
            // PG enums, citext, text domains, and xml send UTF-8 text even in binary format.
            if let Ok(s) = std::str::from_utf8(bytes) {
                Ok(Value::Text(s.to_owned()))
            } else {
                Err(WireError::Codec(format!(
                    "unsupported PostgreSQL OID {other} in binary decoder"
                )))
            }
        }
    }
}

/// Decode PostgreSQL binary composite/anonymous `RECORD` (OID 2249, E10):
/// `[i32 field_count, (u32 field_oid, i32 field_len, [u8; field_len])*]`.
fn decode_record(bytes: &[u8]) -> Result<Value, WireError> {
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
fn encode_numeric(n: &PgNumeric, buf: &mut BytesMut) {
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
fn decode_numeric(bytes: &[u8]) -> Result<PgNumeric, WireError> {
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
            "1000000000000000000000000000000",
            "-1234567890123456789012345678901234567890.0000000000000001",
            "NaN",
            "Infinity",
            "-Infinity",
        ] {
            let n: PgNumeric = raw.parse().unwrap();
            let mut buf = BytesMut::new();
            encode_value(&Value::Numeric(n.clone()), &mut buf).unwrap();
            let decoded = decode_value(&buf, oid::NUMERIC).unwrap();
            assert_eq!(decoded, Value::Numeric(n));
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
