//! PostgreSQL v3 binary wire format encoders and decoders.

use bytes::{BufMut, BytesMut};
use pgdorm_ir::types::oid;
use pgdorm_ir::{RangeSubType, Value};
use postgres_protocol::IsNull;
use uuid::Uuid;

use crate::error::WireError;

const fn is_array_oid(pg_oid: u32) -> bool {
    matches!(
        pg_oid,
        22 | oid::BOOL_ARRAY
            | oid::INT2_ARRAY
            | oid::INT4_ARRAY
            | oid::INT8_ARRAY
            | oid::FLOAT4_ARRAY
            | oid::FLOAT8_ARRAY
            | oid::TEXT_ARRAY
            | oid::BPCHAR_ARRAY
            | oid::VARCHAR_ARRAY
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
            | oid::CIDR_ARRAY
            | oid::MACADDR_ARRAY
            | oid::MACADDR8_ARRAY
            | oid::OID_ARRAY
            | oid::OID8_ARRAY
            | oid::XID8_ARRAY
            | oid::PG_LSN_ARRAY
            | oid::TID_ARRAY
            | oid::INT4RANGE_ARRAY
            | oid::INT8RANGE_ARRAY
            | oid::NUMRANGE_ARRAY
            | oid::TSRANGE_ARRAY
            | oid::TSTZRANGE_ARRAY
            | oid::DATERANGE_ARRAY
            | oid::RECORD_ARRAY
    )
}

/// Return true iff `pg_oid` has a native binary decoder in `decode_value`.
/// Columns with unknown/extension OIDs fall back to PostgreSQL text format (`format = 0`, E1).
pub const fn is_binary_supported_oid(pg_oid: u32) -> bool {
    is_array_oid(pg_oid)
        || matches!(
            pg_oid,
            oid::BOOL
                | 2278
                | oid::INT2
                | oid::INT4
                | oid::OID
                | oid::OID8
                | oid::XID
                | oid::XID8
                | oid::CID
                | oid::PG_LSN
                | oid::TID
                | 18
                | oid::INT8
                | oid::FLOAT4
                | oid::FLOAT8
                | oid::TEXT
                | 19
                | 1042
                | 1043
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
                | oid::MACADDR
                | oid::MACADDR8
                | oid::TSVECTOR
                | oid::INT4RANGE
                | oid::INT8RANGE
                | oid::NUMRANGE
                | oid::TSRANGE
                | oid::TSTZRANGE
                | oid::DATERANGE
                | oid::RECORD
        )
}

/// Encode a `Value` into PostgreSQL binary wire format.
pub fn encode_value(value: &Value, buf: &mut BytesMut) -> Result<IsNull, WireError> {
    match value {
        Value::Null => return Ok(IsNull::Yes),
        Value::Bool(b) => buf.put_u8(u8::from(*b)),
        Value::Int2(v) => buf.put_i16(*v),
        Value::Int4(v) | Value::DateDays(v) => buf.put_i32(*v),
        Value::Int8(v)
        | Value::TimeMicros(v)
        | Value::TimestampMicros(v)
        | Value::TimestamptzMicros(v) => buf.put_i64(*v),
        Value::Float4(v) => buf.put_f32(*v),
        Value::Float8(v) => buf.put_f64(*v),
        Value::Text(s) | Value::Json(s) => buf.put_slice(s.as_bytes()),
        Value::Bytea(b) => buf.put_slice(b),
        Value::Uuid(u) => buf.put_slice(u.as_bytes()),
        Value::Interval {
            micros,
            days,
            months,
        } => {
            buf.put_i64(*micros);
            buf.put_i32(*days);
            buf.put_i32(*months);
        }
        Value::Numeric(n) => encode_numeric(n, buf)?,
        Value::Jsonb(s) => {
            buf.put_u8(1); // PostgreSQL binary JSONB version byte = 1
            buf.put_slice(s.as_bytes());
        }
        Value::Inet { family, bits, addr } | Value::Cidr { family, bits, addr } => {
            buf.put_u8(*family);
            buf.put_u8(*bits);
            buf.put_u8(u8::from(matches!(value, Value::Cidr { .. })));
            buf.put_u8(addr.len() as u8);
            buf.put_slice(addr);
        }
        Value::Range(_, range) => encode_range(range, buf)?,
        Value::Array(elem_ty, items) => encode_array(elem_ty, items, buf)?,
        Value::Oid8(v) | Value::Xid8(v) | Value::PgLsn(v) => buf.put_u64(*v),
        Value::Tid(block, offset) => {
            buf.put_u32(*block);
            buf.put_u16(*offset);
        }
        Value::Record(_) => {
            return Err(WireError::Codec(
                "encoding anonymous RECORD bind parameters is not supported".into(),
            ));
        }
    }
    Ok(IsNull::No)
}

