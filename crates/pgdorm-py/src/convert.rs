//! Direct Python <-> Rust `pgdorm_ir::Value` and `PgType` conversion using `GILOnceCell` caches.

use pgdorm_ir::{PgNumeric, PgRange, PgType, RangeSubType, Value};
use pgdorm_wire::civil_from_pg_micros;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use uuid::Uuid;

struct PyTypeCache {
    enum_cls: Py<PyAny>,
    uuid_cls: Py<PyAny>,
    decimal_cls: Py<PyAny>,
    datetime_cls: Py<PyAny>,
    date_cls: Py<PyAny>,
    time_cls: Py<PyAny>,
    timedelta_cls: Py<PyAny>,
    utc_tz: Py<PyAny>,
    pg_epoch_dt: Py<PyAny>,
    pg_epoch_naive_dt: Py<PyAny>,
    pg_epoch_date: Py<PyAny>,
    ip_address_fn: Py<PyAny>,
    ip_interface_fn: Py<PyAny>,
    range_cls: Py<PyAny>,
    dump_json: Py<PyAny>,
    json_loads: Py<PyAny>,
}

static PY_TYPE_CACHE: PyOnceLock<PyTypeCache> = PyOnceLock::new();

fn py_types(py: Python<'_>) -> PyResult<&PyTypeCache> {
    PY_TYPE_CACHE.get_or_try_init(py, || {
        let enum_cls = py.import("enum")?.getattr("Enum")?.unbind();
        let uuid_cls = py.import("uuid")?.getattr("UUID")?.unbind();
        let decimal_cls = py.import("decimal")?.getattr("Decimal")?.unbind();
        let dt_mod = py.import("datetime")?;
        let datetime_cls_bound = dt_mod.getattr("datetime")?;
        let date_cls_bound = dt_mod.getattr("date")?;
        let time_cls = dt_mod.getattr("time")?.unbind();
        let timedelta_cls = dt_mod.getattr("timedelta")?.unbind();
        let utc_tz_bound = dt_mod.getattr("timezone")?.getattr("utc")?;
        let pg_epoch_dt = datetime_cls_bound
            .call1((2000, 1, 1, 0, 0, 0, 0, &utc_tz_bound))?
            .unbind();
        let pg_epoch_naive_dt = datetime_cls_bound.call1((2000, 1, 1, 0, 0, 0, 0))?.unbind();
        let pg_epoch_date = date_cls_bound.call1((2000, 1, 1))?.unbind();
        let ip_mod = py.import("ipaddress")?;
        let ip_address_fn = ip_mod.getattr("ip_address")?.unbind();
        let ip_interface_fn = ip_mod.getattr("ip_interface")?.unbind();
        let schema_mod = py.import("pgdorm.schema")?;
        let range_cls = schema_mod.getattr("Range")?.unbind();
        let dump_json = schema_mod.getattr("dump_json")?.unbind();
        let json_mod = py.import("json")?;
        let json_loads = json_mod.getattr("loads")?.unbind();
        Ok(PyTypeCache {
            enum_cls,
            uuid_cls,
            decimal_cls,
            datetime_cls: datetime_cls_bound.unbind(),
            date_cls: date_cls_bound.unbind(),
            time_cls,
            timedelta_cls,
            utc_tz: utc_tz_bound.unbind(),
            pg_epoch_dt,
            pg_epoch_naive_dt,
            pg_epoch_date,
            ip_address_fn,
            ip_interface_fn,
            range_cls,
            dump_json,
            json_loads,
        })
    })
}

/// Generate a monotonic RFC 9562 UUIDv7 in Rust matching PostgreSQL 18's `uuidv7()`.
#[pyfunction]
pub fn new_uuidv7(py: Python<'_>) -> PyResult<Py<PyAny>> {
    let u = Uuid::now_v7();
    let cache = py_types(py)?;
    let obj = cache
        .uuid_cls
        .bind(py)
        .call1((py.None(), PyBytes::new(py, u.as_bytes())))?;
    Ok(obj.unbind())
}

/// Frozen PyO3 PostgreSQL type handle resolved once per `Col` (M8 / O11 / O14).
#[pyclass(name = "RustPgType", frozen, eq, hash, from_py_object)]
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct PyPgType {
    pub inner: PgType,
}

#[pymethods]
impl PyPgType {
    #[staticmethod]
    fn parse(spec: &str) -> PyResult<Self> {
        Ok(Self {
            inner: parse_pg_type(spec)?,
        })
    }

    #[getter]
    fn sql(&self) -> String {
        self.inner.sql_name()
    }

    #[getter]
    fn canonical(&self) -> String {
        self.inner.sql_name().to_lowercase()
    }

    #[getter]
    fn oid(&self) -> u32 {
        self.inner.pg_oid()
    }

