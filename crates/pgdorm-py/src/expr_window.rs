//! Window frame and EXTRACT field parsing helpers for `RustExpr`.

use pgdorm_compiler::{BinOp, FrameBound, FrameUnits, WindowFrame};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub(crate) fn parse_bin_op(op: &str) -> PyResult<BinOp> {
    match op {
        "=" => Ok(BinOp::Eq),
        "<>" => Ok(BinOp::Ne),
        "IS DISTINCT FROM" => Ok(BinOp::IsDistinctFrom),
        "IS NOT DISTINCT FROM" => Ok(BinOp::IsNotDistinctFrom),
        "<" => Ok(BinOp::Lt),
        "<=" => Ok(BinOp::Le),
        ">" => Ok(BinOp::Gt),
        ">=" => Ok(BinOp::Ge),
        "LIKE" => Ok(BinOp::Like),
        "NOT LIKE" => Ok(BinOp::NotLike),
        "ILIKE" => Ok(BinOp::ILike),
        "NOT ILIKE" => Ok(BinOp::NotILike),
        "~" => Ok(BinOp::Regex),
        "~*" => Ok(BinOp::IRegex),
        "!~" => Ok(BinOp::NotRegex),
        "!~*" => Ok(BinOp::NotIRegex),
        "AND" => Ok(BinOp::And),
        "OR" => Ok(BinOp::Or),
        "&&" => Ok(BinOp::Overlaps),
        "@>" => Ok(BinOp::Contains),
        "<@" => Ok(BinOp::ContainedBy),
        "||" => Ok(BinOp::Concat),
        "->" => Ok(BinOp::JsonGet),
        "->>" => Ok(BinOp::JsonText),
        "#>" => Ok(BinOp::JsonPath),
        "#>>" => Ok(BinOp::JsonPathText),
        "?" => Ok(BinOp::JsonHasKey),
        "?|" => Ok(BinOp::JsonHasAny),
        "?&" => Ok(BinOp::JsonHasAll),
        "json_minus" => Ok(BinOp::JsonMinus),
        "#-" => Ok(BinOp::JsonMinusPath),
        "@?" => Ok(BinOp::JsonPathExists),
        "@@" => Ok(BinOp::TsMatch),
        "+" => Ok(BinOp::Add),
        "-" => Ok(BinOp::Sub),
        "*" => Ok(BinOp::Mul),
        "/" => Ok(BinOp::Div),
        "%" => Ok(BinOp::Mod),
        other => Err(PyValueError::new_err(format!("unknown BinOp: {other}"))),
    }
}

#[derive(FromPyObject)]
pub(crate) struct PyWindowFrame<'py> {
    units: String,
    start: Bound<'py, PyAny>,
    end: Option<Bound<'py, PyAny>>,
}

pub(crate) fn parse_frame_bound(bound: &Bound<'_, PyAny>) -> PyResult<FrameBound> {
    if let Ok((offset, dir)) = bound.extract::<(u64, String)>() {
        return match dir.as_str() {
            "preceding" => Ok(FrameBound::Preceding(offset)),
            "following" => Ok(FrameBound::Following(offset)),
            other => Err(PyValueError::new_err(format!(
                "invalid window frame offset direction: {other:?}"
            ))),
        };
    }
    let kind: String = bound.extract()?;
    match kind.as_str() {
        "unbounded_preceding" => Ok(FrameBound::UnboundedPreceding),
        "current_row" => Ok(FrameBound::CurrentRow),
        "unbounded_following" => Ok(FrameBound::UnboundedFollowing),
        other => Err(PyValueError::new_err(format!(
            "invalid window frame bound: {other:?}"
        ))),
    }
}

pub(crate) fn parse_window_frame(spec: PyWindowFrame<'_>) -> PyResult<WindowFrame> {
    let units = match spec.units.as_str() {
        "rows" => FrameUnits::Rows,
        "range" => FrameUnits::Range,
        "groups" => FrameUnits::Groups,
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown window frame units {other:?}: expected 'rows', 'range', or 'groups'"
            )))
        }
    };
    let start = parse_frame_bound(&spec.start)?;
    let end = spec.end.as_ref().map(parse_frame_bound).transpose()?;
    Ok(WindowFrame { units, start, end })
}