fn read_fixed<const N: usize>(bytes: &[u8], label: &str) -> Result<[u8; N], WireError> {
    bytes
        .try_into()
        .map_err(|_| WireError::Codec(format!("invalid {label} length")))
}

fn decode_utf8(bytes: &[u8], label: &str) -> Result<String, WireError> {
    std::str::from_utf8(bytes)
        .map(str::to_owned)
        .map_err(|e| WireError::Codec(format!("invalid UTF-8 {label}: {e}")))
}

fn decode_interval(bytes: &[u8]) -> Result<Value, WireError> {
    let [m0, m1, m2, m3, m4, m5, m6, m7, d0, d1, d2, d3, mo0, mo1, mo2, mo3] =
        read_fixed::<16>(bytes, "interval")?;
    Ok(Value::Interval {
        micros: i64::from_be_bytes([m0, m1, m2, m3, m4, m5, m6, m7]),
        days: i32::from_be_bytes([d0, d1, d2, d3]),
        months: i32::from_be_bytes([mo0, mo1, mo2, mo3]),
    })
}

fn decode_jsonb(bytes: &[u8]) -> Result<Value, WireError> {
    if bytes.is_empty() || bytes[0] != 1 {
        return Err(WireError::Codec("unsupported JSONB binary version".into()));
    }
    Ok(Value::Jsonb(decode_utf8(&bytes[1..], "jsonb")?))
}

fn decode_inet(bytes: &[u8], is_cidr: bool) -> Result<Value, WireError> {
    if bytes.len() < 4 {
        return Err(WireError::Codec("inet header truncated".into()));
    }
    let family = bytes[0];
    let bits = bytes[1];
    let addr_len = bytes[3] as usize;
    if bytes.len() != 4 + addr_len || (addr_len != 4 && addr_len != 16) {
        return Err(WireError::Codec("invalid inet address length".into()));
    }
    let addr = bytes[4..].to_vec();
    if is_cidr {
        Ok(Value::Cidr { family, bits, addr })
    } else {
        Ok(Value::Inet { family, bits, addr })
    }
}

fn decode_pg_char(bytes: &[u8]) -> Result<Value, WireError> {
    let [b] = read_fixed::<1>(bytes, "pg_catalog char")?;
    if b == 0 {
        Ok(Value::Text(String::new()))
    } else {
        Ok(Value::Text(String::from(b as char)))
    }
}

fn decode_macaddr<const N: usize>(bytes: &[u8], label: &str) -> Result<Value, WireError> {
    let raw = read_fixed::<N>(bytes, label)?;
    let mut out = String::with_capacity(N * 3 - 1);
    for (i, b) in raw.iter().enumerate() {
        if i > 0 {
            out.push(':');
        }
        let _ = std::fmt::Write::write_fmt(&mut out, format_args!("{b:02x}"));
    }
    Ok(Value::Text(out))
}

fn push_tsvector_lexeme(out: &mut String, lex: &str) {
    out.push('\'');
    for ch in lex.chars() {
        if ch == '\'' {
            out.push_str("''");
        } else if ch == '\\' {
            out.push_str("\\\\");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
}

fn decode_tsvector(bytes: &[u8]) -> Result<Value, WireError> {
    if bytes.len() < 4 {
        return Err(WireError::Codec("tsvector header truncated".into()));
    }
    let n_lexemes = u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]) as usize;
    let remaining = bytes.len() - 4;
    if n_lexemes
        .checked_mul(3)
        .is_none_or(|min_bytes| min_bytes > remaining)
    {
        return Err(WireError::Codec(format!(
            "tsvector lexeme count {n_lexemes} exceeds remaining {remaining} bytes"
        )));
    }
    let mut pos = 4usize;
    let mut out = String::new();
    for i in 0..n_lexemes {
        let nul = bytes[pos..]
            .iter()
            .position(|&b| b == 0)
            .ok_or_else(|| WireError::Codec("tsvector lexeme missing NUL".into()))?;
        let lex = std::str::from_utf8(&bytes[pos..pos + nul])
            .map_err(|e| WireError::Codec(format!("invalid UTF-8 tsvector: {e}")))?;
        pos += nul + 1;
        if pos.checked_add(2).is_none_or(|end| end > bytes.len()) {
            return Err(WireError::Codec("tsvector pos count truncated".into()));
        }
        let n_pos = u16::from_be_bytes([bytes[pos], bytes[pos + 1]]) as usize;
        pos += 2;
        if n_pos
            .checked_mul(2)
            .and_then(|n| pos.checked_add(n))
            .is_none_or(|end| end > bytes.len())
        {
            return Err(WireError::Codec("tsvector positions truncated".into()));
        }
        if i > 0 {
            out.push(' ');
        }
        push_tsvector_lexeme(&mut out, lex);
        for p_idx in 0..n_pos {
            let raw = u16::from_be_bytes([bytes[pos], bytes[pos + 1]]);
            pos += 2;
            out.push(if p_idx == 0 { ':' } else { ',' });
            let _ = std::fmt::Write::write_fmt(&mut out, format_args!("{}", raw & 0x3FFF));
            match raw >> 14 {
                3 => out.push('A'),
                2 => out.push('B'),
                1 => out.push('C'),
                _ => {}
            }
        }
    }
    Ok(Value::Text(out))
}