    fn __repr__(&self) -> String {
        format!("RustPgType({:?})", self.inner.sql_name())
    }
}

/// Extract a `PgType` from either a pre-resolved `RustPgType` (zero parse) or a `str` spec.
pub fn extract_pg_type(obj: &Bound<'_, PyAny>) -> PyResult<PgType> {
    if let Ok(r) = obj.extract::<PyRef<'_, PyPgType>>() {
        return Ok(r.inner.clone());
    }
    let s: &str = obj.extract()?;
    parse_pg_type(s)
}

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
    if let Some(custom_name) = spec.strip_prefix("custom:") {
        if custom_name.is_empty() {
            return Err(PyTypeError::new_err("custom PgType name must be non-empty"));
        }
        return Ok(PgType::Custom(custom_name.to_string()));
    }
    match spec {
        "bool" => Ok(PgType::Bool),
        "int2" => Ok(PgType::Int2),
        "int4" => Ok(PgType::Int4),
        "int8" => Ok(PgType::Int8),
        "float4" => Ok(PgType::Float4),
        "float8" => Ok(PgType::Float8),
        "text" => Ok(PgType::Text),
        "bytea" => Ok(PgType::Bytea),
        "uuid" => Ok(PgType::Uuid),
        "date" => Ok(PgType::Date),
        "time" => Ok(PgType::Time),
        "timestamp" => Ok(PgType::Timestamp),
        "timestamptz" => Ok(PgType::Timestamptz),
        "interval" => Ok(PgType::Interval),
        "json" => Ok(PgType::Json),
        "jsonb" => Ok(PgType::Jsonb),
        "inet" => Ok(PgType::Inet),
        "int4range" => Ok(PgType::Range(RangeSubType::Int4)),
        "int8range" => Ok(PgType::Range(RangeSubType::Int8)),
        "tstzrange" => Ok(PgType::Range(RangeSubType::Timestamptz)),
        "daterange" => Ok(PgType::Range(RangeSubType::Date)),
        "xid" => Ok(PgType::Xid),
        "record" => Ok(PgType::Record),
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
    let py = obj.py();
    let cache = py_types(py)?;
    if obj.is_instance(cache.enum_cls.bind(py))? {
        return py_to_value(&obj.getattr("value")?, pg_type);
    }
    match pg_type {
        PgType::Bool => Ok(Value::Bool(obj.extract::<bool>()?)),
        PgType::Int2 => Ok(Value::Int2(obj.extract::<i16>()?)),
        PgType::Int4 => Ok(Value::Int4(obj.extract::<i32>()?)),
        PgType::Xid => Ok(Value::Int4(obj.extract::<u32>()? as i32)),
        PgType::Record => Err(PyTypeError::new_err(
            "cannot bind anonymous RECORD parameter directly",
        )),
        PgType::Int8 => Ok(Value::Int8(obj.extract::<i64>()?)),
        PgType::Float4 => Ok(Value::Float4(obj.extract::<f32>()?)),
        PgType::Float8 => Ok(Value::Float8(obj.extract::<f64>()?)),
        PgType::Text | PgType::Varchar(_) => Ok(Value::Text(obj.extract::<String>()?)),
        PgType::Custom(_) => {
            let s: String = obj.str()?.extract()?;
            Ok(Value::Text(s))
        }
        PgType::Bytea => Ok(Value::Bytea(obj.extract::<Vec<u8>>()?)),
        PgType::Uuid => {
            let bytes: Vec<u8> = obj.getattr("bytes")?.extract()?;
            let arr: [u8; 16] = bytes
                .try_into()
                .map_err(|_| PyTypeError::new_err("UUID.bytes must be 16 bytes"))?;
            Ok(Value::Uuid(Uuid::from_bytes(arr)))
        }
        PgType::Date => {
            let delta = obj.call_method1("__sub__", (cache.pg_epoch_date.bind(py),))?;
            let days: i32 = delta.getattr("days")?.extract()?;
            Ok(Value::DateDays(days))
        }
        PgType::Time => {
            let h: i64 = obj.getattr("hour")?.extract()?;
            let m: i64 = obj.getattr("minute")?.extract()?;
            let s: i64 = obj.getattr("second")?.extract()?;
            let us: i64 = obj.getattr("microsecond")?.extract()?;
            Ok(Value::TimeMicros(
                ((h * 3_600) + (m * 60) + s) * 1_000_000 + us,
            ))
        }
        PgType::Timestamp => {
            let delta = obj.call_method1("__sub__", (cache.pg_epoch_naive_dt.bind(py),))?;
            let days: i64 = delta.getattr("days")?.extract()?;
            let secs: i64 = delta.getattr("seconds")?.extract()?;
            let micros: i64 = delta.getattr("microseconds")?.extract()?;
            Ok(Value::TimestampMicros(
                (days * 86_400 + secs) * 1_000_000 + micros,
            ))
        }
        PgType::Timestamptz => {
            let tzinfo = obj.getattr("tzinfo")?;
            if tzinfo.is_none() {
                return Err(PyTypeError::new_err(
                    "TIMESTAMPTZ requires a timezone-aware datetime",
                ));
            }
            let utc_dt = obj.call_method1("astimezone", (cache.utc_tz.bind(py),))?;
            let delta = utc_dt.call_method1("__sub__", (cache.pg_epoch_dt.bind(py),))?;
            let days: i64 = delta.getattr("days")?.extract()?;
            let secs: i64 = delta.getattr("seconds")?.extract()?;
            let micros: i64 = delta.getattr("microseconds")?.extract()?;
            let pg_micros = (days * 86_400 + secs) * 1_000_000 + micros;
            Ok(Value::TimestamptzMicros(pg_micros))
        }
        PgType::Interval => {
            let days: i32 = obj.getattr("days")?.extract()?;
            let secs: i64 = obj.getattr("seconds")?.extract()?;
            let micros: i64 = obj.getattr("microseconds")?.extract()?;
            Ok(Value::Interval {
                micros: secs * 1_000_000 + micros,
                days,
                months: 0,
            })
        }
        PgType::Numeric { .. } => {
            let s: String = obj.str()?.extract()?;
            let n: PgNumeric = s
                .parse()
                .map_err(|e| PyTypeError::new_err(format!("invalid Decimal '{s}': {e}")))?;
            Ok(Value::Numeric(n))
        }
        PgType::Json => {
            let dumped: String = cache.dump_json.bind(py).call1((obj,))?.extract()?;
            Ok(Value::Json(dumped))
        }
        PgType::Jsonb => {
            let dumped: String = cache.dump_json.bind(py).call1((obj,))?.extract()?;
            Ok(Value::Jsonb(dumped))
        }
        PgType::Inet => {
            let iface = cache.ip_interface_fn.bind(py).call1((obj,))?;
            let version: u8 = iface.getattr("version")?.extract()?;
            let family = if version == 4 { 2u8 } else { 3u8 };
            let bits: u8 = iface.getattr("network")?.getattr("prefixlen")?.extract()?;
            let addr: Vec<u8> = iface.getattr("packed")?.extract()?;
            Ok(Value::Inet { family, bits, addr })
        }
        PgType::Range(sub) => {
            let empty: bool = obj.getattr("empty")?.extract()?;
            if empty {
                return Ok(Value::Range(
                    *sub,
                    PgRange {
                        empty: true,
                        lower: None,
                        upper: None,
                        lower_inc: false,
                        upper_inc: false,
                    },
                ));
            }
            let elem_ty = sub.elem_pg_type();
            let lower_obj = obj.getattr("lower")?;
            let upper_obj = obj.getattr("upper")?;
            let lower = if lower_obj.is_none() {
                None
            } else {
                Some(Box::new(py_to_value(&lower_obj, &elem_ty)?))
            };
            let upper = if upper_obj.is_none() {
                None
            } else {
                Some(Box::new(py_to_value(&upper_obj, &elem_ty)?))
            };
            let lower_inc: bool = obj.getattr("lower_inc")?.extract()?;
            let upper_inc: bool = obj.getattr("upper_inc")?.extract()?;
            Ok(Value::Range(
                *sub,
                PgRange {
                    empty: false,
                    lower,
                    upper,
                    lower_inc,
                    upper_inc,
                },
            ))
        }
        PgType::Array(inner) => {
            let seq = obj.cast::<PyList>()?;
            let mut out = Vec::with_capacity(seq.len());
            for item in seq.iter() {
                out.push(py_to_value(&item, inner)?);
            }
            Ok(Value::Array((**inner).clone(), out))
        }
    }
}

