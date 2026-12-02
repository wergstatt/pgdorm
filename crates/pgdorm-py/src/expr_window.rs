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

pub(crate) type PyFrameBound = (String, Option<u64>);
pub(crate) type PyFrameSpec = (String, PyFrameBound, Option<PyFrameBound>);

pub(crate) fn parse_frame_bound((kind, offset): PyFrameBound) -> PyResult<FrameBound> {
    match (kind.as_str(), offset) {
        ("unbounded_preceding", None) => Ok(FrameBound::UnboundedPreceding),
        ("preceding", Some(n)) => Ok(FrameBound::Preceding(n)),
        ("current_row", None) => Ok(FrameBound::CurrentRow),
        ("following", Some(n)) => Ok(FrameBound::Following(n)),
        ("unbounded_following", None) => Ok(FrameBound::UnboundedFollowing),
        _ => Err(PyValueError::new_err(format!(
            "invalid window frame bound: ({kind:?}, {offset:?})"
        ))),
    }
}

pub(crate) fn parse_window_frame(
    (units_s, start_raw, end_raw): PyFrameSpec,
) -> PyResult<WindowFrame> {
    let units = match units_s.as_str() {
        "rows" => FrameUnits::Rows,
        "range" => FrameUnits::Range,
        "groups" => FrameUnits::Groups,
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown window frame units {other:?}: expected 'rows', 'range', or 'groups'"
            )))
        }
    };
    let start = parse_frame_bound(start_raw)?;
    let end = end_raw.map(parse_frame_bound).transpose()?;
    Ok(WindowFrame { units, start, end })
}

pub(crate) fn validate_extract_field(field: &str) -> PyResult<String> {
    let up = field.trim().to_ascii_uppercase();
    if !matches!(
        up.as_str(),
        "CENTURY"
            | "DAY"
            | "DECADE"
            | "DOW"
            | "DOY"
            | "EPOCH"
            | "HOUR"
            | "ISODOW"
            | "ISOYEAR"
            | "JULIAN"
            | "MICROSECONDS"
            | "MILLENNIUM"
            | "MILLISECONDS"
            | "MINUTE"
            | "MONTH"
            | "QUARTER"
            | "SECOND"
            | "TIMEZONE"
            | "TIMEZONE_HOUR"
            | "TIMEZONE_MINUTE"
            | "WEEK"
            | "YEAR"
    ) {
        return Err(PyValueError::new_err(format!(
            "invalid EXTRACT field: {field:?}"
        )));
    }
    Ok(up)
}
