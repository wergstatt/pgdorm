//! Arrow RecordBatch -> PostgreSQL COPY BINARY & COPY TEXT encoders.

use arrow_array::{
    Array, ArrayRef, BinaryArray, BinaryViewArray, BooleanArray, Date32Array, Date64Array,
    Decimal128Array, FixedSizeBinaryArray, Float32Array, Float64Array, Int16Array, Int32Array,
    Int64Array, Int8Array, LargeBinaryArray, LargeListArray, LargeStringArray, ListArray,
    RecordBatch, StringArray, StringViewArray, Time32MillisecondArray, Time32SecondArray,
    Time64MicrosecondArray, Time64NanosecondArray, TimestampMicrosecondArray,
    TimestampMillisecondArray, TimestampNanosecondArray, TimestampSecondArray, UInt16Array,
    UInt32Array, UInt8Array,
};
use arrow_schema::DataType;
use bytes::{BufMut, BytesMut};
use pgdorm_ir::{
    civil_from_pg_days, civil_from_pg_micros, format_inet_addr, PgNumeric, PgType, Value,
    PG_EPOCH_UNIX_DAYS, PG_EPOCH_UNIX_US,
};
use postgres_protocol::IsNull;
use std::net::IpAddr;
use uuid::Uuid;

use crate::codec::encode_value;
use crate::error::WireError;

pub fn arrow_cell_to_value(
    array: &dyn Array,
    row_idx: usize,
    pg_type: &PgType,
) -> Result<Value, WireError> {
    if array.is_null(row_idx) {
        return Ok(Value::Null);
    }
    match pg_type {
        PgType::Bool => {
            let arr = array
                .as_any()
                .downcast_ref::<BooleanArray>()
                .ok_or_else(|| arrow_type_err("Boolean", array))?;
            Ok(Value::Bool(arr.value(row_idx)))
        }
        PgType::Int2 => {
            let v = extract_i64(array, row_idx)?;
            i16::try_from(v)
                .map(Value::Int2)
                .map_err(|_| WireError::Codec(format!("INT2 overflow: {v}")))
        }
        PgType::Int4 => {
            let v = extract_i64(array, row_idx)?;
            i32::try_from(v)
                .map(Value::Int4)
                .map_err(|_| WireError::Codec(format!("INT4 overflow: {v}")))
        }
        PgType::Int8 => Ok(Value::Int8(extract_i64(array, row_idx)?)),
        PgType::Float4 => extract_f32_value(array, row_idx),
        PgType::Float8 => extract_f64_value(array, row_idx),
        PgType::Json => Ok(Value::Json(extract_str(array, row_idx)?)),
        PgType::Jsonb => Ok(Value::Jsonb(extract_str(array, row_idx)?)),
        PgType::Bytea => Ok(Value::Bytea(extract_bytes(array, row_idx)?)),
        PgType::Uuid => extract_uuid_value(array, row_idx),
        PgType::Date => extract_date_value(array, row_idx),
        PgType::Time => extract_time_value(array, row_idx),
        PgType::Timestamp => Ok(Value::TimestampMicros(
            extract_timestamp_us(array, row_idx, false)?.saturating_sub(PG_EPOCH_UNIX_US),
        )),
        PgType::Timestamptz => Ok(Value::TimestamptzMicros(
            extract_timestamp_us(array, row_idx, true)?.saturating_sub(PG_EPOCH_UNIX_US),
        )),
        PgType::Inet => parse_inet_value(&extract_str(array, row_idx)?, false),
        PgType::Cidr => parse_inet_value(&extract_str(array, row_idx)?, true),
        PgType::Numeric { .. } => extract_numeric_value(array, row_idx),
        PgType::Array(inner) => extract_array_value(array, row_idx, inner),
        PgType::Range(_) | PgType::Interval | PgType::Xid | PgType::Record => {
            Err(WireError::Codec(format!(
                "{pg_type:?} columns are not supported in COPY BINARY from Arrow"
            )))
        }
        _ => Ok(Value::Text(extract_str(array, row_idx)?)),
    }
}

macro_rules! downcast_match {
    ($arr:expr, $row:expr, $expected:literal; $($ty:ty => |$v:ident| $body:expr),+ $(,)?) => {{
        let any = $arr.as_any();
        $(if let Some(a) = any.downcast_ref::<$ty>() {
            let $v = a.value($row);
            return Ok($body);
        })+
        Err(arrow_type_err($expected, $arr))
    }};
}

