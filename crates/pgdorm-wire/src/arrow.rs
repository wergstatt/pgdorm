//! Direct PostgreSQL binary <-> Apache Arrow `RecordBatch` conversion (`Utf8View`, `Decimal128`, `List`).

use std::sync::Arc;

use arrow_array::builder::{
    BinaryViewBuilder, BooleanBuilder, Decimal128Builder, Float64Builder, Int16Builder,
    Int32Builder, Int64Builder, ListBuilder, StringViewBuilder, TimestampMicrosecondBuilder,
};
use arrow_array::{
    Array, ArrayRef, BinaryArray, BinaryViewArray, BooleanArray, Decimal128Array,
    FixedSizeBinaryArray, Float32Array, Float64Array, Int16Array, Int32Array, Int64Array,
    Int8Array, LargeBinaryArray, LargeListArray, LargeStringArray, ListArray, RecordBatch,
    StringArray, StringViewArray, TimestampMicrosecondArray, TimestampMillisecondArray,
    TimestampNanosecondArray, TimestampSecondArray, UInt16Array, UInt32Array, UInt8Array,
};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use bytes::{BufMut, BytesMut};
use pgdorm_ir::{PgNumeric, PgType, Value};
use postgres_protocol::IsNull;
use uuid::Uuid;

use crate::codec::encode_value;
use crate::error::WireError;
use crate::row::QueryResult;

/// Microseconds between Unix epoch (1970-01-01) and PostgreSQL epoch (2000-01-01).
pub const PG_EPOCH_UNIX_US: i64 = 946_684_800_000_000;

/// Build an Arrow `Schema` for a sequence of `(column_name, PgType)`.
pub fn pg_columns_to_arrow_schema(columns: &[(String, PgType)], numeric_scales: &[u8]) -> Schema {
    let fields: Vec<Field> = columns
        .iter()
        .enumerate()
        .map(|(idx, (name, ty))| {
            let scale = numeric_scales.get(idx).copied().unwrap_or(0);
            Field::new(name, pg_type_to_arrow(ty, scale), true)
        })
        .collect();
    Schema::new(fields)
}

fn pg_type_to_arrow(ty: &PgType, numeric_scale: u8) -> DataType {
    match ty {
        PgType::Bool => DataType::Boolean,
        PgType::Int2 => DataType::Int16,
        PgType::Int4 => DataType::Int32,
        PgType::Int8 => DataType::Int64,
        PgType::Float4 | PgType::Float8 => DataType::Float64,
        PgType::Text
        | PgType::Varchar(_)
        | PgType::Json
        | PgType::Jsonb
        | PgType::Uuid
        | PgType::Date
        | PgType::Time
        | PgType::Timestamp
        | PgType::Interval
        | PgType::Inet
        | PgType::Record
        | PgType::Range(_)
        | PgType::Custom(_) => DataType::Utf8View,
        PgType::Xid => DataType::Int64,
        PgType::Bytea => DataType::BinaryView,
        PgType::Timestamptz => DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
        PgType::Numeric { scale, .. } => {
            let s = scale
                .map(|v| v.min(28) as i8)
                .unwrap_or(numeric_scale as i8);
            DataType::Decimal128(38, s)
        }
        PgType::Array(inner) => DataType::List(Arc::new(Field::new(
            "item",
            pg_type_to_arrow(inner, 0),
            true,
        ))),
    }
}

/// Convert a `QueryResult` (Extended Query binary `DataRow`s) into an Arrow `RecordBatch`.
pub fn query_result_to_record_batch(res: &QueryResult) -> Result<RecordBatch, WireError> {
    let columns: Vec<(String, PgType)> = res
        .columns
        .iter()
        .map(|c| {
            let ty = PgType::from_oid(c.pg_oid).unwrap_or(PgType::Text);
            (c.name.clone(), ty)
        })
        .collect();

    let mut rows: Vec<Vec<Value>> = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        let mut decoded = Vec::with_capacity(columns.len());
        for col_idx in 0..columns.len() {
            decoded.push(row.decode_col(col_idx)?);
        }
        rows.push(decoded);
    }
    rows_to_record_batch(&columns, &rows)
}