/// Decode a PostgreSQL binary wire slice using the column's OID.
pub fn decode_value(bytes: &[u8], pg_oid: u32) -> Result<Value, WireError> {
    match pg_oid {
        oid::BOOL => Ok(Value::Bool(read_fixed::<1>(bytes, "bool")?[0] != 0)),
        2278 /* VOID */ => Ok(Value::Null),
        oid::INT2 => Ok(Value::Int2(i16::from_be_bytes(read_fixed(bytes, "int2")?))),
        oid::INT4 => Ok(Value::Int4(i32::from_be_bytes(read_fixed(bytes, "int4")?))),
        oid::OID | oid::XID | oid::CID => Ok(Value::Int8(i64::from(u32::from_be_bytes(
            read_fixed(bytes, "oid/xid")?,
        )))),
        oid::OID8 => Ok(Value::Oid8(u64::from_be_bytes(read_fixed(bytes, "oid8")?))),
        oid::XID8 => Ok(Value::Xid8(u64::from_be_bytes(read_fixed(bytes, "xid8")?))),
        oid::PG_LSN => Ok(Value::PgLsn(u64::from_be_bytes(read_fixed(
            bytes, "pg_lsn",
        )?))),
        oid::TID => {
            let raw = read_fixed::<6>(bytes, "tid")?;
            Ok(Value::Tid(
                u32::from_be_bytes([raw[0], raw[1], raw[2], raw[3]]),
                u16::from_be_bytes([raw[4], raw[5]]),
            ))
        }
        18 /* "char" (internal 1-byte pg_catalog enum tag) */ => decode_pg_char(bytes),
        oid::INT8 => Ok(Value::Int8(i64::from_be_bytes(read_fixed(bytes, "int8")?))),
        oid::FLOAT4 => Ok(Value::Float4(f32::from_be_bytes(read_fixed(
            bytes, "float4",
        )?))),
        oid::FLOAT8 => Ok(Value::Float8(f64::from_be_bytes(read_fixed(
            bytes, "float8",
        )?))),
        oid::TEXT | 19 /* NAME */ | 1042 /* BPCHAR */ | 1043 /* VARCHAR */ => {
            Ok(Value::Text(decode_utf8(bytes, "text")?))
        }
        oid::JSON => Ok(Value::Json(decode_utf8(bytes, "json")?)),
        oid::BYTEA => Ok(Value::Bytea(bytes.to_vec())),
        oid::UUID => Ok(Value::Uuid(Uuid::from_bytes(read_fixed(bytes, "uuid")?))),
        oid::DATE => Ok(Value::DateDays(i32::from_be_bytes(read_fixed(
            bytes, "date",
        )?))),
        oid::TIME => Ok(Value::TimeMicros(i64::from_be_bytes(read_fixed(
            bytes, "time",
        )?))),
        oid::TIMESTAMP => Ok(Value::TimestampMicros(i64::from_be_bytes(read_fixed(
            bytes,
            "timestamp",
        )?))),
        oid::TIMESTAMPTZ => Ok(Value::TimestamptzMicros(i64::from_be_bytes(read_fixed(
            bytes,
            "timestamptz",
        )?))),
        oid::INTERVAL => decode_interval(bytes),
        oid::NUMERIC => decode_numeric(bytes).map(Value::Numeric),
        oid::JSONB => decode_jsonb(bytes),
        oid::INET => decode_inet(bytes, false),
        oid::CIDR => decode_inet(bytes, true),
        oid::MACADDR => decode_macaddr::<6>(bytes, "macaddr"),
        oid::MACADDR8 => decode_macaddr::<8>(bytes, "macaddr8"),
        oid::TSVECTOR => decode_tsvector(bytes),
        oid::INT4RANGE => decode_range(bytes, RangeSubType::Int4),
        oid::INT8RANGE => decode_range(bytes, RangeSubType::Int8),
        oid::NUMRANGE => decode_range(bytes, RangeSubType::Numeric),
        oid::TSRANGE => decode_range(bytes, RangeSubType::Timestamp),
        oid::TSTZRANGE => decode_range(bytes, RangeSubType::Timestamptz),
        oid::DATERANGE => decode_range(bytes, RangeSubType::Date),
        oid::RECORD => decode_record(bytes),
        id if is_array_oid(id) => decode_array(bytes),
        other => {
            // PG enums, citext, text domains, and xml send UTF-8 text even in binary format.
            std::str::from_utf8(bytes)
                .map(|s| Value::Text(s.to_owned()))
                .map_err(|_| {
                    WireError::Codec(format!(
                        "unsupported PostgreSQL OID {other} in binary decoder"
                    ))
                })
        }
    }
}

