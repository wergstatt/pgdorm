//! Direct PostgreSQL binary <-> Apache Arrow `RecordBatch` conversion (`Utf8View`, `Decimal128`, `List`).

use std::sync::Arc;

use arrow_array::builder::{
    ArrayBuilder, BinaryViewBuilder, BooleanBuilder, Date32Builder, Decimal128Builder,
    Float64Builder, Int16Builder, Int32Builder, Int64Builder, ListBuilder, StringViewBuilder,
    Time64MicrosecondBuilder, TimestampMicrosecondBuilder,
};
use arrow_array::{new_empty_array, ArrayRef, RecordBatch};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use pgdorm_ir::{PgType, Value, PG_EPOCH_UNIX_DAYS, PG_EPOCH_UNIX_US};

use crate::error::WireError;
use crate::row::QueryResult;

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
        PgType::Int8 | PgType::Xid => DataType::Int64,
        PgType::Float4 | PgType::Float8 => DataType::Float64,
        PgType::Bytea => DataType::BinaryView,
        PgType::Date => DataType::Date32,
        PgType::Time => DataType::Time64(TimeUnit::Microsecond),
        PgType::Timestamp => DataType::Timestamp(TimeUnit::Microsecond, None),
        PgType::Timestamptz => DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into())),
        PgType::Numeric { scale, .. } => {
            let s = scale
                .map(|v| v.min(38) as i8)
                .unwrap_or(numeric_scale as i8);
            DataType::Decimal128(38, s)
        }
        PgType::Array(inner) => DataType::List(Arc::new(Field::new(
            "item",
            pg_type_to_arrow(inner, numeric_scale),
            true,
        ))),
        _ => DataType::Utf8View,
    }
}

fn max_value_array_depth(val: &Value) -> u8 {
    match val {
        Value::Array(_, items) => 1 + items.iter().map(max_value_array_depth).max().unwrap_or(0),
        _ => 0,
    }
}

fn max_numeric_scale_in_value(val: &Value) -> u16 {
    match val {
        Value::Numeric(n) => n.dscale(),
        Value::Array(_, items) => items
            .iter()
            .map(max_numeric_scale_in_value)
            .max()
            .unwrap_or(0),
        _ => 0,
    }
}

fn leaf_pg_type(mut ty: &PgType) -> &PgType {
    while let PgType::Array(inner) = ty {
        ty = inner;
    }
    ty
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
    let mut eff_cols: Vec<(String, PgType)> = Vec::with_capacity(columns.len());
    let mut numeric_scales = vec![0u8; columns.len()];
    for (col_idx, (name, ty)) in columns.iter().enumerate() {
        let mut eff_ty = ty.clone();
        if matches!(eff_ty, PgType::Array(_)) {
            let max_depth = rows
                .iter()
                .map(|r| max_value_array_depth(&r[col_idx]))
                .max()
                .unwrap_or(0);
            while eff_ty.array_dims() < max_depth {
                eff_ty = PgType::Array(Box::new(eff_ty));
            }
        }
        if matches!(leaf_pg_type(&eff_ty), PgType::Numeric { scale: None, .. }) {
            let max_scale = rows
                .iter()
                .map(|r| max_numeric_scale_in_value(&r[col_idx]))
                .max()
                .unwrap_or(0);
            numeric_scales[col_idx] = max_scale.min(38) as u8;
        }
        eff_cols.push((name.clone(), eff_ty));
    }

    let schema = Arc::new(pg_columns_to_arrow_schema(&eff_cols, &numeric_scales));
    if eff_cols.is_empty() {
        return Ok(RecordBatch::new_empty(schema));
    }

    let mut arrays: Vec<ArrayRef> = Vec::with_capacity(eff_cols.len());
    for (col_idx, (_, ty)) in eff_cols.iter().enumerate() {
        let col_vals: Vec<&Value> = rows.iter().map(|r| &r[col_idx]).collect();
        arrays.push(build_values_array(ty, numeric_scales[col_idx], &col_vals)?);
    }

    RecordBatch::try_new(schema, arrays)
        .map_err(|e| WireError::Codec(format!("failed to build Arrow RecordBatch: {e}")))
}

macro_rules! build_scalar_arr {
    ($vals:expr, $builder:expr, $label:expr, $( $pat:pat => $val:expr ),+ $(,)?) => {{
        let mut b = $builder;
        for v in $vals {
            match v {
                Value::Null => b.append_null(),
                $( $pat => b.append_value($val), )+
                other => return Err(unexpected_val($label, other)),
            }
        }
        Ok(Arc::new(b.finish()))
    }};
}

fn build_text_arr(vals: &[&Value]) -> Result<ArrayRef, WireError> {
    let mut b = StringViewBuilder::with_capacity(vals.len());
    for v in vals {
        match v {
            Value::Null => b.append_null(),
            Value::Text(s) | Value::Json(s) | Value::Jsonb(s) => b.append_value(s),
            Value::Record(fields) => b.append_value(format!("{fields:?}")),
            other => b.append_value(copy_in::value_to_pg_text(other)?),
        }
    }
    Ok(Arc::new(b.finish()))
}