/// Convert decoded PostgreSQL rows into a columnar Arrow `RecordBatch` (`Utf8View` strings).
pub fn rows_to_record_batch(
    columns: &[(String, PgType)],
    rows: &[Vec<Value>],
) -> Result<RecordBatch, WireError> {
    let mut numeric_scales = vec![0u8; columns.len()];
    for (col_idx, (_, ty)) in columns.iter().enumerate() {
        if let PgType::Numeric { scale: None, .. } = ty {
            let mut max_scale = 0u16;
            for row in rows {
                if let Value::Numeric(n) = &row[col_idx] {
                    max_scale = max_scale.max(n.dscale());
                }
            }
            numeric_scales[col_idx] = max_scale.min(28) as u8;
        }
    }

    let schema = Arc::new(pg_columns_to_arrow_schema(columns, &numeric_scales));
    if columns.is_empty() {
        return Ok(RecordBatch::new_empty(schema));
    }

    let mut arrays: Vec<ArrayRef> = Vec::with_capacity(columns.len());
    for (col_idx, (_, ty)) in columns.iter().enumerate() {
        arrays.push(build_column_array(
            ty,
            numeric_scales[col_idx],
            rows,
            col_idx,
        )?);
    }

    RecordBatch::try_new(schema, arrays)
        .map_err(|e| WireError::Codec(format!("failed to build Arrow RecordBatch: {e}")))
}

