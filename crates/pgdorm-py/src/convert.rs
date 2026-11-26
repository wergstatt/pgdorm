//! Direct Python <-> Rust `pgdorm_ir::Value` and `PgType` conversion (no intermediate dicts).

use pgdorm_ir::value::PG_EPOCH_UNIX_SECS;
use pgdorm_ir::{PgType, Value};
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyFloat, PyInt, PyList, PyString};
use rust_decimal::Decimal;
use uuid::Uuid;

/// Parse a canonical type descriptor string passed from Python's table registration.
pub fn parse_pg_type(spec: &str) -> PyResult<PgType> {
    if let Some(inner) = spec.strip_suffix("[]") {
        return Ok(PgType::Array(Box::new(parse_pg_type(inner)?)));
    }
    if let Some(rest) = spec
        .strip_prefix("varchar(")
        .and_then(|s| s.strip_suffix(')'))
    {
        let n = rest
            .parse::<u32>()
            .map_err(|_| PyTypeError::new_err(format!("invalid varchar length: {spec}")))?;
        return Ok(PgType::Varchar(n));
    }
    if let Some(rest) = spec
        .strip_prefix("numeric(")
        .and_then(|s| s.strip_suffix(')'))
    {
        let parts: Vec<&str> = rest.split(',').map(str::trim).collect();
        return match parts.as_slice() {
            [p] => Ok(PgType::Numeric {
                precision: Some(
                    p.parse()
                        .map_err(|_| PyTypeError::new_err(spec.to_string()))?,
                ),
                scale: None,
            }),
            [p, s] => Ok(PgType::Numeric {
                precision: Some(
                    p.parse()
                        .map_err(|_| PyTypeError::new_err(spec.to_string()))?,
                ),
                scale: Some(
                    s.parse()
                        .map_err(|_| PyTypeError::new_err(spec.to_string()))?,
                ),
            }),
            _ => Err(PyTypeError::new_err(format!(
                "invalid numeric spec: {spec}"
            ))),
        };
    }
    match spec {
        "bool" => Ok(PgType::Bool),
        "int4" => Ok(PgType::Int4),
        "int8" => Ok(PgType::Int8),
        "float8" => Ok(PgType::Float8),
        "text" => Ok(PgType::Text),
        "bytea" => Ok(PgType::Bytea),
        "uuid" => Ok(PgType::Uuid),
        "timestamptz" => Ok(PgType::Timestamptz),
        "numeric" => Ok(PgType::Numeric {
            precision: None,
            scale: None,
        }),
        other => Err(PyTypeError::new_err(format!(
            "unknown PgType spec: {other}"
        ))),
    }
}