fn extract_f32_value(array: &dyn Array, row_idx: usize) -> Result<Value, WireError> {
    downcast_match!(array, row_idx, "Float32";
        Float32Array => |v| Value::Float4(v),
        Float64Array => |v| Value::Float4(v as f32),
    )
}

fn extract_f64_value(array: &dyn Array, row_idx: usize) -> Result<Value, WireError> {
    if let Some(a) = array.as_any().downcast_ref::<Float64Array>() {
        Ok(Value::Float8(a.value(row_idx)))
    } else if let Some(a) = array.as_any().downcast_ref::<Float32Array>() {
        Ok(Value::Float8(f64::from(a.value(row_idx))))
    } else {
        extract_i64(array, row_idx)
            .map(|i| Value::Float8(i as f64))
            .map_err(|_| arrow_type_err("Float64", array))
    }
}

fn extract_uuid_value(array: &dyn Array, row_idx: usize) -> Result<Value, WireError> {
    if let Some(a) = array.as_any().downcast_ref::<FixedSizeBinaryArray>() {
        let raw: [u8; 16] = a
            .value(row_idx)
            .try_into()
            .map_err(|_| WireError::Codec("UUID FixedSizeBinary must be 16 bytes".into()))?;
        Ok(Value::Uuid(Uuid::from_bytes(raw)))
    } else {
        let s = extract_str(array, row_idx)?;
        Uuid::parse_str(&s)
            .map(Value::Uuid)
            .map_err(|e| WireError::Codec(format!("invalid UUID '{s}': {e}")))
    }
}

fn extract_date_value(array: &dyn Array, row_idx: usize) -> Result<Value, WireError> {
    downcast_match!(array, row_idx, "Date32/Date64";
        Date32Array => |v| Value::DateDays(v - PG_EPOCH_UNIX_DAYS),
        Date64Array => |v| Value::DateDays(v.div_euclid(86_400_000) as i32 - PG_EPOCH_UNIX_DAYS),
    )
}

fn extract_time_value(array: &dyn Array, row_idx: usize) -> Result<Value, WireError> {
    downcast_match!(array, row_idx, "Time32/Time64";
        Time64MicrosecondArray => |v| Value::TimeMicros(v),
        Time64NanosecondArray => |v| Value::TimeMicros(v.div_euclid(1_000)),
        Time32MillisecondArray => |v| Value::TimeMicros(i64::from(v) * 1_000),
        Time32SecondArray => |v| Value::TimeMicros(i64::from(v) * 1_000_000),
    )
}

fn extract_numeric_value(array: &dyn Array, row_idx: usize) -> Result<Value, WireError> {
    if let Some(a) = array.as_any().downcast_ref::<Decimal128Array>() {
        let DataType::Decimal128(_, scale) = a.data_type() else {
            unreachable!();
        };
        if *scale < 0 {
            return Err(WireError::Codec(
                "negative Decimal128 scale unsupported".into(),
            ));
        }
        Ok(Value::Numeric(PgNumeric::from_i128_with_scale(
            a.value(row_idx),
            *scale as u32,
        )))
    } else if let Ok(s) = extract_str(array, row_idx) {
        let n: PgNumeric = s
            .parse()
            .map_err(|e| WireError::Codec(format!("invalid Decimal '{s}': {e}")))?;
        Ok(Value::Numeric(n))
    } else if let Ok(i) = extract_i64(array, row_idx) {
        Ok(Value::Numeric(PgNumeric::from_i64(i)))
    } else {
        Err(arrow_type_err("Decimal128/String", array))
    }
}

fn extract_array_value(
    array: &dyn Array,
    row_idx: usize,
    inner: &PgType,
) -> Result<Value, WireError> {
    let child_array: ArrayRef = if let Some(a) = array.as_any().downcast_ref::<ListArray>() {
        a.value(row_idx)
    } else if let Some(a) = array.as_any().downcast_ref::<LargeListArray>() {
        a.value(row_idx)
    } else {
        return Err(arrow_type_err("List", array));
    };
    let mut items = Vec::with_capacity(child_array.len());
    for i in 0..child_array.len() {
        items.push(arrow_cell_to_value(child_array.as_ref(), i, inner)?);
    }
    Ok(Value::Array(inner.clone(), items))
}

