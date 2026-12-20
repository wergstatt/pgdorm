//! Window specification and frame bound parsing for `PyExpr::func`.

use pgdorm_compiler::{FrameBound, FrameUnits, OrderBy, WindowFrame, WindowSpec};
use pgdorm_ir::{PgNumeric, PgType, Value};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyFloat, PyInt, PyTuple};

use crate::convert::{py_to_value, py_types};
use crate::expr::PyExpr;
use crate::query::specs::PyOrderBySpec;

#[derive(FromPyObject)]
pub(crate) struct PyWindowSpec<'py> {
    pub(crate) partition_by: Option<Vec<PyExpr>>,
    pub(crate) order_by: Option<Vec<PyOrderBySpec>>,
    pub(crate) frame: Option<PyWindowFrame<'py>>,
    pub(crate) agg_order_by: Option<Vec<PyOrderBySpec>>,
    pub(crate) within_group: Option<Vec<PyOrderBySpec>>,
}

#[derive(FromPyObject)]
pub(crate) struct PyWindowFrame<'py> {
    units: String,
    start: Bound<'py, PyAny>,
    end: Option<Bound<'py, PyAny>>,
}

pub(crate) fn extract_window_clauses(
    window: Option<PyWindowSpec<'_>>,
) -> PyResult<(Option<WindowSpec>, Vec<OrderBy>, Vec<OrderBy>)> {
    let map_orders = |v: Option<Vec<PyOrderBySpec>>| -> Vec<OrderBy> {
        v.unwrap_or_default()
            .into_iter()
            .map(OrderBy::from)
            .collect()
    };
    let Some(w) = window else {
        return Ok((None, Vec::new(), Vec::new()));
    };
    let frame = w.frame.map(parse_window_frame).transpose()?;
    let over =
        (w.partition_by.is_some() || w.order_by.is_some() || frame.is_some()).then(|| WindowSpec {
            partition_by: w
                .partition_by
                .unwrap_or_default()
                .into_iter()
                .map(|e| e.inner)
                .collect(),
            order_by: map_orders(w.order_by),
            frame,
        });
    Ok((over, map_orders(w.agg_order_by), map_orders(w.within_group)))
}

fn parse_frame_offset_value(offset: &Bound<'_, PyAny>) -> PyResult<Result<u64, (Value, PgType)>> {
    if offset.is_instance_of::<PyBool>() {
        return Err(PyValueError::new_err(
            "window frame offset cannot be a boolean",
        ));
    }
    if offset.is_instance_of::<PyInt>() {
        let n = offset.extract::<u64>().map_err(|_| {
            PyValueError::new_err("integer window frame offset must be non-negative")
        })?;
        return Ok(Ok(n));
    }
    if offset.is_instance_of::<PyFloat>() {
        let f = offset.extract::<f64>()?;
        if !f.is_finite() || f < 0.0 {
            return Err(PyValueError::new_err(
                "float window frame offset must be finite and non-negative",
            ));
        }
        return Ok(Err((Value::Float8(f), PgType::Float8)));
    }
    let py = offset.py();
    let cache = py_types(py)?;
    if offset.is_instance(cache.timedelta_cls.bind(py))? {
        let val = py_to_value(offset, &PgType::Interval)?;
        if matches!(
            val,
            Value::Interval {
                micros,
                days,
                months
            } if days < 0 || micros < 0 || months < 0
        ) {
            return Err(PyValueError::new_err(
                "timedelta window frame offset must be non-negative",
            ));
        }
        return Ok(Err((val, PgType::Interval)));
    }
    if offset.is_instance(cache.decimal_cls.bind(py))? {
        let ty = PgType::Numeric {
            precision: None,
            scale: None,
        };
        let val = py_to_value(offset, &ty)?;
        let is_valid = matches!(
            &val,
            Value::Numeric(PgNumeric::Finite {
                negative,
                digits,
                ..
            }) if !negative || digits.is_empty()
        );
        if !is_valid {
            return Err(PyValueError::new_err(
                "Decimal window frame offset must be finite and non-negative",
            ));
        }
        return Ok(Err((val, ty)));
    }
    Err(PyValueError::new_err(
        "window frame offset must be a non-negative int, timedelta, Decimal, or float",
    ))
}

pub(crate) fn parse_frame_bound(bound: &Bound<'_, PyAny>) -> PyResult<FrameBound> {
    if let Ok(tup) = bound.cast::<PyTuple>() {
        if tup.len() != 2 {
            return Err(PyValueError::new_err(
                "window frame offset bound must be a 2-tuple of (offset, direction)",
            ));
        }
        let offset_obj = tup.get_item(0)?;
        let dir = tup.get_item(1)?.extract::<String>()?;
        let parsed = parse_frame_offset_value(&offset_obj)?;
        return match (dir.as_str(), parsed) {
            ("preceding", Ok(n)) => Ok(FrameBound::Preceding(n)),
            ("following", Ok(n)) => Ok(FrameBound::Following(n)),
            ("preceding", Err((v, ty))) => Ok(FrameBound::PrecedingValue(v, ty)),
            ("following", Err((v, ty))) => Ok(FrameBound::FollowingValue(v, ty)),
            (other, _) => Err(PyValueError::new_err(format!(
                "invalid window frame offset direction: {other:?}"
            ))),
        };
    }
    match bound.extract::<String>()?.as_str() {
        "unbounded_preceding" => Ok(FrameBound::UnboundedPreceding),
        "current_row" => Ok(FrameBound::CurrentRow),
        "unbounded_following" => Ok(FrameBound::UnboundedFollowing),
        other => Err(PyValueError::new_err(format!(
            "invalid window frame bound: {other:?}"
        ))),
    }
}

fn ensure_frame_bound_unit(units: FrameUnits, bound: &FrameBound) -> PyResult<()> {
    if units != FrameUnits::Range
        && matches!(
            bound,
            FrameBound::PrecedingValue(..) | FrameBound::FollowingValue(..)
        )
    {
        return Err(PyValueError::new_err(
            "timedelta, Decimal, and float window frame offsets require FrameUnits.RANGE",
        ));
    }
    Ok(())
}

pub(crate) fn parse_window_frame(spec: PyWindowFrame<'_>) -> PyResult<WindowFrame> {
    let units = FrameUnits::from_key(&spec.units).ok_or_else(|| {
        PyValueError::new_err(format!(
            "unknown window frame units {:?}: expected 'rows', 'range', or 'groups'",
            spec.units
        ))
    })?;
    let start = parse_frame_bound(&spec.start)?;
    let end = spec.end.as_ref().map(parse_frame_bound).transpose()?;
    ensure_frame_bound_unit(units, &start)?;
    if let Some(ref end_bound) = end {
        ensure_frame_bound_unit(units, end_bound)?;
    }
    Ok(WindowFrame { units, start, end })
}
