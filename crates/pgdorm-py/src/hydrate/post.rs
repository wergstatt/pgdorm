//! Per-column hydration post-processing: non-null guards, PgInfinity checks, Interval modes,
//! custom `TypeDecorator` decoding, and enum coercion.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::convert::py_types;

pub(super) fn oids_compatible(expected: u32, actual: u32) -> bool {
    if expected == 0 || actual == 0 || expected == actual {
        return true;
    }
    const FAMILIES: &[&[u32]] = &[
        &[18, 19, 25, 194, 1042, 1043, 2275],
        &[20, 21, 23, 26, 28],
        &[22, 1005, 1007, 1016],
        &[700, 701],
        &[114, 3802],
        &[1114, 1184],
        &[650, 869],
    ];
    FAMILIES
        .iter()
        .any(|fam| fam.contains(&expected) && fam.contains(&actual))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub(super) enum IntervalHydrateMode {
    #[default]
    None,
    /// `Col[timedelta]`: reject month-bearing PostgreSQL intervals instead of returning a dict.
    TimedeltaOnly,
    /// `Col[pg.Interval]`: always return `pg.Interval`, converting zero-month `timedelta`s too.
    PgInterval,
}

impl IntervalHydrateMode {
    fn from_key(key: &str) -> Self {
        match key {
            "timedelta" => Self::TimedeltaOnly,
            "pg_interval" => Self::PgInterval,
            _ => Self::None,
        }
    }
}

pub(super) struct ColPostProcess {
    enum_cls: Option<Py<PyAny>>,
    type_decorator: Option<Py<PyAny>>,
    non_null: bool,
    reject_infinity: bool,
    interval_mode: IntervalHydrateMode,
    label: String,
}

impl ColPostProcess {
    pub(super) fn from_col_desc(col_desc: &Bound<'_, PyAny>) -> PyResult<Self> {
        let opt = |attr: &str| -> PyResult<Option<Py<PyAny>>> {
            let v = col_desc.getattr(attr)?;
            Ok(if v.is_none() { None } else { Some(v.unbind()) })
        };
        let nullable: bool = col_desc.getattr("nullable")?.extract()?;
        let pg_type: String = col_desc.getattr("pg_type")?.extract()?;
        let allows_infinity: bool = col_desc
            .getattr("allows_infinity")
            .and_then(|v| v.extract())
            .unwrap_or(false);
        let is_pg_interval: bool = col_desc
            .getattr("is_pg_interval")
            .and_then(|v| v.extract())
            .unwrap_or(false);
        let qualifier: String = col_desc
            .getattr("qualifier")
            .and_then(|v| v.extract())
            .unwrap_or_default();
        let name: String = col_desc
            .getattr("name")
            .and_then(|v| v.extract())
            .unwrap_or_default();
        let label = if qualifier.is_empty() {
            name
        } else {
            format!("{qualifier}.{name}")
        };
        let reject_infinity = !allows_infinity
            && matches!(
                pg_type.as_str(),
                "date" | "timestamp" | "timestamptz" | "interval"
            );
        let interval_mode = if is_pg_interval {
            IntervalHydrateMode::PgInterval
        } else if pg_type == "interval" {
            IntervalHydrateMode::TimedeltaOnly
        } else {
            IntervalHydrateMode::None
        };
        Ok(Self {
            enum_cls: opt("enum_type")?,
            type_decorator: opt("type_decorator")?,
            non_null: !nullable,
            reject_infinity,
            interval_mode,
            label,
        })
    }

    pub(super) fn from_pair(enum_obj: &Bound<'_, PyAny>, dec_obj: &Bound<'_, PyAny>) -> Self {
        Self {
            enum_cls: (!enum_obj.is_none()).then(|| enum_obj.clone().unbind()),
            type_decorator: (!dec_obj.is_none()).then(|| dec_obj.clone().unbind()),
            non_null: false,
            reject_infinity: false,
            interval_mode: IntervalHydrateMode::None,
            label: String::new(),
        }
    }

    pub(super) fn from_extended_tuple(tup: &Bound<'_, PyTuple>, offset: usize) -> PyResult<Self> {
        let enum_obj = tup.get_item(offset)?;
        let dec_obj = tup.get_item(offset + 1)?;
        let mut post = Self::from_pair(&enum_obj, &dec_obj);
        if tup.len() >= offset + 6 {
            post.non_null = tup.get_item(offset + 2)?.extract()?;
            post.reject_infinity = tup.get_item(offset + 3)?.extract()?;
            let mode_str: Option<String> = tup.get_item(offset + 4)?.extract()?;
            if let Some(m) = mode_str {
                post.interval_mode = IntervalHydrateMode::from_key(&m);
            }
            post.label = tup.get_item(offset + 5)?.extract()?;
        }
        Ok(post)
    }

    pub(super) fn from_opt_tuple(obj: &Bound<'_, PyAny>) -> PyResult<Option<Self>> {
        if obj.is_none() {
            return Ok(None);
        }
        let tup = obj.cast::<PyTuple>()?;
        let post = Self::from_extended_tuple(tup, 0)?;
        Ok(post.is_active().then_some(post))
    }

    #[inline]
    pub(super) const fn is_active(&self) -> bool {
        self.enum_cls.is_some()
            || self.type_decorator.is_some()
            || self.non_null
            || self.reject_infinity
            || !matches!(self.interval_mode, IntervalHydrateMode::None)
    }

    #[inline]
    pub(super) const fn has_type_decorator(&self) -> bool {
        self.type_decorator.is_some()
    }

    #[inline]
    pub(super) const fn is_non_null(&self) -> bool {
        self.non_null
    }

    pub(super) fn non_null_err(&self) -> PyErr {
        PyValueError::new_err(format!(
            "{}: received SQL NULL for non-nullable column/field",
            self.err_prefix()
        ))
    }

    fn err_prefix(&self) -> &str {
        if self.label.is_empty() {
            "column"
        } else {
            &self.label
        }
    }

    #[inline]
    pub(super) fn apply(&self, py: Python<'_>, mut py_val: Py<PyAny>) -> PyResult<Py<PyAny>> {
        if py_val.is_none(py) {
            if self.non_null {
                return Err(PyValueError::new_err(format!(
                    "{}: received SQL NULL for non-nullable column/field",
                    self.err_prefix()
                )));
            }
            return Ok(py_val);
        }
        if self.reject_infinity {
            let cache = py_types(py)?;
            if cache.match_pg_infinity(py, py_val.bind(py))?.is_some() {
                return Err(PyValueError::new_err(format!(
                    "{}: received PostgreSQL 'infinity' for column not typed with pg.PgInfinity; \
                     annotate the field as `... | pg.PgInfinity`",
                    self.err_prefix()
                )));
            }
        }
        match self.interval_mode {
            IntervalHydrateMode::None => {}
            IntervalHydrateMode::TimedeltaOnly => {
                if py_val.bind(py).hasattr("months")? {
                    return Err(PyValueError::new_err(format!(
                        "{}: received month-bearing PostgreSQL interval for `timedelta` column; \
                         annotate the field as `pg.Interval`",
                        self.err_prefix()
                    )));
                }
            }
            IntervalHydrateMode::PgInterval => {
                let bound = py_val.bind(py);
                let cache = py_types(py)?;
                if !bound.hasattr("months")? && cache.match_pg_infinity(py, bound)?.is_none() {
                    let days: i32 = bound.getattr("days")?.extract()?;
                    let secs: i64 = bound.getattr("seconds")?.extract()?;
                    let micros: i64 = bound.getattr("microseconds")?.extract()?;
                    py_val = cache.make_pg_interval(py, 0, days, secs * 1_000_000 + micros)?;
                }
            }
        }
        if let Some(dec) = &self.type_decorator {
            py_val = dec
                .bind(py)
                .call_method1("process_result_value", (py_val,))?
                .unbind();
            if py_val.is_none(py) {
                if self.non_null {
                    return Err(PyValueError::new_err(format!(
                        "{}: TypeDecorator returned None for non-nullable column/field",
                        self.err_prefix()
                    )));
                }
                return Ok(py_val);
            }
        }
        if let Some(et) = &self.enum_cls {
            py_val = et.bind(py).call1((py_val,))?.unbind();
        }
        Ok(py_val)
    }
}
