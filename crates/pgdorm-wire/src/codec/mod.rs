//! PostgreSQL v3 binary wire format encoders and decoders.

use bytes::{BufMut, BytesMut};
use pgdorm_ir::types::oid;
use pgdorm_ir::{RangeSubType, Value};
use postgres_protocol::IsNull;
use uuid::Uuid;

use crate::error::WireError;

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

mod composite;
use composite::{
    decode_array, decode_numeric, decode_range, decode_record, encode_array, encode_numeric,
    encode_range,
};

#[cfg(test)]
mod tests {
    use super::*;
    use pgdorm_ir::{PgNumeric, PgRange, PgType, RangeSubType};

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
