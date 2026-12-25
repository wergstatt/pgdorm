//! Python -> Rust `pgdorm_ir::Value` parameter conversion helpers.

use pgdorm_ir::{PgNumeric, PgRange, PgType, RangeSubType, Value};
use pyo3::exceptions::{PyOverflowError, PyTypeError, PyUnicodeEncodeError, PyValueError};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyTuple};
use uuid::Uuid;

use super::{py_types, PyTypeCache};

#[inline]
pub(crate) fn py_type_ptr(obj: &Bound<'_, PyAny>) -> *mut ffi::PyObject {
    // SAFETY: `obj` is a valid Python object pointer under `Python<'_>`.
    unsafe { ffi::Py_TYPE(obj.as_ptr()).cast::<ffi::PyObject>() }
}

#[inline]
pub(crate) fn is_exact_primitive_type(obj: &Bound<'_, PyAny>, cache: &PyTypeCache) -> bool {
    let ty = py_type_ptr(obj);
    ty == cache.str_cls.as_ptr()
        || ty == cache.int_cls.as_ptr()
        || ty == cache.bool_cls.as_ptr()
        || ty == cache.float_cls.as_ptr()
        || ty == cache.bytes_cls.as_ptr()
        || ty == cache.decimal_cls.as_ptr()
        || ty == cache.datetime_cls.as_ptr()
        || ty == cache.date_cls.as_ptr()
        || ty == cache.time_cls.as_ptr()
        || ty == cache.uuid_cls.as_ptr()
}

#[inline]
pub(crate) fn py_sub<'py>(
    py: Python<'py>,
    lhs: &Bound<'py, PyAny>,
    rhs: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    // SAFETY: `lhs` and `rhs` are valid Python object pointers under `Python<'py>`; return value is owned or null.
    unsafe { Bound::from_owned_ptr_or_err(py, ffi::PyNumber_Subtract(lhs.as_ptr(), rhs.as_ptr())) }
}

#[inline]
pub(crate) fn delta_to_micros(
    py: Python<'_>,
    delta: &Bound<'_, PyAny>,
    cache: &PyTypeCache,
) -> PyResult<i64> {
    let days: i64 = delta.getattr(cache.str_days.bind(py))?.extract()?;
    let secs: i64 = delta.getattr(cache.str_seconds.bind(py))?.extract()?;
    let micros: i64 = delta.getattr(cache.str_microseconds.bind(py))?.extract()?;
    Ok((days * 86_400 + secs) * 1_000_000 + micros)
}

fn opt_range_bound(obj: &Bound<'_, PyAny>, elem_ty: &PgType) -> PyResult<Option<Box<Value>>> {
    if obj.is_none() {
        Ok(None)
    } else {
        Ok(Some(Box::new(py_to_value(obj, elem_ty)?)))
    }
}