fn extract_timestamp_us(
    array: &dyn Array,
    row_idx: usize,
    require_tz: bool,
) -> Result<i64, WireError> {
    if require_tz && matches!(array.data_type(), DataType::Timestamp(_, None)) {
        return Err(WireError::Codec(
            "TIMESTAMPTZ requires a timezone-aware Arrow Timestamp array".into(),
        ));
    }
    downcast_match!(array, row_idx, "Timestamp";
        TimestampMicrosecondArray => |v| v,
        TimestampMillisecondArray => |v| v.saturating_mul(1_000),
        TimestampSecondArray => |v| v.saturating_mul(1_000_000),
        TimestampNanosecondArray => |v| v.div_euclid(1_000),
    )
}

fn parse_inet_value(raw: &str, is_cidr: bool) -> Result<Value, WireError> {
    let (ip_part, prefix_opt) = match raw.split_once('/') {
        Some((ip, p)) => (ip, Some(p)),
        None => (raw, None),
    };
    let ip: IpAddr = ip_part
        .parse()
        .map_err(|e| WireError::Codec(format!("invalid INET '{raw}': {e}")))?;
    let (family, default_bits, addr) = match ip {
        IpAddr::V4(v4) => (2u8, 32u8, v4.octets().to_vec()),
        IpAddr::V6(v6) => (3u8, 128u8, v6.octets().to_vec()),
    };
    let bits = match prefix_opt {
        Some(p) => p
            .parse::<u8>()
            .map_err(|e| WireError::Codec(format!("invalid INET prefix '{raw}': {e}")))?,
        None => default_bits,
    };
    if is_cidr {
        Ok(Value::Cidr { family, bits, addr })
    } else {
        Ok(Value::Inet { family, bits, addr })
    }
}

fn extract_i64(array: &dyn Array, row_idx: usize) -> Result<i64, WireError> {
    downcast_match!(array, row_idx, "Integer";
        Int64Array => |v| v,
        Int32Array => |v| i64::from(v),
        Int16Array => |v| i64::from(v),
        Int8Array => |v| i64::from(v),
        UInt32Array => |v| i64::from(v),
        UInt16Array => |v| i64::from(v),
        UInt8Array => |v| i64::from(v),
    )
}

fn extract_str(array: &dyn Array, row_idx: usize) -> Result<String, WireError> {
    downcast_match!(array, row_idx, "Utf8/Utf8View/LargeUtf8";
        StringViewArray => |v| v.to_owned(),
        StringArray => |v| v.to_owned(),
        LargeStringArray => |v| v.to_owned(),
    )
}

fn extract_bytes(array: &dyn Array, row_idx: usize) -> Result<Vec<u8>, WireError> {
    downcast_match!(array, row_idx, "Binary/BinaryView";
        BinaryViewArray => |v| v.to_vec(),
        BinaryArray => |v| v.to_vec(),
        LargeBinaryArray => |v| v.to_vec(),
    )
}

fn arrow_type_err(expected: &str, array: &dyn Array) -> WireError {
    WireError::Codec(format!(
        "expected Arrow {expected} array, got {:?}",
        array.data_type()
    ))
}

/// Encode an Arrow `RecordBatch` into PostgreSQL `COPY BINARY` tuple frames (without header/trailer).
pub fn encode_batch_copy_binary(
    batch: &RecordBatch,
    col_types: &[PgType],
    out: &mut BytesMut,
) -> Result<(), WireError> {
    let ncols = col_types.len();
    if batch.num_columns() != ncols {
        return Err(WireError::Codec(format!(
            "Arrow batch has {} columns, expected {ncols}",
            batch.num_columns()
        )));
    }
    let mut cell_buf = BytesMut::new();
    for row_idx in 0..batch.num_rows() {
        out.put_i16(ncols as i16);
        for (col_idx, ty) in col_types.iter().enumerate() {
            let val = arrow_cell_to_value(batch.column(col_idx).as_ref(), row_idx, ty)?;
            cell_buf.clear();
            match encode_value(&val, &mut cell_buf)? {
                IsNull::Yes => out.put_i32(-1),
                IsNull::No => {
                    out.put_i32(cell_buf.len() as i32);
                    out.put_slice(&cell_buf);
                }
            }
        }
    }
    Ok(())
}

