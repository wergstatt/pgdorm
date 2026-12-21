//! Typed coercion of PostgreSQL `jsonb_build_array(...)` cells into native Python values.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyFloat, PyInt, PyList, PyTuple};

use crate::convert::PyTypeCache;

#[derive(Debug, Clone)]
pub(super) enum JsonColKind {
    Identity,
    UInt,
    Float,
    Decimal,
    Uuid,
    Date,
    Time,
    Timestamp,
    Timestamptz,
    Bytea,
    Inet,
    Cidr,
    Tid,
    Range(Box<Self>),
    Array(Box<Self>),
}

impl JsonColKind {
    pub(super) fn from_pg_type(raw: &str) -> Self {
        let lower = raw
            .trim()
            .trim_start_matches("custom:")
            .to_ascii_lowercase();
        if let Some(elem) = lower.strip_suffix("[]") {
            return Self::Array(Box::new(Self::from_pg_type(elem)));
        }
        if lower == "numeric" || lower.starts_with("numeric(") {
            return Self::Decimal;
        }
        match lower.as_str() {
            "float4" | "float8" | "real" | "double precision" => Self::Float,
            "xid" | "oid8" | "xid8" => Self::UInt,
            "uuid" => Self::Uuid,
            "date" => Self::Date,
            "time" | "time without time zone" => Self::Time,
            "timestamp" | "timestamp without time zone" => Self::Timestamp,
            "timestamptz" | "timestamp with time zone" => Self::Timestamptz,
            "bytea" => Self::Bytea,
            "inet" => Self::Inet,
            "cidr" => Self::Cidr,
            "tid" => Self::Tid,
            "daterange" => Self::Range(Box::new(Self::Date)),
            "int4range" | "int8range" => Self::Range(Box::new(Self::Identity)),
            "numrange" => Self::Range(Box::new(Self::Decimal)),
            "tsrange" => Self::Range(Box::new(Self::Timestamp)),
            "tstzrange" => Self::Range(Box::new(Self::Timestamptz)),
            _ => Self::Identity,
        }
    }
}

fn normalize_pg_iso_offset(s: &str) -> std::borrow::Cow<'_, str> {
    let bytes = s.as_bytes();
    if bytes.len() >= 3 {
        let sign = bytes[bytes.len() - 3];
        if (sign == b'+' || sign == b'-')
            && bytes[bytes.len() - 2].is_ascii_digit()
            && bytes[bytes.len() - 1].is_ascii_digit()
        {
            return std::borrow::Cow::Owned(format!("{s}:00"));
        }
    }
    std::borrow::Cow::Borrowed(s)
}

fn decode_hex_bytea(py: Python<'_>, s: &str) -> PyResult<Py<PyAny>> {
    let hex = s.strip_prefix("\\x").unwrap_or(s);
    let (chunks, rem) = hex.as_bytes().as_chunks::<2>();
    if !rem.is_empty() {
        return Err(PyValueError::new_err(format!("invalid hex bytea: {s:?}")));
    }
    let mut out = Vec::with_capacity(chunks.len());
    for chunk in chunks {
        let pair =
            std::str::from_utf8(chunk).map_err(|_| PyValueError::new_err("non-ASCII hex bytea"))?;
        let byte = u8::from_str_radix(pair, 16)
            .map_err(|_| PyValueError::new_err(format!("invalid hex bytea: {s:?}")))?;
        out.push(byte);
    }
    Ok(PyBytes::new(py, &out).into_any().unbind())
}

