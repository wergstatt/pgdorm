//! Column-vectorized Python list -> `Vec<Value>` conversion for `insert_many` and `copy_in`.

use pgdorm_ir::{PgNumeric, PgType, Value};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList, PyString};
use uuid::Uuid;

use super::params::{delta_to_micros, py_sub, py_to_value_ctx, py_type_ptr};
use super::{py_types, PyTypeCache};

struct ColCtx<'a> {
    py: Python<'a>,
    table: &'a str,
    col_name: &'a str,
    ty: &'a PgType,
    cache: &'a PyTypeCache,
}

type FastCellFn = fn(&Bound<'_, PyAny>, &PyTypeCache) -> Option<Value>;

#[cold]
fn fallback_cell(ctx: &ColCtx<'_>, item: &Bound<'_, PyAny>, row_idx: usize) -> PyResult<Value> {
    match py_to_value_ctx(item, ctx.ty, ctx.table, ctx.col_name, Some(row_idx)) {
        Ok(val) => Ok(val),
        Err(err) => {
            if ctx.cache.is_expr_base(ctx.py, item)? {
                return Err(ctx
                    .cache
                    .insert_many_expr_error(ctx.py, ctx.table, ctx.col_name));
            }
            Err(err)
        }
    }
}

fn convert_fast_col(
    ctx: &ColCtx<'_>,
    py_list: &Bound<'_, PyList>,
    exact_cls: *mut pyo3::ffi::PyObject,
    fast: FastCellFn,
) -> PyResult<Vec<Value>> {
    let mut vals = Vec::with_capacity(py_list.len());
    for (row_idx, item) in py_list.iter().enumerate() {
        if item.is_none() {
            vals.push(Value::Null);
            continue;
        }
        if py_type_ptr(&item) == exact_cls {
            if let Some(v) = fast(&item, ctx.cache) {
                vals.push(v);
                continue;
            }
        }
        vals.push(fallback_cell(ctx, &item, row_idx)?);
    }
    Ok(vals)
}

fn fast_bool(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    item.extract::<bool>().ok().map(Value::Bool)
}
fn fast_int2(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    item.extract::<i16>().ok().map(Value::Int2)
}
fn fast_int4(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    item.extract::<i32>().ok().map(Value::Int4)
}
fn fast_int8(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    item.extract::<i64>().ok().map(Value::Int8)
}
fn fast_float4(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    let v = item.extract::<f64>().ok()?;
    let f = v as f32;
    (f.is_finite() || !v.is_finite()).then_some(Value::Float4(f))
}
fn fast_float8(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    item.extract::<f64>().ok().map(Value::Float8)
}
fn fast_text(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    // SAFETY: Caller verified `py_type_ptr(item) == cache.str_cls`.
    let s = unsafe { item.cast_unchecked::<PyString>() }.to_str().ok()?;
    Some(Value::Text(s.to_owned()))
}
fn fast_bytea(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    // SAFETY: Caller verified `py_type_ptr(item) == cache.bytes_cls`.
    Some(Value::Bytea(
        unsafe { item.cast_unchecked::<PyBytes>() }
            .as_bytes()
            .to_vec(),
    ))
}
fn fast_numeric(item: &Bound<'_, PyAny>, _: &PyTypeCache) -> Option<Value> {
    let s_obj = item.str().ok()?;
    s_obj
        .to_str()
        .ok()?
        .parse::<PgNumeric>()
        .ok()
        .map(Value::Numeric)
}
fn fast_uuid(item: &Bound<'_, PyAny>, cache: &PyTypeCache) -> Option<Value> {
    let raw = item.getattr(cache.str_bytes.bind(item.py())).ok()?;
    let slice: &[u8] = raw.extract().ok()?;
    let arr: [u8; 16] = slice.try_into().ok()?;
    Some(Value::Uuid(Uuid::from_bytes(arr)))
}
fn fast_date(item: &Bound<'_, PyAny>, cache: &PyTypeCache) -> Option<Value> {
    let py = item.py();
    let delta = py_sub(py, item, cache.pg_epoch_date.bind(py)).ok()?;
    delta
        .getattr(cache.str_days.bind(py))
        .ok()?
        .extract::<i32>()
        .ok()
        .map(Value::DateDays)
}
fn fast_timestamptz(item: &Bound<'_, PyAny>, cache: &PyTypeCache) -> Option<Value> {
    let py = item.py();
    let tz = item.getattr(cache.str_tzinfo.bind(py)).ok()?;
    if tz.is_none() {
        return None;
    }
    let epoch = cache.pg_epoch_dt.bind(py);
    let delta = if tz.as_ptr() == cache.utc_tz.as_ptr() {
        py_sub(py, item, epoch).ok()?
    } else {
        let utc_dt = item
            .call_method1(cache.str_astimezone.bind(py), (cache.utc_tz.bind(py),))
            .ok()?;
        py_sub(py, &utc_dt, epoch).ok()?
    };
    delta_to_micros(py, &delta, cache)
        .ok()
        .map(Value::TimestamptzMicros)
}

fn convert_generic_col(
    ctx: &ColCtx<'_>,
    py_list: &Bound<'_, PyList>,
    check_expr_eagerly: bool,
) -> PyResult<Vec<Value>> {
    let mut vals = Vec::with_capacity(py_list.len());
    for (row_idx, item) in py_list.iter().enumerate() {
        if item.is_none() {
            vals.push(Value::Null);
            continue;
        }
        if check_expr_eagerly && ctx.cache.is_expr_base(ctx.py, &item)? {
            return Err(ctx
                .cache
                .insert_many_expr_error(ctx.py, ctx.table, ctx.col_name));
        }
        vals.push(fallback_cell(ctx, &item, row_idx)?);
    }
    Ok(vals)
}

/// Convert a Python column list to `Vec<Value>` by hoisting `PgType` dispatch and exact-type checks.
pub(crate) fn convert_column_array(
    py: Python<'_>,
    table: &str,
    col_name: &str,
    ty: &PgType,
    py_list: &Bound<'_, PyList>,
) -> PyResult<Vec<Value>> {
    let cache = py_types(py)?;
    let ctx = ColCtx {
        py,
        table,
        col_name,
        ty,
        cache,
    };
    match ty {
        PgType::Bool => convert_fast_col(&ctx, py_list, cache.bool_cls.as_ptr(), fast_bool),
        PgType::Int2 => convert_fast_col(&ctx, py_list, cache.int_cls.as_ptr(), fast_int2),
        PgType::Int4 => convert_fast_col(&ctx, py_list, cache.int_cls.as_ptr(), fast_int4),
        PgType::Int8 => convert_fast_col(&ctx, py_list, cache.int_cls.as_ptr(), fast_int8),
        PgType::Float4 => convert_fast_col(&ctx, py_list, cache.float_cls.as_ptr(), fast_float4),
        PgType::Float8 => convert_fast_col(&ctx, py_list, cache.float_cls.as_ptr(), fast_float8),
        PgType::Text | PgType::Varchar(_) => {
            convert_fast_col(&ctx, py_list, cache.str_cls.as_ptr(), fast_text)
        }
        PgType::Bytea => convert_fast_col(&ctx, py_list, cache.bytes_cls.as_ptr(), fast_bytea),
        PgType::Numeric { .. } => {
            convert_fast_col(&ctx, py_list, cache.decimal_cls.as_ptr(), fast_numeric)
        }
        PgType::Timestamptz => {
            convert_fast_col(&ctx, py_list, cache.datetime_cls.as_ptr(), fast_timestamptz)
        }
        PgType::Date => convert_fast_col(&ctx, py_list, cache.date_cls.as_ptr(), fast_date),
        PgType::Uuid => convert_fast_col(&ctx, py_list, cache.uuid_cls.as_ptr(), fast_uuid),
        PgType::Custom(_) | PgType::Unknown => convert_generic_col(&ctx, py_list, true),
        _ => convert_generic_col(&ctx, py_list, false),
    }
}