/// Convert a Python object into a typed Rust `Value`.
pub fn py_to_value(obj: &Bound<'_, PyAny>, pg_type: &PgType) -> PyResult<Value> {
    if obj.is_none() {
        return Ok(Value::Null);
    }
    match pg_type {
        PgType::Bool => Ok(Value::Bool(obj.extract::<bool>()?)),
        PgType::Int4 => Ok(Value::Int4(obj.extract::<i32>()?)),
        PgType::Int8 => Ok(Value::Int8(obj.extract::<i64>()?)),
        PgType::Float8 => Ok(Value::Float8(obj.extract::<f64>()?)),
        PgType::Text | PgType::Varchar(_) => Ok(Value::Text(obj.extract::<String>()?)),
        PgType::Bytea => Ok(Value::Bytea(obj.extract::<Vec<u8>>()?)),
        PgType::Uuid => {
            let bytes: Vec<u8> = obj.getattr("bytes")?.extract()?;
            let arr: [u8; 16] = bytes
                .try_into()
                .map_err(|_| PyTypeError::new_err("UUID.bytes must be 16 bytes"))?;
            Ok(Value::Uuid(Uuid::from_bytes(arr)))
        }
        PgType::Timestamptz => {
            let tzinfo = obj.getattr("tzinfo")?;
            if tzinfo.is_none() {
                return Err(PyTypeError::new_err(
                    "TIMESTAMPTZ requires a timezone-aware datetime",
                ));
            }
            // Exact microsecond conversion from UTC timestamp without float drift
            let py = obj.py();
            let dt_mod = py.import("datetime")?;
            let utc = dt_mod.getattr("timezone")?.getattr("utc")?;
            let utc_dt = obj.call_method1("astimezone", (&utc,))?;
            let epoch = dt_mod.call_method1("datetime", (2000, 1, 1, 0, 0, 0, 0, &utc))?;
            let delta = utc_dt.call_method1("__sub__", (epoch,))?;
            let days: i64 = delta.getattr("days")?.extract()?;
            let secs: i64 = delta.getattr("seconds")?.extract()?;
            let micros: i64 = delta.getattr("microseconds")?.extract()?;
            let pg_micros = (days * 86_400 + secs) * 1_000_000 + micros;
            Ok(Value::TimestamptzMicros(pg_micros))
        }
        PgType::Numeric { .. } => {
            let s: String = obj.str()?.extract()?;
            let d: Decimal = s
                .parse()
                .map_err(|e| PyTypeError::new_err(format!("invalid Decimal '{s}': {e}")))?;
            Ok(Value::Numeric(d))
        }
        PgType::Array(inner) => {
            let seq = obj.downcast::<PyList>()?;
            let mut out = Vec::with_capacity(seq.len());
            for item in seq.iter() {
                out.push(py_to_value(&item, inner)?);
            }
            Ok(Value::Array((**inner).clone(), out))
        }
    }
}

/// Convert a decoded Rust `Value` directly into a Python object.
pub fn value_to_py(py: Python<'_>, val: Value) -> PyResult<PyObject> {
    match val {
        Value::Null => Ok(py.None()),
        Value::Bool(b) => Ok(PyBool::new(py, b).to_owned().into_any().unbind()),
        Value::Int4(v) => Ok(PyInt::new(py, v).into_any().unbind()),
        Value::Int8(v) => Ok(PyInt::new(py, v).into_any().unbind()),
        Value::Float8(v) => Ok(PyFloat::new(py, v).into_any().unbind()),
        Value::Text(s) => Ok(PyString::new(py, &s).into_any().unbind()),
        Value::Bytea(b) => Ok(PyBytes::new(py, &b).into_any().unbind()),
        Value::Uuid(u) => {
            let uuid_cls = py.import("uuid")?.getattr("UUID")?;
            let obj = uuid_cls.call1((py.None(), PyBytes::new(py, u.as_bytes())))?;
            Ok(obj.unbind())
        }
        Value::TimestamptzMicros(pg_micros) => {
            let dt_mod = py.import("datetime")?;
            let utc = dt_mod.getattr("timezone")?.getattr("utc")?;
            let unix_micros = pg_micros + PG_EPOCH_UNIX_SECS * 1_000_000;
            let secs = unix_micros.div_euclid(1_000_000);
            let rem_micros = unix_micros.rem_euclid(1_000_000);
            let base = dt_mod
                .getattr("datetime")?
                .call_method1("fromtimestamp", (secs, &utc))?;
            if rem_micros == 0 {
                Ok(base.unbind())
            } else {
                let kwargs = pyo3::types::PyDict::new(py);
                kwargs.set_item("microsecond", rem_micros)?;
                Ok(base.call_method("replace", (), Some(&kwargs))?.unbind())
            }
        }
        Value::Numeric(d) => {
            let dec_cls = py.import("decimal")?.getattr("Decimal")?;
            let obj = dec_cls.call1((d.to_string(),))?;
            Ok(obj.unbind())
        }
        Value::Array(_, items) => {
            let mut py_items = Vec::with_capacity(items.len());
            for item in items {
                py_items.push(value_to_py(py, item)?);
            }
            Ok(PyList::new(py, py_items)?.into_any().unbind())
        }
    }
}