mod array;
mod composite;
use array::{decode_array, encode_array};
use composite::{decode_numeric, decode_range, decode_record, encode_numeric, encode_range};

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

    #[test]
    fn cidr_and_infinity_binary_roundtrip_and_errors() {
        for cidr in [
            Value::Cidr {
                family: 2,
                bits: 24,
                addr: vec![10, 20, 30, 0],
            },
            Value::Cidr {
                family: 3,
                bits: 48,
                addr: std::net::Ipv6Addr::new(0x2001, 0x0db8, 0xabcd, 0, 0, 0, 0, 0)
                    .octets()
                    .to_vec(),
            },
        ] {
            let mut buf = BytesMut::new();
            encode_value(&cidr, &mut buf).unwrap();
            assert_eq!(buf[2], 1, "CIDR wire flag must be 1");
            assert_eq!(decode_value(&buf, oid::CIDR).unwrap(), cidr);
        }

        for (val, pg_oid) in [
            (Value::DateDays(i32::MAX), oid::DATE),
            (Value::DateDays(i32::MIN), oid::DATE),
            (Value::TimestampMicros(i64::MAX), oid::TIMESTAMP),
            (Value::TimestampMicros(i64::MIN), oid::TIMESTAMP),
            (Value::TimestamptzMicros(i64::MAX), oid::TIMESTAMPTZ),
            (Value::TimestamptzMicros(i64::MIN), oid::TIMESTAMPTZ),
        ] {
            let mut buf = BytesMut::new();
            encode_value(&val, &mut buf).unwrap();
            assert_eq!(decode_value(&buf, pg_oid).unwrap(), val);
        }

        assert!(decode_value(&[2, 24], oid::CIDR).is_err());
        assert!(decode_value(&[2, 24, 1, 3, 1, 2, 3], oid::CIDR).is_err());
    }

    #[test]
    fn range_bound_negative_length_and_numeric_ndigits_limit_return_codec_error() {
        // Negative range-bound length (-1 = 0xFFFF_FFFF) must fail cleanly without release wraparound panic.
        let neg_bound = [0x02u8, 0xFF, 0xFF, 0xFF, 0xFF];
        let err = decode_value(&neg_bound, oid::INT4RANGE).unwrap_err();
        assert!(
            matches!(err, WireError::Codec(ref m) if m.contains("negative range bound length"))
        );

        // Truncated range-bound payload returns Codec error cleanly.
        let trunc_bound = [0x02u8, 0x00, 0x00, 0x00, 0x08, 1, 2];
        let err2 = decode_value(&trunc_bound, oid::INT4RANGE).unwrap_err();
        assert!(matches!(err2, WireError::Codec(ref m) if m.contains("truncated")));

        // NUMERIC with > i16::MAX (32767) base-10000 digits must return Codec error, not truncate u16.
        let too_wide = Value::Numeric(PgNumeric::Finite {
            negative: false,
            weight: 0,
            dscale: 0,
            digits: vec![1u16; usize::from(i16::MAX as u16) + 1],
        });
        let mut buf = BytesMut::new();
        let num_err = encode_value(&too_wide, &mut buf).err().unwrap();
        assert!(matches!(num_err, WireError::Codec(ref m) if m.contains("int16 limit")));
    }
}
