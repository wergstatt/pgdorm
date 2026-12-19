//! Direct Python <-> Rust `pgdorm_ir::Value` and `PgType` conversion using `PyOnceLock` caches.

mod params;

use pgdorm_ir::{
    civil_from_pg_days, civil_from_pg_micros, validate_custom_pg_type, PgRange, PgType,
    RangeSubType, Value,
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

pub use params::py_to_value;
pub(crate) use params::py_to_value_ctx;

pub(crate) struct PyTypeCache {
    pub(crate) enum_cls: Py<PyAny>,
    pub(crate) uuid_cls: Py<PyAny>,
    pub(crate) decimal_cls: Py<PyAny>,
    pub(crate) datetime_cls: Py<PyAny>,
    pub(crate) date_cls: Py<PyAny>,
    pub(crate) time_cls: Py<PyAny>,
    pub(crate) timedelta_cls: Py<PyAny>,
    pub(crate) utc_tz: Py<PyAny>,
    pub(crate) pg_epoch_dt: Py<PyAny>,
    pub(crate) pg_epoch_naive_dt: Py<PyAny>,
    pub(crate) pg_epoch_date: Py<PyAny>,
    pub(crate) ip_address_fn: Py<PyAny>,
    pub(crate) ip_interface_fn: Py<PyAny>,
    pub(crate) ip_network_fn: Py<PyAny>,
    pub(crate) pg_inf_pos: Py<PyAny>,
    pub(crate) pg_inf_neg: Py<PyAny>,
    pub(crate) range_cls: Py<PyAny>,
    pub(crate) dump_json: Py<PyAny>,
    pub(crate) json_loads: Py<PyAny>,
}

static PY_TYPE_CACHE: PyOnceLock<PyTypeCache> = PyOnceLock::new();

pub(crate) fn py_types(py: Python<'_>) -> PyResult<&'static PyTypeCache> {
    PY_TYPE_CACHE.get_or_try_init(py, || {
        let dt_mod = py.import("datetime")?;
        let datetime_cls_bound = dt_mod.getattr("datetime")?;
        let date_cls_bound = dt_mod.getattr("date")?;
        let utc_tz_bound = dt_mod.getattr("timezone")?.getattr("utc")?;
        let ip_mod = py.import("ipaddress")?;
        let model_mod = py.import("pgdorm.model")?;
        let pg_inf_cls = py.import("pgdorm.enums")?.getattr("PgInfinity")?;
        Ok(PyTypeCache {
            enum_cls: py.import("enum")?.getattr("Enum")?.unbind(),
            uuid_cls: py.import("uuid")?.getattr("UUID")?.unbind(),
            decimal_cls: py.import("decimal")?.getattr("Decimal")?.unbind(),
            pg_epoch_dt: datetime_cls_bound
                .call1((2000, 1, 1, 0, 0, 0, 0, &utc_tz_bound))?
                .unbind(),
            pg_epoch_naive_dt: datetime_cls_bound.call1((2000, 1, 1, 0, 0, 0, 0))?.unbind(),
            pg_epoch_date: date_cls_bound.call1((2000, 1, 1))?.unbind(),
            datetime_cls: datetime_cls_bound.unbind(),
            date_cls: date_cls_bound.unbind(),
            time_cls: dt_mod.getattr("time")?.unbind(),
            timedelta_cls: dt_mod.getattr("timedelta")?.unbind(),
            utc_tz: utc_tz_bound.unbind(),
            ip_address_fn: ip_mod.getattr("ip_address")?.unbind(),
            ip_interface_fn: ip_mod.getattr("ip_interface")?.unbind(),
            ip_network_fn: ip_mod.getattr("ip_network")?.unbind(),
            pg_inf_pos: pg_inf_cls.getattr("POSITIVE")?.unbind(),
            pg_inf_neg: pg_inf_cls.getattr("NEGATIVE")?.unbind(),
            range_cls: model_mod.getattr("Range")?.unbind(),
            dump_json: model_mod.getattr("dump_json")?.unbind(),
            json_loads: py.import("json")?.getattr("loads")?.unbind(),
        })
    })
}

fn temporal_value_to_py(py: Python<'_>, val: Value) -> PyResult<Py<PyAny>> {
    let cache = py_types(py)?;
    match val {
        Value::DateDays(days) => {
            if days == i32::MAX {
                return Ok(cache.pg_inf_pos.clone_ref(py));
            }
            if days == i32::MIN {
                return Ok(cache.pg_inf_neg.clone_ref(py));
            }
            let (y, m, d) = civil_from_pg_days(days);
            if !(1..=9999).contains(&y) {
                return Err(PyValueError::new_err(
                    "PostgreSQL DATE out of Python date range",
                ));
            }
            Ok(cache.date_cls.bind(py).call1((y, m, d))?.unbind())
        }
        Value::TimeMicros(us) => {
            if !(0..86_400_000_000).contains(&us) {
                return Err(PyValueError::new_err(
                    "PostgreSQL TIME out of Python time range (00:00:00..24:00:00)",
                ));
            }
            let secs = us / 1_000_000;
            let rem = (us % 1_000_000) as u32;
            let (h, m, s) = (
                (secs / 3_600) as u8,
                ((secs % 3_600) / 60) as u8,
                (secs % 60) as u8,
            );
            Ok(cache.time_cls.bind(py).call1((h, m, s, rem))?.unbind())
        }
        Value::TimestampMicros(pg_us) | Value::TimestamptzMicros(pg_us) => {
            if pg_us == i64::MAX {
                return Ok(cache.pg_inf_pos.clone_ref(py));
            }
            if pg_us == i64::MIN {
                return Ok(cache.pg_inf_neg.clone_ref(py));
            }
            let (y, mo, d, h, mi, s, us) = civil_from_pg_micros(pg_us).ok_or_else(|| {
                PyValueError::new_err(
                    "PostgreSQL TIMESTAMP/TIMESTAMPTZ out of Python datetime range",
                )
            })?;
            let dt = if matches!(val, Value::TimestamptzMicros(_)) {
                cache.datetime_cls.bind(py).call1((
                    y,
                    mo,
                    d,
                    h,
                    mi,
                    s,
                    us,
                    cache.utc_tz.bind(py),
                ))?
            } else {
                cache
                    .datetime_cls
                    .bind(py)
                    .call1((y, mo, d, h, mi, s, us))?
            };
            Ok(dt.unbind())
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            if (months, days, micros) == (i32::MAX, i32::MAX, i64::MAX) {
                return Ok(cache.pg_inf_pos.clone_ref(py));
            }
            if (months, days, micros) == (i32::MIN, i32::MIN, i64::MIN) {
                return Ok(cache.pg_inf_neg.clone_ref(py));
            }
            if months == 0 {
                Ok(cache
                    .timedelta_cls
                    .bind(py)
                    .call1((i64::from(days), 0, micros))?
                    .unbind())
            } else {
                let dict = PyDict::new(py);
                dict.set_item("months", months)?;
                dict.set_item("days", days)?;
                dict.set_item("microseconds", micros)?;
                Ok(dict.into_any().unbind())
            }
        }
        _ => unreachable!("non-temporal Value passed to temporal_value_to_py"),
    }
}

fn inet_to_py(py: Python<'_>, family: u8, bits: u8, addr: &[u8]) -> PyResult<Py<PyAny>> {
    let cache = py_types(py)?;
    let raw = PyBytes::new(py, addr);
    let is_host = (family == 2 && bits == 32) || (family == 3 && bits == 128);
    let obj = if is_host {
        cache.ip_address_fn.bind(py).call1((raw,))?
    } else {
        cache.ip_interface_fn.bind(py).call1(((raw, bits),))?
    };
    Ok(obj.unbind())
}

fn cidr_to_py(py: Python<'_>, bits: u8, addr: &[u8]) -> PyResult<Py<PyAny>> {
    let cache = py_types(py)?;
    let raw = PyBytes::new(py, addr);
    let kwargs = PyDict::new(py);
    kwargs.set_item("strict", false)?;
    let obj = cache
        .ip_network_fn
        .bind(py)
        .call(((raw, bits),), Some(&kwargs))?;
    Ok(obj.unbind())
}

fn range_to_py(py: Python<'_>, range: PgRange) -> PyResult<Py<PyAny>> {
    let cache = py_types(py)?;
    let bound_to_py = |v: Option<Box<Value>>| -> PyResult<Py<PyAny>> {
        v.map_or_else(|| Ok(py.None()), |b| value_to_py(py, *b))
    };
    let kwargs = PyDict::new(py);
    kwargs.set_item("lower", bound_to_py(range.lower)?)?;
    kwargs.set_item("upper", bound_to_py(range.upper)?)?;
    kwargs.set_item("lower_inc", range.lower_inc)?;
    kwargs.set_item("upper_inc", range.upper_inc)?;
    kwargs.set_item("empty", range.empty)?;
    Ok(cache.range_cls.bind(py).call((), Some(&kwargs))?.unbind())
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
            let obj = py_types(py)?
                .uuid_cls
                .bind(py)
                .call1((py.None(), PyBytes::new(py, u.as_bytes())))?;
            Ok(obj.unbind())
        }
        Value::DateDays(_)
        | Value::TimeMicros(_)
        | Value::TimestampMicros(_)
        | Value::TimestamptzMicros(_)
        | Value::Interval { .. } => temporal_value_to_py(py, val),
        Value::Numeric(d) => Ok(py_types(py)?
            .decimal_cls
            .bind(py)
            .call1((d.to_string(),))?
            .unbind()),
        Value::Json(s) | Value::Jsonb(s) => {
            Ok(py_types(py)?.json_loads.bind(py).call1((s,))?.unbind())
        }
        Value::Inet { family, bits, addr } => inet_to_py(py, family, bits, &addr),
        Value::Cidr { bits, addr, .. } => cidr_to_py(py, bits, &addr),
        Value::Range(_, range) => range_to_py(py, range),
        Value::Oid8(v) | Value::Xid8(v) => Ok(PyInt::new(py, v).into_any().unbind()),
        Value::PgLsn(v) => {
            let s = pgdorm_ir::value::format_pg_lsn(v);
            Ok(PyString::new(py, &s).into_any().unbind())
        }
        Value::Tid(b, o) => {
            let py_b = PyInt::new(py, b).into_any();
            let py_o = PyInt::new(py, o).into_any();
            Ok(PyTuple::new(py, [py_b, py_o])?.into_any().unbind())
        }
        Value::Array(_, items) => {
            let py_items: Vec<_> = items
                .into_iter()
                .map(|i| value_to_py(py, i))
                .collect::<PyResult<_>>()?;
            Ok(PyList::new(py, py_items)?.into_any().unbind())
        }
        Value::Record(fields) => {
            let py_fields: Vec<_> = fields
                .into_iter()
                .map(|f| value_to_py(py, f))
                .collect::<PyResult<_>>()?;
            Ok(PyTuple::new(py, py_fields)?.into_any().unbind())
        }
    }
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

/// `FromPyObject` wrapper accepting either a pre-resolved `RustPgType` or a canonical `str` spec.
#[derive(Debug, Clone)]
pub struct PyPgTypeArg(pub PgType);

impl<'a, 'py> FromPyObject<'a, 'py> for PyPgTypeArg {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        Ok(Self(extract_pg_type(&obj)?))
    }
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
        let mut parts = rest.split(',').map(|s| s.trim().parse::<u16>());
        let p = parts
            .next()
            .and_then(Result::ok)
            .ok_or_else(|| PyTypeError::new_err(spec.to_string()))?;
        let scale = match (parts.next(), parts.next()) {
            (None, _) => None,
            (Some(Ok(s)), None) => Some(s),
            _ => {
                return Err(PyTypeError::new_err(format!(
                    "invalid numeric spec: {spec}"
                )))
            }
        };
        return Ok(PgType::Numeric {
            precision: Some(p),
            scale,
        });
    }
    if let Some(custom_name) = spec.strip_prefix("custom:") {
        validate_custom_pg_type(custom_name).map_err(|e| PyTypeError::new_err(e.to_string()))?;
        return Ok(PgType::Custom(custom_name.to_string()));
    }
    match spec {
        "bool" | "boolean" => Ok(PgType::Bool),
        "int2" | "smallint" => Ok(PgType::Int2),
        "int4" | "int" | "integer" => Ok(PgType::Int4),
        "int8" | "bigint" => Ok(PgType::Int8),
        "float4" | "real" => Ok(PgType::Float4),
        "float8" | "double precision" => Ok(PgType::Float8),
        "text" | "character varying" => Ok(PgType::Text),
        "bytea" => Ok(PgType::Bytea),
        "uuid" => Ok(PgType::Uuid),
        "date" => Ok(PgType::Date),
        "time" | "time without time zone" => Ok(PgType::Time),
        "timestamp" | "timestamp without time zone" => Ok(PgType::Timestamp),
        "timestamptz" | "timestamp with time zone" => Ok(PgType::Timestamptz),
        "interval" => Ok(PgType::Interval),
        "json" => Ok(PgType::Json),
        "jsonb" => Ok(PgType::Jsonb),
        "jsonpath" => Ok(PgType::Jsonpath),
        "tsvector" => Ok(PgType::Tsvector),
        "tsquery" => Ok(PgType::Tsquery),
        "regconfig" => Ok(PgType::Regconfig),
        "inet" => Ok(PgType::Inet),
        "cidr" => Ok(PgType::Cidr),
        "int4range" => Ok(PgType::Range(RangeSubType::Int4)),
        "int8range" => Ok(PgType::Range(RangeSubType::Int8)),
        "numrange" => Ok(PgType::Range(RangeSubType::Numeric)),
        "tsrange" => Ok(PgType::Range(RangeSubType::Timestamp)),
        "tstzrange" => Ok(PgType::Range(RangeSubType::Timestamptz)),
        "daterange" => Ok(PgType::Range(RangeSubType::Date)),
        "xid" => Ok(PgType::Xid),
        "oid8" => Ok(PgType::Oid8),
        "xid8" => Ok(PgType::Xid8),
        "pg_lsn" => Ok(PgType::PgLsn),
        "tid" => Ok(PgType::Tid),
        "record" => Ok(PgType::Record),
        "numeric" => Ok(PgType::Numeric {
            precision: None,
            scale: None,
        }),
        other if validate_custom_pg_type(other).is_ok() => {
            Ok(PgType::Custom(other.trim().to_string()))
        }
        other => Err(PyTypeError::new_err(format!(
            "unknown PgType spec: {other}"
        ))),
    }
}
