//! PyO3 PostgreSQL type handle (`RustPgType`) and canonical type spec parser.

use pgdorm_ir::{PgType, RangeSubType};
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;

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
        if custom_name.is_empty() {
            return Err(PyTypeError::new_err("custom PgType name must be non-empty"));
        }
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
        "time" => Ok(PgType::Time),
        "timestamp" => Ok(PgType::Timestamp),
        "timestamptz" => Ok(PgType::Timestamptz),
        "interval" => Ok(PgType::Interval),
        "json" => Ok(PgType::Json),
        "jsonb" => Ok(PgType::Jsonb),
        "jsonpath" => Ok(PgType::Jsonpath),
        "tsvector" => Ok(PgType::Tsvector),
        "tsquery" => Ok(PgType::Tsquery),
        "regconfig" => Ok(PgType::Regconfig),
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
        other if pgdorm_compiler::validate_func_name(other).is_ok() => {
            Ok(PgType::Custom(other.to_string()))
        }
        other => Err(PyTypeError::new_err(format!(
            "unknown PgType spec: {other}"
        ))),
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
        let err_type = err.get_type(py);
        let base_msg = err.value(py).to_string();
        let msg = match row_idx {
            Some(row) => format!("{table}.{column} (row {row}): {base_msg}"),
            None => format!("{table}.{column}: {base_msg}"),
        };
        PyErr::from_type(err_type, msg)
    })
}