fn py_to_temporal(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
    pg_type: &PgType,
    cache: &PyTypeCache,
) -> PyResult<Value> {
    match pg_type {
        PgType::Date => {
            if obj.is_instance(cache.datetime_cls.bind(py))? {
                return Err(PyTypeError::new_err(
                    "expected datetime.date for DATE column, got datetime.datetime",
                ));
            }
            if !obj.is_instance(cache.date_cls.bind(py))? {
                let ty = obj.get_type().name()?;
                return Err(PyTypeError::new_err(format!(
                    "expected datetime.date for DATE column, got {ty}"
                )));
            }
            let delta = py_sub(py, obj, cache.pg_epoch_date.bind(py))?;
            Ok(Value::DateDays(
                delta.getattr(cache.str_days.bind(py))?.extract()?,
            ))
        }
        PgType::Time => {
            if !obj.is_instance(cache.time_cls.bind(py))? {
                let ty = obj.get_type().name()?;
                return Err(PyTypeError::new_err(format!(
                    "expected datetime.time for TIME column, got {ty}"
                )));
            }
            if !obj.getattr(cache.str_tzinfo.bind(py))?.is_none() {
                return Err(PyTypeError::new_err(
                    "TIME requires a naive datetime.time without tzinfo",
                ));
            }
            let h: i64 = obj.getattr("hour")?.extract()?;
            let m: i64 = obj.getattr("minute")?.extract()?;
            let s: i64 = obj.getattr("second")?.extract()?;
            let us: i64 = obj.getattr("microsecond")?.extract()?;
            Ok(Value::TimeMicros(
                ((h * 3_600) + (m * 60) + s) * 1_000_000 + us,
            ))
        }
        PgType::Timestamp => {
            if !obj.is_instance(cache.datetime_cls.bind(py))? {
                let ty = obj.get_type().name()?;
                return Err(PyTypeError::new_err(format!(
                    "expected datetime.datetime for TIMESTAMP column, got {ty}"
                )));
            }
            let delta = py_sub(py, obj, cache.pg_epoch_naive_dt.bind(py))?;
            Ok(Value::TimestampMicros(delta_to_micros(py, &delta, cache)?))
        }
        PgType::Timestamptz => {
            if !obj.is_instance(cache.datetime_cls.bind(py))? {
                let ty = obj.get_type().name()?;
                return Err(PyTypeError::new_err(format!(
                    "expected timezone-aware datetime.datetime for TIMESTAMPTZ column, got {ty}"
                )));
            }
            let tz = obj.getattr(cache.str_tzinfo.bind(py))?;
            if tz.is_none() {
                return Err(PyTypeError::new_err(
                    "TIMESTAMPTZ requires a timezone-aware datetime",
                ));
            }
            let delta = if tz.as_ptr() == cache.utc_tz.as_ptr() {
                py_sub(py, obj, cache.pg_epoch_dt.bind(py))?
            } else {
                let utc_dt =
                    obj.call_method1(cache.str_astimezone.bind(py), (cache.utc_tz.bind(py),))?;
                py_sub(py, &utc_dt, cache.pg_epoch_dt.bind(py))?
            };
            Ok(Value::TimestamptzMicros(delta_to_micros(
                py, &delta, cache,
            )?))
        }
        PgType::Interval => {
            if obj.hasattr("months")? {
                let months: i32 = obj.getattr("months")?.extract()?;
                let days: i32 = obj.getattr("days")?.extract()?;
                let micros: i64 = obj.getattr("microseconds")?.extract()?;
                Ok(Value::Interval {
                    micros,
                    days,
                    months,
                })
            } else {
                let days: i32 = obj.getattr("days")?.extract()?;
                let secs: i64 = obj.getattr("seconds")?.extract()?;
                let micros: i64 = obj.getattr("microseconds")?.extract()?;
                Ok(Value::Interval {
                    micros: secs * 1_000_000 + micros,
                    days,
                    months: 0,
                })
            }
        }
        _ => unreachable!("non-temporal PgType passed to py_to_temporal"),
    }
}

fn py_to_inet(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
    cache: &PyTypeCache,
    is_cidr: bool,
) -> PyResult<Value> {
    let (target, bits, addr) = if obj.hasattr("network_address")? {
        (
            obj.clone(),
            obj.getattr("prefixlen")?.extract()?,
            obj.getattr("network_address")?
                .getattr("packed")?
                .extract()?,
        )
    } else if is_cidr {
        let kwargs = PyDict::new(py);
        kwargs.set_item("strict", false)?;
        let net = cache.ip_network_fn.bind(py).call((obj,), Some(&kwargs))?;
        let bits = net.getattr("prefixlen")?.extract()?;
        let addr = net
            .getattr("network_address")?
            .getattr("packed")?
            .extract()?;
        (net, bits, addr)
    } else {
        let iface = cache.ip_interface_fn.bind(py).call1((obj,))?;
        let bits = iface.getattr("network")?.getattr("prefixlen")?.extract()?;
        let addr = iface.getattr("packed")?.extract()?;
        (iface, bits, addr)
    };
    let family = if target.getattr("version")?.extract::<u8>()? == 4 {
        2u8
    } else {
        3u8
    };
    Ok(if is_cidr {
        Value::Cidr { family, bits, addr }
    } else {
        Value::Inet { family, bits, addr }
    })
}

fn py_to_range(obj: &Bound<'_, PyAny>, sub: RangeSubType) -> PyResult<Value> {
    let range = if obj.getattr("empty")?.extract::<bool>()? {
        PgRange {
            empty: true,
            lower: None,
            upper: None,
            lower_inc: false,
            upper_inc: false,
        }
    } else {
        let elem_ty = sub.elem_pg_type();
        PgRange {
            empty: false,
            lower: opt_range_bound(&obj.getattr("lower")?, &elem_ty)?,
            upper: opt_range_bound(&obj.getattr("upper")?, &elem_ty)?,
            lower_inc: obj.getattr("lower_inc")?.extract()?,
            upper_inc: obj.getattr("upper_inc")?.extract()?,
        }
    };
    Ok(Value::Range(sub, range))
}