fn build_numeric_arr(
    scale: Option<u16>,
    numeric_scale: u8,
    vals: &[&Value],
) -> Result<ArrayRef, WireError> {
    let eff_scale = scale
        .map(|v| v.min(38) as u32)
        .unwrap_or(u32::from(numeric_scale));
    let mut b = Decimal128Builder::with_capacity(vals.len())
        .with_data_type(DataType::Decimal128(38, eff_scale as i8));
    for v in vals {
        match v {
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

struct FixedArrayBuilder {
    arr: Option<ArrayRef>,
    len: usize,
}

impl ArrayBuilder for FixedArrayBuilder {
    fn len(&self) -> usize {
        self.len
    }
    fn finish(&mut self) -> ArrayRef {
        self.arr
            .take()
            .unwrap_or_else(|| new_empty_array(&DataType::Null))
    }
    fn finish_cloned(&self) -> ArrayRef {
        self.arr
            .as_ref()
            .map_or_else(|| new_empty_array(&DataType::Null), Arc::clone)
    }
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
    fn as_any_mut(&mut self) -> &mut dyn std::any::Any {
        self
    }
    fn into_box_any(self: Box<Self>) -> Box<dyn std::any::Any> {
        self
    }
}

fn build_list_arr(
    inner: &PgType,
    numeric_scale: u8,
    vals: &[&Value],
) -> Result<ArrayRef, WireError> {
    let mut flat: Vec<&Value> = Vec::new();
    let mut lens: Vec<Option<usize>> = Vec::with_capacity(vals.len());
    for v in vals {
        match v {
            Value::Null => lens.push(None),
            Value::Array(_, items) => {
                lens.push(Some(items.len()));
                flat.extend(items.iter());
            }
            other => return Err(unexpected_val("ARRAY", other)),
        }
    }
    let child = build_values_array(inner, numeric_scale, &flat)?;
    let field = Arc::new(Field::new("item", child.data_type().clone(), true));
    let mut lb = ListBuilder::new(FixedArrayBuilder {
        arr: Some(child),
        len: 0,
    })
    .with_field(field);
    for len_opt in lens {
        match len_opt {
            None => lb.append_null(),
            Some(n) => {
                lb.values().len += n;
                lb.append(true);
            }
        }
    }
    Ok(Arc::new(lb.finish()))
}

fn build_values_array(
    ty: &PgType,
    numeric_scale: u8,
    vals: &[&Value],
) -> Result<ArrayRef, WireError> {
    let n = vals.len();
    match ty {
        PgType::Bool => {
            build_scalar_arr!(vals, BooleanBuilder::with_capacity(n), "BOOL", Value::Bool(v) => *v)
        }
        PgType::Int2 => {
            build_scalar_arr!(vals, Int16Builder::with_capacity(n), "INT2", Value::Int2(v) => *v)
        }
        PgType::Int4 => {
            build_scalar_arr!(vals, Int32Builder::with_capacity(n), "INT4", Value::Int4(v) => *v)
        }
        PgType::Int8 | PgType::Xid => {
            build_scalar_arr!(vals, Int64Builder::with_capacity(n), "INT8", Value::Int8(v) => *v)
        }
        PgType::Float4 | PgType::Float8 => build_scalar_arr!(
            vals, Float64Builder::with_capacity(n), "FLOAT8",
            Value::Float4(v) => f64::from(*v),
            Value::Float8(v) => *v
        ),
        PgType::Bytea => {
            build_scalar_arr!(vals, BinaryViewBuilder::with_capacity(n), "BYTEA", Value::Bytea(b) => b)
        }
        PgType::Date => {
            build_scalar_arr!(vals, Date32Builder::with_capacity(n), "DATE", Value::DateDays(d) => d.saturating_add(PG_EPOCH_UNIX_DAYS))
        }
        PgType::Time => {
            build_scalar_arr!(vals, Time64MicrosecondBuilder::with_capacity(n), "TIME", Value::TimeMicros(us) => *us)
        }
        PgType::Timestamp => build_scalar_arr!(
            vals, TimestampMicrosecondBuilder::with_capacity(n), "TIMESTAMP",
            Value::TimestampMicros(pg_us) => pg_us.saturating_add(PG_EPOCH_UNIX_US)
        ),
        PgType::Timestamptz => build_scalar_arr!(
            vals, TimestampMicrosecondBuilder::with_capacity(n).with_timezone("UTC"), "TIMESTAMPTZ",
            Value::TimestamptzMicros(pg_us) => pg_us.saturating_add(PG_EPOCH_UNIX_US)
        ),
        PgType::Numeric { scale, .. } => build_numeric_arr(*scale, numeric_scale, vals),
        PgType::Array(inner) => build_list_arr(inner, numeric_scale, vals),
        _ => build_text_arr(vals),
    }
}

fn unexpected_val(expected: &str, got: &Value) -> WireError {
    WireError::Codec(format!("Arrow builder expected {expected}, got {got:?}"))
}

/// Extract a single cell from an Arrow array at `row_idx` into a `pgdorm_ir::Value`.
pub mod copy_in;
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