/// Encode an Arrow `RecordBatch` into PostgreSQL `COPY TEXT` lines (for `ON_ERROR ignore|set_null`).
///
/// String columns are passed through verbatim so intentionally malformed strings (e.g. `"bad-int"`
/// into an `INT8` column) let PostgreSQL's `ON_ERROR ignore|set_null` exercise server-side handling.
pub fn encode_batch_copy_text(
    batch: &RecordBatch,
    col_types: &[PgType],
    out: &mut BytesMut,
) -> Result<(), WireError> {
    let ncols = col_types.len();
    if batch.num_columns() != ncols {
        return Err(WireError::Codec(format!(
            "Arrow batch has {} columns, expected {ncols}",
            batch.num_columns()
        )));
    }
    for row_idx in 0..batch.num_rows() {
        for (col_idx, ty) in col_types.iter().enumerate() {
            if col_idx > 0 {
                out.put_u8(b'\t');
            }
            let col = batch.column(col_idx);
            if col.is_null(row_idx) {
                out.put_slice(b"\\N");
                continue;
            }
            // If the Arrow column is already string-typed, send its raw text directly so PG's
            // `ON_ERROR ignore|set_null` can handle bad cast literals on the server side!
            if let Ok(raw) = extract_str(col.as_ref(), row_idx) {
                write_copy_text_escaped(&raw, out);
                continue;
            }
            let val = arrow_cell_to_value(col.as_ref(), row_idx, ty)?;
            let text = value_to_pg_text(&val)?;
            write_copy_text_escaped(&text, out);
        }
        out.put_u8(b'\n');
    }
    Ok(())
}

fn format_inet_text(family: u8, bits: u8, addr: &[u8], is_cidr: bool) -> Result<String, WireError> {
    format_inet_addr(family, bits, addr, is_cidr)
        .ok_or_else(|| WireError::Codec("invalid INET/CIDR address".into()))
}

fn format_pg_array_text(items: &[Value]) -> Result<String, WireError> {
    let mut s = String::from("{");
    for (i, item) in items.iter().enumerate() {
        if i > 0 {
            s.push(',');
        }
        match item {
            Value::Null => s.push_str("NULL"),
            other => {
                let inner = value_to_pg_text(other)?;
                s.push('"');
                for ch in inner.chars() {
                    if ch == '"' || ch == '\\' {
                        s.push('\\');
                    }
                    s.push(ch);
                }
                s.push('"');
            }
        }
    }
    s.push('}');
    Ok(s)
}

pub(crate) fn value_to_pg_text(val: &Value) -> Result<String, WireError> {
    match val {
        Value::Null => Ok("\\N".to_owned()),
        Value::Bool(b) => Ok(if *b { "t" } else { "f" }.to_owned()),
        Value::Int2(v) => Ok(v.to_string()),
        Value::Int4(v) => Ok(v.to_string()),
        Value::Int8(v) => Ok(v.to_string()),
        Value::Float4(v) => Ok(v.to_string()),
        Value::Float8(v) => Ok(v.to_string()),
        Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => Ok(s.clone()),
        Value::Inet { family, bits, addr } => format_inet_text(*family, *bits, addr, false),
        Value::Cidr { family, bits, addr } => format_inet_text(*family, *bits, addr, true),
        Value::Uuid(u) => Ok(u.to_string()),
        Value::Numeric(d) => Ok(d.to_string()),
        Value::Bytea(b) => {
            let mut s = String::with_capacity(2 + b.len() * 2);
            s.push_str("\\x");
            for byte in b {
                let _ = std::fmt::Write::write_fmt(&mut s, format_args!("{byte:02x}"));
            }
            Ok(s)
        }
        Value::DateDays(i32::MAX)
        | Value::TimestampMicros(i64::MAX)
        | Value::TimestamptzMicros(i64::MAX) => Ok("infinity".to_owned()),
        Value::DateDays(i32::MIN)
        | Value::TimestampMicros(i64::MIN)
        | Value::TimestamptzMicros(i64::MIN) => Ok("-infinity".to_owned()),
        Value::DateDays(days) => {
            let (y, m, d) = civil_from_pg_days(*days);
            Ok(format!("{y:04}-{m:02}-{d:02}"))
        }
        Value::TimeMicros(us) => {
            let total_s = us.div_euclid(1_000_000);
            let rem_us = us.rem_euclid(1_000_000);
            Ok(format!(
                "{:02}:{:02}:{:02}.{rem_us:06}",
                total_s / 3600,
                (total_s % 3600) / 60,
                total_s % 60,
            ))
        }
        Value::TimestampMicros(pg_us) | Value::TimestamptzMicros(pg_us) => {
            let (y, mo, d, h, m, s, rem_us) = civil_from_pg_micros(*pg_us)
                .ok_or_else(|| WireError::Codec("TIMESTAMP out of range".into()))?;
            let tz = if matches!(val, Value::TimestamptzMicros(_)) {
                "+00"
            } else {
                ""
            };
            Ok(format!(
                "{y:04}-{mo:02}-{d:02} {h:02}:{m:02}:{s:02}.{rem_us:06}{tz}"
            ))
        }
        Value::Interval {
            months,
            days,
            micros,
        } => Ok(format!("{months} mon {days} day {micros} us")),
        Value::Array(_, items) => format_pg_array_text(items),
        Value::Range(_, r) => {
            if r.empty {
                return Ok("empty".to_owned());
            }
            let lo = r
                .lower
                .as_deref()
                .map(value_to_pg_text)
                .transpose()?
                .unwrap_or_default();
            let hi = r
                .upper
                .as_deref()
                .map(value_to_pg_text)
                .transpose()?
                .unwrap_or_default();
            Ok(format!(
                "{}{lo},{hi}{}",
                if r.lower_inc { '[' } else { '(' },
                if r.upper_inc { ']' } else { ')' },
            ))
        }
        Value::Record(_) => Err(WireError::Codec("Record unsupported in COPY TEXT".into())),
    }
}