fn py_to_uuid(py: Python<'_>, obj: &Bound<'_, PyAny>, cache: &PyTypeCache) -> PyResult<Value> {
    if let Ok(s) = obj.extract::<&str>() {
        let parsed = Uuid::parse_str(s)
            .map_err(|e| PyValueError::new_err(format!("invalid UUID string {s:?}: {e}")))?;
        return Ok(Value::Uuid(parsed));
    }
    let Ok(bytes_attr) = obj.getattr(cache.str_bytes.bind(py)) else {
        let ty = obj.get_type().name()?;
        return Err(PyTypeError::new_err(format!(
            "expected uuid.UUID or UUID str for pg_type 'uuid', got {ty}"
        )));
    };
    let bytes: &[u8] = bytes_attr.extract()?;
    let arr: [u8; 16] = bytes
        .try_into()
        .map_err(|_| PyTypeError::new_err("UUID.bytes must be 16 bytes"))?;
    Ok(Value::Uuid(Uuid::from_bytes(arr)))
}

fn py_to_pg_lsn(obj: &Bound<'_, PyAny>) -> PyResult<Value> {
    let s: String = obj.extract()?;
    let lsn = pgdorm_ir::value::parse_pg_lsn(&s)
        .ok_or_else(|| PyValueError::new_err(format!("invalid pg_lsn literal: {s:?}")))?;
    Ok(Value::PgLsn(lsn))
}

fn py_to_tid(obj: &Bound<'_, PyAny>) -> PyResult<Value> {
    let tup = obj
        .cast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("TID parameter must be a 2-tuple (block, offset)"))?;
    if tup.len() != 2 {
        return Err(PyValueError::new_err(format!(
            "TID parameter must have 2 elements (block, offset), got {}",
            tup.len()
        )));
    }
    let b_obj = tup.get_item(0)?;
    let o_obj = tup.get_item(1)?;
    if b_obj.is_instance_of::<PyBool>() || o_obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(
            "boolean is not valid for TID tuple element",
        ));
    }
    let block: u32 = b_obj.extract()?;
    let offset: u16 = o_obj.extract()?;
    Ok(Value::Tid(block, offset))
}

fn py_to_array(obj: &Bound<'_, PyAny>, inner: &PgType) -> PyResult<Value> {
    if let Ok(list) = obj.cast::<PyList>() {
        let mut out = Vec::with_capacity(list.len());
        for item in list.iter() {
            out.push(py_to_value(&item, inner)?);
        }
        Ok(Value::Array(inner.clone(), out))
    } else if let Ok(tup) = obj.cast::<PyTuple>() {
        let mut out = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            out.push(py_to_value(&item, inner)?);
        }
        Ok(Value::Array(inner.clone(), out))
    } else {
        let ty = obj.get_type().name()?;
        Err(PyTypeError::new_err(format!(
            "expected list or tuple for PostgreSQL array parameter, got {ty}"
        )))
    }
}