/// Convert a decoded Rust `Value` directly into a Python object using cached stdlib classes.
pub fn value_to_py(py: Python<'_>, val: Value) -> PyResult<Py<PyAny>> {
    match val {
        Value::Null => Ok(py.None()),
        Value::Bool(b) => Ok(PyBool::new(py, b).to_owned().into_any().unbind()),
        Value::Int2(v) => Ok(PyInt::new(py, v).into_any().unbind()),
        Value::Int4(v) => Ok(PyInt::new(py, v).into_any().unbind()),
        Value::Int8(v) => Ok(PyInt::new(py, v).into_any().unbind()),
        Value::Float4(v) => Ok(PyFloat::new(py, f64::from(v)).into_any().unbind()),
        Value::Float8(v) => Ok(PyFloat::new(py, v).into_any().unbind()),
        Value::Text(s) => Ok(PyString::new(py, &s).into_any().unbind()),
        Value::Bytea(b) => Ok(PyBytes::new(py, &b).into_any().unbind()),
        Value::Uuid(u) => {
            let cache = py_types(py)?;
            let obj = cache
                .uuid_cls
                .bind(py)
                .call1((py.None(), PyBytes::new(py, u.as_bytes())))?;
            Ok(obj.unbind())
        }
        Value::DateDays(days) => {
            let (year, month, day, ..) = civil_from_pg_micros(i64::from(days) * 86_400 * 1_000_000)
                .ok_or_else(|| PyValueError::new_err("PostgreSQL DATE out of Python date range"))?;
            let cache = py_types(py)?;
            let d = cache.date_cls.bind(py).call1((year, month, day))?;
            Ok(d.unbind())
        }
        Value::TimeMicros(us) => {
            let secs = us.div_euclid(1_000_000);
            let rem = us.rem_euclid(1_000_000) as u32;
            let hour = (secs / 3_600) as u8;
            let minute = ((secs % 3_600) / 60) as u8;
            let second = (secs % 60) as u8;
            let cache = py_types(py)?;
            let t = cache.time_cls.bind(py).call1((hour, minute, second, rem))?;
            Ok(t.unbind())
        }
        Value::TimestampMicros(pg_micros) => {
            let (year, month, day, hour, minute, second, micros) = civil_from_pg_micros(pg_micros)
                .ok_or_else(|| {
                    PyValueError::new_err("PostgreSQL TIMESTAMP out of Python datetime range")
                })?;
            let cache = py_types(py)?;
            let dt = cache
                .datetime_cls
                .bind(py)
                .call1((year, month, day, hour, minute, second, micros))?;
            Ok(dt.unbind())
        }
        Value::TimestamptzMicros(pg_micros) => {
            let (year, month, day, hour, minute, second, micros) = civil_from_pg_micros(pg_micros)
                .ok_or_else(|| {
                    PyValueError::new_err(
                        "PostgreSQL TIMESTAMPTZ 'infinity'/'-infinity' or out-of-range value \
                         cannot be represented as Python datetime",
                    )
                })?;
            let cache = py_types(py)?;
            let dt = cache.datetime_cls.bind(py).call1((
                year,
                month,
                day,
                hour,
                minute,
                second,
                micros,
                cache.utc_tz.bind(py),
            ))?;
            Ok(dt.unbind())
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            let cache = py_types(py)?;
            let total_days = i64::from(days) + i64::from(months) * 30;
            let td = cache
                .timedelta_cls
                .bind(py)
                .call1((total_days, 0, micros))?;
            Ok(td.unbind())
        }
        Value::Numeric(d) => {
            let cache = py_types(py)?;
            let obj = cache.decimal_cls.bind(py).call1((d.to_string(),))?;
            Ok(obj.unbind())
        }
        Value::Json(s) | Value::Jsonb(s) => {
            let cache = py_types(py)?;
            let obj = cache.json_loads.bind(py).call1((s,))?;
            Ok(obj.unbind())
        }
        Value::Inet { family, bits, addr } => {
            let cache = py_types(py)?;
            let raw = PyBytes::new(py, &addr);
            let is_host = (family == 2 && bits == 32) || (family == 3 && bits == 128);
            let obj = if is_host {
                cache.ip_address_fn.bind(py).call1((raw,))?
            } else {
                cache.ip_interface_fn.bind(py).call1(((raw, bits),))?
            };
            Ok(obj.unbind())
        }
        Value::Range(_, range) => {
            let cache = py_types(py)?;
            let lower = match range.lower {
                Some(v) => value_to_py(py, *v)?,
                None => py.None(),
            };
            let upper = match range.upper {
                Some(v) => value_to_py(py, *v)?,
                None => py.None(),
            };
            let kwargs = PyDict::new(py);
            kwargs.set_item("lower", lower)?;
            kwargs.set_item("upper", upper)?;
            kwargs.set_item("lower_inc", range.lower_inc)?;
            kwargs.set_item("upper_inc", range.upper_inc)?;
            kwargs.set_item("empty", range.empty)?;
            let obj = cache.range_cls.bind(py).call((), Some(&kwargs))?;
            Ok(obj.unbind())
        }
        Value::Array(_, items) => {
            let mut py_items = Vec::with_capacity(items.len());
            for item in items {
                py_items.push(value_to_py(py, item)?);
            }
            Ok(PyList::new(py, py_items)?.into_any().unbind())
        }
        Value::Record(fields) => {
            let mut py_fields = Vec::with_capacity(fields.len());
            for field in fields {
                py_fields.push(value_to_py(py, field)?);
            }
            Ok(PyTuple::new(py, py_fields)?.into_any().unbind())
        }
    }
}