fn write_copy_text_escaped(s: &str, out: &mut BytesMut) {
    for b in s.as_bytes() {
        match b {
            b'\\' => out.put_slice(b"\\\\"),
            b'\t' => out.put_slice(b"\\t"),
            b'\n' => out.put_slice(b"\\n"),
            b'\r' => out.put_slice(b"\\r"),
            _ => out.put_u8(*b),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_schema::{Field, Schema, TimeUnit};
    use std::sync::Arc;

    #[test]
    fn encodes_arrow_copy_binary_for_scalars_cidr_numeric_and_lists() {
        let u = Uuid::from_u128(0x0195_1234_5678_7abc_8def_0123_4567_89ab);
        let schema = Arc::new(Schema::new(vec![
            Field::new("b", DataType::Boolean, true),
            Field::new("i2", DataType::Int16, true),
            Field::new("i4", DataType::Int32, true),
            Field::new("i8", DataType::Int64, true),
            Field::new("f4", DataType::Float32, true),
            Field::new("f8", DataType::Float64, true),
            Field::new("txt", DataType::Utf8View, true),
            Field::new("bin", DataType::BinaryView, true),
            Field::new("uid", DataType::FixedSizeBinary(16), true),
            Field::new("dt", DataType::Date32, true),
            Field::new("tm", DataType::Time64(TimeUnit::Microsecond), true),
            Field::new("ts", DataType::Timestamp(TimeUnit::Microsecond, None), true),
            Field::new("ip", DataType::Utf8, true),
            Field::new("net", DataType::Utf8, true),
            Field::new("dec", DataType::Decimal128(10, 2), true),
        ]));
        let dec = Decimal128Array::from(vec![Some(1250), None])
            .with_precision_and_scale(10, 2)
            .unwrap();
        let batch = RecordBatch::try_new(
            schema,
            vec![
                Arc::new(BooleanArray::from(vec![Some(true), None])),
                Arc::new(Int16Array::from(vec![Some(7), None])),
                Arc::new(Int32Array::from(vec![Some(42), None])),
                Arc::new(Int64Array::from(vec![Some(99), None])),
                Arc::new(Float32Array::from(vec![Some(1.5), None])),
                Arc::new(Float64Array::from(vec![Some(2.25), None])),
                Arc::new(StringViewArray::from(vec![Some("hello"), None])),
                Arc::new(BinaryViewArray::from(vec![Some(&b"\xde\xad"[..]), None])),
                Arc::new(
                    FixedSizeBinaryArray::try_from_sparse_iter_with_size(
                        vec![Some(u.as_bytes().as_slice()), None].into_iter(),
                        16,
                    )
                    .unwrap(),
                ),
                Arc::new(Date32Array::from(vec![Some(PG_EPOCH_UNIX_DAYS), None])),
                Arc::new(Time64MicrosecondArray::from(vec![
                    Some(3_600_000_000),
                    None,
                ])),
                Arc::new(TimestampMicrosecondArray::from(vec![
                    Some(PG_EPOCH_UNIX_US),
                    None,
                ])),
                Arc::new(StringArray::from(vec![Some("10.0.0.1/24"), None])),
                Arc::new(StringArray::from(vec![Some("2001:db8::/32"), None])),
                Arc::new(dec),
            ],
        )
        .unwrap();
        let types = vec![
            PgType::Bool,
            PgType::Int2,
            PgType::Int4,
            PgType::Int8,
            PgType::Float4,
            PgType::Float8,
            PgType::Text,
            PgType::Bytea,
            PgType::Uuid,
            PgType::Date,
            PgType::Time,
            PgType::Timestamp,
            PgType::Inet,
            PgType::Cidr,
            PgType::Numeric {
                precision: Some(10),
                scale: Some(2),
            },
        ];
        let mut out = BytesMut::new();
        encode_batch_copy_binary(&batch, &types, &mut out).unwrap();
        assert_eq!(i16::from_be_bytes([out[0], out[1]]), types.len() as i16);
        assert!(out.len() > 80);

        let mut bad = BytesMut::new();
        assert!(encode_batch_copy_binary(&batch, &types[..1], &mut bad).is_err());
    }

    #[test]
    fn encodes_copy_text_with_escaping_nulls_cidr_and_infinities() {
        let schema = Arc::new(Schema::new(vec![
            Field::new("id", DataType::Int64, true),
            Field::new("note", DataType::Utf8, true),
            Field::new("flag", DataType::Boolean, true),
        ]));
        let batch = RecordBatch::try_new(
            schema,
            vec![
                Arc::new(Int64Array::from(vec![Some(1), None])),
                Arc::new(StringArray::from(vec![Some("a\\b\tc\nd\re"), None])),
                Arc::new(BooleanArray::from(vec![Some(false), Some(true)])),
            ],
        )
        .unwrap();
        let types = vec![PgType::Int8, PgType::Text, PgType::Bool];
        let mut out = BytesMut::new();
        encode_batch_copy_text(&batch, &types, &mut out).unwrap();
        assert_eq!(
            std::str::from_utf8(&out).unwrap(),
            "1\ta\\\\b\\tc\\nd\\re\tf\n\\N\t\\N\tt\n"
        );

        assert_eq!(
            value_to_pg_text(&Value::DateDays(i32::MAX)).unwrap(),
            "infinity"
        );
        assert_eq!(
            value_to_pg_text(&Value::DateDays(i32::MIN)).unwrap(),
            "-infinity"
        );
        assert_eq!(value_to_pg_text(&Value::DateDays(0)).unwrap(), "2000-01-01");
        assert_eq!(
            value_to_pg_text(&Value::TimestampMicros(i64::MAX)).unwrap(),
            "infinity"
        );
        assert_eq!(
            value_to_pg_text(&Value::TimestampMicros(i64::MIN)).unwrap(),
            "-infinity"
        );
        assert_eq!(
            value_to_pg_text(&Value::TimestampMicros(0)).unwrap(),
            "2000-01-01 00:00:00.000000"
        );
    }

    #[test]
    fn formats_inet_cidr_bytea_array_and_rejects_invalid_values() {
        let v4_inet = Value::Inet {
            family: 2,
            bits: 32,
            addr: vec![192, 0, 2, 1],
        };
        let v4_cidr = Value::Cidr {
            family: 2,
            bits: 32,
            addr: vec![192, 0, 2, 1],
        };
        let v6_inet = Value::Inet {
            family: 3,
            bits: 128,
            addr: std::net::Ipv6Addr::LOCALHOST.octets().to_vec(),
        };
        let v6_cidr = Value::Cidr {
            family: 3,
            bits: 128,
            addr: std::net::Ipv6Addr::LOCALHOST.octets().to_vec(),
        };
        assert_eq!(value_to_pg_text(&v4_inet).unwrap(), "192.0.2.1");
        assert_eq!(value_to_pg_text(&v4_cidr).unwrap(), "192.0.2.1/32");
        assert_eq!(value_to_pg_text(&v6_inet).unwrap(), "::1");
        assert_eq!(value_to_pg_text(&v6_cidr).unwrap(), "::1/128");
        assert!(format_inet_text(9, 24, &[1, 2, 3, 4], true).is_err());

        assert_eq!(
            value_to_pg_text(&Value::Bytea(vec![0xde, 0xad])).unwrap(),
            "\\xdead"
        );
        assert_eq!(
            value_to_pg_text(&Value::Array(
                PgType::Text,
                vec![Value::Text("a\"\\b".into()), Value::Null]
            ))
            .unwrap(),
            "{\"a\\\"\\\\b\",NULL}"
        );
        assert!(parse_inet_value("10.0.0.0/8", true).is_ok());
        assert!(parse_inet_value("10.0.0.1", false).is_ok());
        assert!(parse_inet_value("not-an-ip", true).is_err());
        assert!(parse_inet_value("10.0.0.1/bad", false).is_err());
    }
}