/// Convert a Python object into a typed Rust `Value`.
pub fn py_to_value(obj: &Bound<'_, PyAny>, pg_type: &PgType) -> PyResult<Value> {
    if obj.is_none() {
        return Ok(Value::Null);
    }
    let py = obj.py();
    let cache = py_types(py)?;
    if !is_exact_primitive_type(obj, cache) && obj.is_instance(cache.enum_cls.bind(py))? {
        if let Some(is_pos) = cache.match_pg_infinity(py, obj)? {
            let ts_val = if is_pos { i64::MAX } else { i64::MIN };
            return match pg_type {
                PgType::Date => Ok(Value::DateDays(if is_pos { i32::MAX } else { i32::MIN })),
                PgType::Timestamp => Ok(Value::TimestampMicros(ts_val)),
                PgType::Timestamptz => Ok(Value::TimestamptzMicros(ts_val)),
                PgType::Interval => Ok(if is_pos {
                    Value::Interval {
                        micros: i64::MAX,
                        days: i32::MAX,
                        months: i32::MAX,
                    }
                } else {
                    Value::Interval {
                        micros: i64::MIN,
                        days: i32::MIN,
                        months: i32::MIN,
                    }
                }),
                _ => Err(PyTypeError::new_err(format!(
                    "PgInfinity is only supported for DATE, TIMESTAMP, TIMESTAMPTZ, and INTERVAL, not {pg_type:?}"
                ))),
            };
        }
        return py_to_value(&obj.getattr(cache.str_value.bind(py))?, pg_type);
    }
    match pg_type {
        PgType::Bool => Ok(Value::Bool(obj.extract::<bool>()?)),
        PgType::Int2 | PgType::Int4 | PgType::Int8 | PgType::Xid | PgType::Oid8 | PgType::Xid8
            if obj.is_instance_of::<PyBool>() =>
        {
            Err(PyTypeError::new_err(
                "boolean is not valid for integer parameter",
            ))
        }
        PgType::Int2 => Ok(Value::Int2(obj.extract::<i16>()?)),
        PgType::Int4 => Ok(Value::Int4(obj.extract::<i32>()?)),
        PgType::Xid => Ok(Value::Xid(obj.extract::<u32>()?)),
        PgType::Oid8 => Ok(Value::Oid8(obj.extract::<u64>()?)),
        PgType::Xid8 => Ok(Value::Xid8(obj.extract::<u64>()?)),
        PgType::PgLsn => py_to_pg_lsn(obj),
        PgType::Tid => py_to_tid(obj),
        PgType::Record => Err(PyTypeError::new_err(
            "cannot bind anonymous RECORD parameter directly",
        )),
        PgType::Int8 => Ok(Value::Int8(obj.extract::<i64>()?)),
        PgType::Float4 => {
            let v: f64 = obj.extract()?;
            let f = v as f32;
            if v.is_finite() && !f.is_finite() {
                return Err(PyOverflowError::new_err(format!(
                    "float value {v} overflows PostgreSQL real (float4) finite range"
                )));
            }
            Ok(Value::Float4(f))
        }
        PgType::Float8 => Ok(Value::Float8(obj.extract::<f64>()?)),
        PgType::Text
        | PgType::Varchar(_)
        | PgType::Jsonpath
        | PgType::Tsvector
        | PgType::Tsquery
        | PgType::Regconfig => Ok(Value::Text(obj.extract::<String>()?)),
        PgType::Custom(_) | PgType::Unknown => Ok(Value::Text(obj.str()?.extract::<String>()?)),
        PgType::Bytea => Ok(Value::Bytea(obj.extract::<Vec<u8>>()?)),
        PgType::Uuid => py_to_uuid(py, obj, cache),
        PgType::Date
        | PgType::Time
        | PgType::Timestamp
        | PgType::Timestamptz
        | PgType::Interval => py_to_temporal(py, obj, pg_type, cache),
        PgType::Numeric { .. } => {
            let s_obj = obj.str()?;
            let s = s_obj.to_str()?;
            let n: PgNumeric = s
                .parse()
                .map_err(|e| PyTypeError::new_err(format!("invalid Decimal '{s}': {e}")))?;
            Ok(Value::Numeric(n))
        }
        PgType::Json | PgType::Jsonb => {
            let dump_json = cache.dump_json(py)?;
            let dumped: String = dump_json.bind(py).call1((obj,))?.extract()?;
            Ok(if matches!(pg_type, PgType::Json) {
                Value::Json(dumped)
            } else {
                Value::Jsonb(dumped)
            })
        }
        PgType::Inet => py_to_inet(py, obj, cache, false),
        PgType::Cidr => py_to_inet(py, obj, cache, true),
        PgType::Range(sub) => py_to_range(obj, *sub),
        PgType::Array(inner) => py_to_array(obj, inner),
    }
}

/// Convert a Python object into a typed Rust `Value`, attaching `table.column` (and optional row index) on failure.
pub(crate) fn py_to_value_ctx(
    obj: &Bound<'_, PyAny>,
    pg_type: &PgType,
    table: &str,
    column: &str,
    row_idx: Option<usize>,
) -> PyResult<pgdorm_ir::Value> {
    crate::convert::py_to_value(obj, pg_type).map_err(|err| {
        let py = obj.py();
        let base_msg = err.value(py).to_string();
        let prefix = match row_idx {
            Some(row) => format!("{table}.{column} (row {row})"),
            None => format!("{table}.{column}"),
        };
        if err.is_instance_of::<PyUnicodeEncodeError>(py) {
            return PyValueError::new_err(format!(
                "{prefix}: text is not valid UTF-8 ({base_msg})"
            ));
        }
        let err_type = err.get_type(py);
        PyErr::from_type(err_type, format!("{prefix}: {base_msg}"))
    })
}
