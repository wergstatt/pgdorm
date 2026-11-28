//! Direct PostgreSQL binary <-> Apache Arrow `RecordBatch` conversion (`Utf8View`, `Decimal128`, `List`).

use std::sync::Arc;

use arrow_array::builder::{
    BinaryViewBuilder, BooleanBuilder, Decimal128Builder, Float64Builder, Int16Builder,
    Int32Builder, Int64Builder, ListBuilder, StringViewBuilder, TimestampMicrosecondBuilder,
};
use arrow_array::{ArrayRef, RecordBatch};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use pgdorm_ir::{PgType, Value};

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

macro_rules! build_scalar_col {
    ($rows:expr, $col_idx:expr, $builder:expr, $label:expr, $( $pat:pat => $val:expr ),+ $(,)?) => {{
        let mut b = $builder;
        for r in $rows {
            match &r[$col_idx] {
                Value::Null => b.append_null(),
                $( $pat => b.append_value($val), )+
                other => return Err(unexpected_val($label, other)),
            }
        }
        Ok(Arc::new(b.finish()))
    }};
}

fn build_text_col(rows: &[Vec<Value>], col_idx: usize) -> ArrayRef {
    let mut b = StringViewBuilder::with_capacity(rows.len());
    for r in rows {
        match &r[col_idx] {
            Value::Null => b.append_null(),
            Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => b.append_value(s),
            Value::Uuid(u) => b.append_value(u.to_string()),
            other => b.append_value(format!("{other:?}")),
        }
    }
    Arc::new(b.finish())
}

fn build_numeric_col(
    scale: Option<u16>,
    numeric_scale: u8,
    rows: &[Vec<Value>],
    col_idx: usize,
) -> Result<ArrayRef, WireError> {
    let eff_scale = scale
        .map(|v| v.min(28) as u32)
        .unwrap_or(numeric_scale as u32);
    let mut b = Decimal128Builder::with_capacity(rows.len())
        .with_data_type(DataType::Decimal128(38, eff_scale as i8));
    for r in rows {
        match &r[col_idx] {
            Value::Null => b.append_null(),
            Value::Numeric(n) => {
                let mantissa = n
                    .to_i128_rescaled(eff_scale)
                    .map_err(|e| WireError::Codec(e.to_string()))?;
                b.append_value(mantissa);
            }
            other => return Err(unexpected_val("NUMERIC", other)),
        }
    }
    Ok(Arc::new(b.finish()))
}

fn build_column_array(
    ty: &PgType,
    numeric_scale: u8,
    rows: &[Vec<Value>],
    col_idx: usize,
) -> Result<ArrayRef, WireError> {
    let n = rows.len();
    match ty {
        PgType::Bool => build_scalar_col!(
            rows,
            col_idx,
            BooleanBuilder::with_capacity(n),
            "BOOL",
            Value::Bool(v) => *v
        ),
        PgType::Int2 => build_scalar_col!(
            rows,
            col_idx,
            Int16Builder::with_capacity(n),
            "INT2",
            Value::Int2(v) => *v
        ),
        PgType::Int4 => build_scalar_col!(
            rows,
            col_idx,
            Int32Builder::with_capacity(n),
            "INT4",
            Value::Int4(v) => *v
        ),
        PgType::Int8 => build_scalar_col!(
            rows,
            col_idx,
            Int64Builder::with_capacity(n),
            "INT8",
            Value::Int8(v) => *v
        ),
        PgType::Float4 | PgType::Float8 => build_scalar_col!(
            rows,
            col_idx,
            Float64Builder::with_capacity(n),
            "FLOAT8",
            Value::Float4(v) => f64::from(*v),
            Value::Float8(v) => *v
        ),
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
        | PgType::Custom(_) => Ok(build_text_col(rows, col_idx)),
        PgType::Bytea => build_scalar_col!(
            rows,
            col_idx,
            BinaryViewBuilder::with_capacity(n),
            "BYTEA",
            Value::Bytea(bytes) => bytes
        ),
        PgType::Timestamptz => build_scalar_col!(
            rows,
            col_idx,
            TimestampMicrosecondBuilder::with_capacity(n).with_timezone("UTC"),
            "TIMESTAMPTZ",
            Value::TimestamptzMicros(pg_us) => pg_us.saturating_add(PG_EPOCH_UNIX_US)
        ),
        PgType::Numeric { scale, .. } => build_numeric_col(*scale, numeric_scale, rows, col_idx),
        PgType::Xid => build_scalar_col!(
            rows,
            col_idx,
            Int64Builder::with_capacity(n),
            "XID",
            Value::Int8(v) => *v
        ),
        PgType::Record => build_scalar_col!(
            rows,
            col_idx,
            StringViewBuilder::with_capacity(n),
            "RECORD",
            Value::Record(fields) => format!("{fields:?}")
        ),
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
mod copy_in;
pub use copy_in::{arrow_cell_to_value, encode_batch_copy_binary, encode_batch_copy_text};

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