fn parse_temporal_str(
    py: Python<'_>,
    s: &str,
    kind: &JsonColKind,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    if s == "infinity" {
        return cache.pg_inf_pos(py);
    }
    if s == "-infinity" {
        return cache.pg_inf_neg(py);
    }
    match kind {
        JsonColKind::Date => Ok(cache
            .date_cls
            .bind(py)
            .call_method1("fromisoformat", (s,))?
            .unbind()),
        JsonColKind::Time => Ok(cache
            .time_cls
            .bind(py)
            .call_method1("fromisoformat", (s,))?
            .unbind()),
        JsonColKind::Timestamp => Ok(cache
            .datetime_cls
            .bind(py)
            .call_method1("fromisoformat", (s,))?
            .unbind()),
        JsonColKind::Timestamptz => {
            let norm = normalize_pg_iso_offset(s);
            let dt = cache
                .datetime_cls
                .bind(py)
                .call_method1("fromisoformat", (norm.as_ref(),))?;
            Ok(dt
                .call_method1("astimezone", (cache.utc_tz.bind(py),))?
                .unbind())
        }
        _ => unreachable!("non-temporal kind in parse_temporal_str"),
    }
}

fn split_pg_range_bounds(inner: &str) -> PyResult<(Option<String>, Option<String>)> {
    let mut in_quotes = false;
    let mut chars = inner.char_indices().peekable();
    let mut split_at = None;
    while let Some((idx, ch)) = chars.next() {
        if ch == '\\' && in_quotes {
            let _ = chars.next();
        } else if ch == '"' {
            if in_quotes && chars.peek().is_some_and(|(_, next)| *next == '"') {
                let _ = chars.next();
            } else {
                in_quotes = !in_quotes;
            }
        } else if ch == ',' && !in_quotes {
            split_at = Some(idx);
            break;
        }
    }
    let idx = split_at.ok_or_else(|| PyValueError::new_err(format!("invalid range: {inner:?}")))?;
    Ok((
        unquote_range_bound(&inner[..idx]),
        unquote_range_bound(&inner[idx + 1..]),
    ))
}

fn unquote_range_bound(raw: &str) -> Option<String> {
    if raw.is_empty() {
        return None;
    }
    if raw.len() >= 2 && raw.starts_with('"') && raw.ends_with('"') {
        let mut out = String::with_capacity(raw.len() - 2);
        let mut chars = raw[1..raw.len() - 1].chars().peekable();
        while let Some(ch) = chars.next() {
            if ch == '\\' {
                if let Some(esc) = chars.next() {
                    out.push(esc);
                }
            } else if ch == '"' && chars.peek() == Some(&'"') {
                let _ = chars.next();
                out.push('"');
            } else {
                out.push(ch);
            }
        }
        Some(out)
    } else {
        Some(raw.to_owned())
    }
}

fn decode_range_bound(
    py: Python<'_>,
    bound: Option<String>,
    elem_kind: &JsonColKind,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    let Some(s) = bound else {
        return Ok(py.None());
    };
    match elem_kind {
        JsonColKind::Identity => {
            let v: i64 = s
                .parse()
                .map_err(|_| PyValueError::new_err(format!("invalid int range bound: {s:?}")))?;
            Ok(PyInt::new(py, v).into_any().unbind())
        }
        JsonColKind::Decimal => Ok(cache.decimal_cls.bind(py).call1((s,))?.unbind()),
        JsonColKind::Date | JsonColKind::Timestamp | JsonColKind::Timestamptz => {
            parse_temporal_str(py, &s, elem_kind, cache)
        }
        _ => Ok(s.into_pyobject(py)?.into_any().unbind()),
    }
}

fn decode_range_str(
    py: Python<'_>,
    s: &str,
    elem_kind: &JsonColKind,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    let kwargs = PyDict::new(py);
    if s == "empty" {
        kwargs.set_item("lower", py.None())?;
        kwargs.set_item("upper", py.None())?;
        kwargs.set_item("lower_inc", false)?;
        kwargs.set_item("upper_inc", false)?;
        kwargs.set_item("empty", true)?;
        let range_cls = cache.range_cls(py)?;
        return Ok(range_cls.bind(py).call((), Some(&kwargs))?.unbind());
    }
    let bytes = s.as_bytes();
    if bytes.len() < 3 {
        return Err(PyValueError::new_err(format!(
            "invalid range literal: {s:?}"
        )));
    }
    let lower_inc = bytes[0] == b'[';
    let upper_inc = bytes[bytes.len() - 1] == b']';
    let (lo, hi) = split_pg_range_bounds(&s[1..bytes.len() - 1])?;
    kwargs.set_item("lower", decode_range_bound(py, lo, elem_kind, cache)?)?;
    kwargs.set_item("upper", decode_range_bound(py, hi, elem_kind, cache)?)?;
    kwargs.set_item("lower_inc", lower_inc)?;
    kwargs.set_item("upper_inc", upper_inc)?;
    kwargs.set_item("empty", false)?;
    let range_cls = cache.range_cls(py)?;
    Ok(range_cls.bind(py).call((), Some(&kwargs))?.unbind())
}