fn build_column_array(
    ty: &PgType,
    numeric_scale: u8,
    rows: &[Vec<Value>],
    col_idx: usize,
) -> Result<ArrayRef, WireError> {
    let n = rows.len();
    match ty {
        PgType::Bool => {
            let mut b = BooleanBuilder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Bool(v) => b.append_value(*v),
                    other => return Err(unexpected_val("BOOL", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Int2 => {
            let mut b = Int16Builder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Int2(v) => b.append_value(*v),
                    other => return Err(unexpected_val("INT2", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Int4 => {
            let mut b = Int32Builder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Int4(v) => b.append_value(*v),
                    other => return Err(unexpected_val("INT4", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Int8 => {
            let mut b = Int64Builder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Int8(v) => b.append_value(*v),
                    other => return Err(unexpected_val("INT8", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Float4 | PgType::Float8 => {
            let mut b = Float64Builder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Float4(v) => b.append_value(f64::from(*v)),
                    Value::Float8(v) => b.append_value(*v),
                    other => return Err(unexpected_val("FLOAT8", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Text
        | PgType::Varchar(_)
        | PgType::Json
        | PgType::Jsonb
        | PgType::Uuid
        | PgType::Date
        | PgType::Time
        | PgType::Timestamp
        | PgType::Interval
        | PgType::Inet
        | PgType::Range(_)
        | PgType::Custom(_) => {
            let mut b = StringViewBuilder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => b.append_value(s),
                    Value::Uuid(u) => b.append_value(u.to_string()),
                    other => b.append_value(format!("{other:?}")),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Bytea => {
            let mut b = BinaryViewBuilder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Bytea(bytes) => b.append_value(bytes),
                    other => return Err(unexpected_val("BYTEA", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Timestamptz => {
            let mut b = TimestampMicrosecondBuilder::with_capacity(n).with_timezone("UTC");
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::TimestamptzMicros(pg_us) => {
                        b.append_value(pg_us.saturating_add(PG_EPOCH_UNIX_US));
                    }
                    other => return Err(unexpected_val("TIMESTAMPTZ", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Numeric { scale, .. } => {
            let eff_scale = scale
                .map(|v| v.min(28) as u32)
                .unwrap_or(numeric_scale as u32);
            let mut b = Decimal128Builder::with_capacity(n)
                .with_data_type(DataType::Decimal128(38, eff_scale as i8));
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Numeric(n) => {
                        let mantissa = n.to_i128_rescaled(eff_scale).map_err(WireError::Codec)?;
                        b.append_value(mantissa);
                    }
                    other => return Err(unexpected_val("NUMERIC", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Xid => {
            let mut b = Int64Builder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Int8(v) => b.append_value(*v),
                    other => return Err(unexpected_val("XID", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Record => {
            let mut b = StringViewBuilder::with_capacity(n);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => b.append_null(),
                    Value::Record(fields) => b.append_value(format!("{fields:?}")),
                    other => return Err(unexpected_val("RECORD", other)),
                }
            }
            Ok(Arc::new(b.finish()))
        }
        PgType::Array(inner) => build_list_array(inner, rows, col_idx),
    }
}

fn build_list_array(
    inner: &PgType,
    rows: &[Vec<Value>],
    col_idx: usize,
) -> Result<ArrayRef, WireError> {
    macro_rules! build_primitive_list {
        ($builder:expr, $pat:pat => $val:expr, $label:expr) => {{
            let mut lb = ListBuilder::new($builder);
            for r in rows {
                match &r[col_idx] {
                    Value::Null => lb.append_null(),
                    Value::Array(_, items) => {
                        for item in items {
                            match item {
                                Value::Null => lb.values().append_null(),
                                $pat => lb.values().append_value($val),
                                other => return Err(unexpected_val($label, other)),
                            }
                        }
                        lb.append(true);
                    }
                    other => return Err(unexpected_val($label, other)),
                }
            }
            Ok(Arc::new(lb.finish()))
        }};
    }

    match inner {
        PgType::Bool => {
            build_primitive_list!(BooleanBuilder::new(), Value::Bool(v) => *v, "BOOL[]")
        }
        PgType::Int2 => build_primitive_list!(Int16Builder::new(), Value::Int2(v) => *v, "INT2[]"),
        PgType::Int4 => build_primitive_list!(Int32Builder::new(), Value::Int4(v) => *v, "INT4[]"),
        PgType::Int8 => build_primitive_list!(Int64Builder::new(), Value::Int8(v) => *v, "INT8[]"),
        PgType::Float8 => {
            build_primitive_list!(Float64Builder::new(), Value::Float8(v) => *v, "FLOAT8[]")
        }
        PgType::Text | PgType::Varchar(_) | PgType::Jsonb | PgType::Uuid => {
            let mut lb = ListBuilder::new(StringViewBuilder::new());
            for r in rows {
                match &r[col_idx] {
                    Value::Null => lb.append_null(),
                    Value::Array(_, items) => {
                        for item in items {
                            match item {
                                Value::Null => lb.values().append_null(),
                                Value::Text(s) | Value::Jsonb(s) => lb.values().append_value(s),
                                Value::Uuid(u) => lb.values().append_value(u.to_string()),
                                other => return Err(unexpected_val("TEXT[]", other)),
                            }
                        }
                        lb.append(true);
                    }
                    other => return Err(unexpected_val("TEXT[]", other)),
                }
            }
            Ok(Arc::new(lb.finish()))
        }
        other => Err(WireError::Codec(format!(
            "unsupported Arrow list element type: {other:?}"
        ))),
    }
}

fn unexpected_val(expected: &str, got: &Value) -> WireError {
    WireError::Codec(format!("Arrow builder expected {expected}, got {got:?}"))
}

/// Extract a single cell from an Arrow array at `row_idx` into a `pgdorm_ir::Value`.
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
        PgType::Float4 => {
            if let Some(a) = array.as_any().downcast_ref::<Float32Array>() {
                Ok(Value::Float4(a.value(row_idx)))
            } else if let Some(a) = array.as_any().downcast_ref::<Float64Array>() {
                Ok(Value::Float4(a.value(row_idx) as f32))
            } else {
                Err(arrow_type_err("Float32", array))
            }
        }
        PgType::Float8 => {
            if let Some(a) = array.as_any().downcast_ref::<Float64Array>() {
                Ok(Value::Float8(a.value(row_idx)))
            } else if let Some(a) = array.as_any().downcast_ref::<Float32Array>() {
                Ok(Value::Float8(f64::from(a.value(row_idx))))
            } else if let Ok(i) = extract_i64(array, row_idx) {
                Ok(Value::Float8(i as f64))
            } else {
                Err(arrow_type_err("Float64", array))
            }
        }
        PgType::Text | PgType::Varchar(_) | PgType::Custom(_) => {
            Ok(Value::Text(extract_str(array, row_idx)?))
        }
        PgType::Json => Ok(Value::Json(extract_str(array, row_idx)?)),
        PgType::Jsonb => Ok(Value::Jsonb(extract_str(array, row_idx)?)),
        PgType::Bytea => Ok(Value::Bytea(extract_bytes(array, row_idx)?)),
        PgType::Uuid => {
            if let Some(a) = array.as_any().downcast_ref::<FixedSizeBinaryArray>() {
                let raw: [u8; 16] = a.value(row_idx).try_into().map_err(|_| {
                    WireError::Codec("UUID FixedSizeBinary must be 16 bytes".into())
                })?;
                Ok(Value::Uuid(Uuid::from_bytes(raw)))
            } else {
                let s = extract_str(array, row_idx)?;
                let u = Uuid::parse_str(&s)
                    .map_err(|e| WireError::Codec(format!("invalid UUID '{s}': {e}")))?;
                Ok(Value::Uuid(u))
            }
        }
        PgType::Timestamptz => {
            let unix_us =
                if let Some(a) = array.as_any().downcast_ref::<TimestampMicrosecondArray>() {
                    a.value(row_idx)
                } else if let Some(a) = array.as_any().downcast_ref::<TimestampMillisecondArray>() {
                    a.value(row_idx).saturating_mul(1_000)
                } else if let Some(a) = array.as_any().downcast_ref::<TimestampSecondArray>() {
                    a.value(row_idx).saturating_mul(1_000_000)
                } else if let Some(a) = array.as_any().downcast_ref::<TimestampNanosecondArray>() {
                    a.value(row_idx) / 1_000
                } else {
                    return Err(arrow_type_err("Timestamp", array));
                };
            Ok(Value::TimestamptzMicros(
                unix_us.saturating_sub(PG_EPOCH_UNIX_US),
            ))
        }
        PgType::Numeric { .. } => {
            if let Some(a) = array.as_any().downcast_ref::<Decimal128Array>() {
                let DataType::Decimal128(_, scale) = a.data_type() else {
                    unreachable!();
                };
                if *scale < 0 {
                    return Err(WireError::Codec(
                        "negative Decimal128 scale unsupported".into(),
                    ));
                }
                let n = PgNumeric::from_i128_with_scale(a.value(row_idx), *scale as u32);
                Ok(Value::Numeric(n))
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
        PgType::Array(inner) => {
            let child_array: ArrayRef = if let Some(a) = array.as_any().downcast_ref::<ListArray>()
            {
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
            Ok(Value::Array((**inner).clone(), items))
        }
        PgType::Range(_)
        | PgType::Date
        | PgType::Time
        | PgType::Timestamp
        | PgType::Interval
        | PgType::Inet
        | PgType::Xid
        | PgType::Record => Err(WireError::Codec(format!(
            "{pg_type:?} columns are not supported in COPY BINARY from Arrow"
        ))),
    }
}

fn extract_i64(array: &dyn Array, row_idx: usize) -> Result<i64, WireError> {
    if let Some(a) = array.as_any().downcast_ref::<Int64Array>() {
        Ok(a.value(row_idx))
    } else if let Some(a) = array.as_any().downcast_ref::<Int32Array>() {
        Ok(i64::from(a.value(row_idx)))
    } else if let Some(a) = array.as_any().downcast_ref::<Int16Array>() {
        Ok(i64::from(a.value(row_idx)))
    } else if let Some(a) = array.as_any().downcast_ref::<Int8Array>() {
        Ok(i64::from(a.value(row_idx)))
    } else if let Some(a) = array.as_any().downcast_ref::<UInt32Array>() {
        Ok(i64::from(a.value(row_idx)))
    } else if let Some(a) = array.as_any().downcast_ref::<UInt16Array>() {
        Ok(i64::from(a.value(row_idx)))
    } else if let Some(a) = array.as_any().downcast_ref::<UInt8Array>() {
        Ok(i64::from(a.value(row_idx)))
    } else {
        Err(arrow_type_err("Integer", array))
    }
}

fn extract_str(array: &dyn Array, row_idx: usize) -> Result<String, WireError> {
    if let Some(a) = array.as_any().downcast_ref::<StringViewArray>() {
        Ok(a.value(row_idx).to_owned())
    } else if let Some(a) = array.as_any().downcast_ref::<StringArray>() {
        Ok(a.value(row_idx).to_owned())
    } else if let Some(a) = array.as_any().downcast_ref::<LargeStringArray>() {
        Ok(a.value(row_idx).to_owned())
    } else {
        Err(arrow_type_err("Utf8/Utf8View/LargeUtf8", array))
    }
}

fn extract_bytes(array: &dyn Array, row_idx: usize) -> Result<Vec<u8>, WireError> {
    if let Some(a) = array.as_any().downcast_ref::<BinaryViewArray>() {
        Ok(a.value(row_idx).to_vec())
    } else if let Some(a) = array.as_any().downcast_ref::<BinaryArray>() {
        Ok(a.value(row_idx).to_vec())
    } else if let Some(a) = array.as_any().downcast_ref::<LargeBinaryArray>() {
        Ok(a.value(row_idx).to_vec())
    } else {
        Err(arrow_type_err("Binary/BinaryView", array))
    }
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

fn value_to_pg_text(val: &Value) -> Result<String, WireError> {
    match val {
        Value::Null => Ok("\\N".to_owned()),
        Value::Bool(b) => Ok(if *b { "t" } else { "f" }.to_owned()),
        Value::Int2(v) => Ok(v.to_string()),
        Value::Int4(v) => Ok(v.to_string()),
        Value::Int8(v) => Ok(v.to_string()),
        Value::Float4(v) => Ok(v.to_string()),
        Value::Float8(v) => Ok(v.to_string()),
        Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => Ok(s.clone()),
        Value::Inet { family, bits, addr } => {
            let ip_str = if *family == 2 && addr.len() == 4 {
                let ip = std::net::Ipv4Addr::new(addr[0], addr[1], addr[2], addr[3]);
                if *bits == 32 {
                    ip.to_string()
                } else {
                    format!("{ip}/{bits}")
                }
            } else if *family == 3 && addr.len() == 16 {
                let mut octets = [0u8; 16];
                octets.copy_from_slice(addr);
                let ip = std::net::Ipv6Addr::from(octets);
                if *bits == 128 {
                    ip.to_string()
                } else {
                    format!("{ip}/{bits}")
                }
            } else {
                return Err(WireError::Codec("invalid INET address".into()));
            };
            Ok(ip_str)
        }
        Value::Uuid(u) => Ok(u.to_string()),
        Value::Numeric(d) => Ok(d.to_string()),
        Value::Bytea(b) => {
            let mut s = String::with_capacity(2 + b.len() * 2);
            s.push_str("\\x");
            for byte in b {
                s.push_str(&format!("{byte:02x}"));
            }
            Ok(s)
        }
        Value::DateDays(days) => {
            let pg_us = i64::from(*days) * 86_400_000_000;
            let (y, m, d, _, _, _, _) = crate::json::civil_from_pg_micros(pg_us)
                .ok_or_else(|| WireError::Codec("DATE out of range".into()))?;
            Ok(format!("{y:04}-{m:02}-{d:02}"))
        }
        Value::TimeMicros(us) => {
            let total_s = us.div_euclid(1_000_000);
            let rem_us = us.rem_euclid(1_000_000);
            let h = total_s / 3600;
            let m = (total_s % 3600) / 60;
            let s = total_s % 60;
            Ok(format!("{h:02}:{m:02}:{s:02}.{rem_us:06}"))
        }
        Value::TimestampMicros(pg_us) => {
            let (y, mo, d, h, m, s, rem_us) = crate::json::civil_from_pg_micros(*pg_us)
                .ok_or_else(|| WireError::Codec("TIMESTAMP out of range".into()))?;
            Ok(format!(
                "{y:04}-{mo:02}-{d:02} {h:02}:{m:02}:{s:02}.{rem_us:06}"
            ))
        }
        Value::Interval {
            months,
            days,
            micros,
        } => Ok(format!("{months} mon {days} day {micros} us")),
        Value::TimestamptzMicros(pg_us) => {
            let unix_us = pg_us.saturating_add(PG_EPOCH_UNIX_US);
            let secs = unix_us.div_euclid(1_000_000);
            let rem_us = unix_us.rem_euclid(1_000_000);
            Ok(format!("to_timestamp({secs}.{rem_us:06})"))
        }
        Value::Array(_, items) => {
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
        Value::Range(_, _) => Err(WireError::Codec("Range unsupported in COPY TEXT".into())),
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

    #[test]
    fn rows_to_arrow_and_back_roundtrips_utf8view_decimal_and_jagged_lists() {
        let cols = vec![
            ("id".into(), PgType::Int8),
            ("name".into(), PgType::Text),
            (
                "price".into(),
                PgType::Numeric {
                    precision: Some(12),
                    scale: Some(2),
                },
            ),
            ("tags".into(), PgType::Array(Box::new(PgType::Text))),
        ];
        let rows = vec![
            vec![
                Value::Int8(1),
                Value::Text("alpha".into()),
                Value::Numeric("19.95".parse().unwrap()),
                Value::Array(
                    PgType::Text,
                    vec![Value::Text("fast".into()), Value::Text("pg18".into())],
                ),
            ],
            vec![
                Value::Int8(2),
                Value::Null,
                Value::Numeric("0.50".parse().unwrap()),
                Value::Array(PgType::Text, vec![]),
            ],
        ];
        let batch = rows_to_record_batch(&cols, &rows).unwrap();
        assert_eq!(batch.num_rows(), 2);
        assert_eq!(*batch.schema().field(1).data_type(), DataType::Utf8View);
        assert_eq!(
            *batch.schema().field(2).data_type(),
            DataType::Decimal128(38, 2)
        );

        // Verify cell extraction matches original PG Values cleanly
        for (r_idx, orig_row) in rows.iter().enumerate() {
            for (c_idx, (_, ty)) in cols.iter().enumerate() {
                let got = arrow_cell_to_value(batch.column(c_idx).as_ref(), r_idx, ty).unwrap();
                assert_eq!(got, orig_row[c_idx]);
            }
        }
    }
}