pub(super) fn parse_json_uint(
    py: Python<'_>,
    raw: &Bound<'_, PyAny>,
    label: &str,
) -> PyResult<Py<PyAny>> {
    if let Ok(v) = raw.extract::<u64>() {
        return Ok(PyInt::new(py, v).into_any().unbind());
    }
    let s: String = raw.extract()?;
    let v: u64 = s
        .parse()
        .map_err(|_| PyValueError::new_err(format!("invalid {label} JSON value: {s:?}")))?;
    Ok(PyInt::new(py, v).into_any().unbind())
}

pub(super) fn coerce_json_cell(
    py: Python<'_>,
    raw: &Bound<'_, PyAny>,
    kind: &JsonColKind,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    if raw.is_none() {
        return Ok(py.None());
    }
    match kind {
        JsonColKind::Identity => Ok(raw.clone().unbind()),
        JsonColKind::UInt => parse_json_uint(py, raw, "unsigned int"),
        JsonColKind::Float => {
            if raw.is_instance_of::<PyFloat>() {
                Ok(raw.clone().unbind())
            } else if let Ok(v) = raw.extract::<f64>() {
                Ok(PyFloat::new(py, v).into_any().unbind())
            } else {
                let s: String = raw.extract()?;
                let v: f64 = s
                    .parse()
                    .map_err(|_| PyValueError::new_err(format!("invalid float: {s:?}")))?;
                Ok(PyFloat::new(py, v).into_any().unbind())
            }
        }
        JsonColKind::Decimal => Ok(cache.decimal_cls.bind(py).call1((raw,))?.unbind()),
        JsonColKind::Uuid => Ok(cache.uuid_cls.bind(py).call1((raw,))?.unbind()),
        JsonColKind::Date
        | JsonColKind::Time
        | JsonColKind::Timestamp
        | JsonColKind::Timestamptz => {
            let s: String = raw.extract()?;
            parse_temporal_str(py, &s, kind, cache)
        }
        JsonColKind::Bytea => {
            let s: String = raw.extract()?;
            decode_hex_bytea(py, &s)
        }
        JsonColKind::Inet => {
            let s: String = raw.extract()?;
            let fn_obj = if s.contains('/') {
                &cache.ip_interface_fn
            } else {
                &cache.ip_address_fn
            };
            Ok(fn_obj.bind(py).call1((s,))?.unbind())
        }
        JsonColKind::Cidr => {
            let kwargs = PyDict::new(py);
            kwargs.set_item("strict", false)?;
            Ok(cache
                .ip_network_fn
                .bind(py)
                .call((raw,), Some(&kwargs))?
                .unbind())
        }
        JsonColKind::Tid => {
            let s: String = raw.extract()?;
            let (block, offset) = pgdorm_ir::value::parse_tid(&s)
                .ok_or_else(|| PyValueError::new_err(format!("invalid tid literal: {s:?}")))?;
            let py_b = PyInt::new(py, block).into_any();
            let py_o = PyInt::new(py, offset).into_any();
            Ok(PyTuple::new(py, [py_b, py_o])?.into_any().unbind())
        }
        JsonColKind::Range(elem) => {
            let s: String = raw.extract()?;
            decode_range_str(py, &s, elem, cache)
        }
        JsonColKind::Array(elem) => {
            let seq = raw.cast::<PyList>()?;
            let mut items = Vec::with_capacity(seq.len());
            for item in seq.iter() {
                items.push(coerce_json_cell(py, &item, elem, cache)?);
            }
            Ok(PyList::new(py, items)?.into_any().unbind())
        }
    }
}
