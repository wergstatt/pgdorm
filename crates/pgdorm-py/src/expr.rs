//! PyO3 expression AST handle (`RustExpr`).

use pgdorm_compiler::{
    validate_func_name, BinOp, Expr, FrameBound, FrameExclude, FrameUnits, NullTreatment, OrderBy,
    WindowFrame, WindowSpec,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::{extract_pg_type, py_to_value};

type PyOrderSpec = (Option<String>, String, bool, bool);
type PyFrameBound = (String, Option<u64>);
type PyFrameSpec = (String, PyFrameBound, Option<PyFrameBound>, Option<String>);

fn parse_frame_bound((kind, offset): PyFrameBound) -> PyResult<FrameBound> {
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

fn parse_window_frame(
    (units_s, start_raw, end_raw, excl_raw): PyFrameSpec,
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
    let exclude = match excl_raw.as_deref() {
        None => None,
        Some("current_row") => Some(FrameExclude::CurrentRow),
        Some("group") => Some(FrameExclude::Group),
        Some("ties") => Some(FrameExclude::Ties),
        Some("no_others") => Some(FrameExclude::NoOthers),
        Some(other) => {
            return Err(PyValueError::new_err(format!(
                "unknown window frame exclude {other:?}"
            )))
        }
    };
    Ok(WindowFrame {
        units,
        start,
        end,
        exclude,
    })
}

#[pyclass(name = "RustExpr", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyExpr {
    pub inner: Expr,
}

#[pymethods]
impl PyExpr {
    #[staticmethod]
    #[pyo3(signature = (name, table=None))]
    fn column(name: String, table: Option<String>) -> Self {
        Self {
            inner: Expr::Column { table, name },
        }
    }

    #[staticmethod]
    fn excluded(name: String) -> Self {
        Self {
            inner: Expr::Excluded(name),
        }
    }

    #[staticmethod]
    fn param(value: &Bound<'_, PyAny>, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        let ty = extract_pg_type(pg_type)?;
        let val = py_to_value(value, &ty)?;
        Ok(Self {
            inner: Expr::Param {
                value: val,
                pg_type: ty,
            },
        })
    }

    #[staticmethod]
    fn binary(left: &PyExpr, op: &str, right: &PyExpr) -> PyResult<Self> {
        let bin_op = match op {
            "=" => BinOp::Eq,
            "<>" => BinOp::Ne,
            "IS DISTINCT FROM" => BinOp::IsDistinctFrom,
            "IS NOT DISTINCT FROM" => BinOp::IsNotDistinctFrom,
            "<" => BinOp::Lt,
            "<=" => BinOp::Le,
            ">" => BinOp::Gt,
            ">=" => BinOp::Ge,
            "LIKE" => BinOp::Like,
            "NOT LIKE" => BinOp::NotLike,
            "ILIKE" => BinOp::ILike,
            "AND" => BinOp::And,
            "OR" => BinOp::Or,
            "&&" => BinOp::Overlaps,
            "@>" => BinOp::Contains,
            other => return Err(PyValueError::new_err(format!("unknown BinOp: {other}"))),
        };
        Ok(Self {
            inner: Expr::Binary {
                left: Box::new(left.inner.clone()),
                op: bin_op,
                right: Box::new(right.inner.clone()),
            },
        })
    }

    #[staticmethod]
    fn eq_any(
        expr: &PyExpr,
        values: &Bound<'_, PyList>,
        elem_type: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let ty = extract_pg_type(elem_type)?;
        let mut vals = Vec::with_capacity(values.len());
        for item in values.iter() {
            vals.push(py_to_value(&item, &ty)?);
        }
        Ok(Self {
            inner: Expr::EqAny {
                expr: Box::new(expr.inner.clone()),
                elem_type: ty,
                values: vals,
            },
        })
    }

    #[staticmethod]
    fn is_null(inner: &PyExpr) -> Self {
        Self {
            inner: Expr::IsNull(Box::new(inner.inner.clone())),
        }
    }

    #[staticmethod]
    fn is_not_null(inner: &PyExpr) -> Self {
        Self {
            inner: Expr::IsNotNull(Box::new(inner.inner.clone())),
        }
    }

    #[staticmethod]
    fn not_(inner: &PyExpr) -> Self {
        Self {
            inner: Expr::Not(Box::new(inner.inner.clone())),
        }
    }

    #[staticmethod]
    fn star() -> Self {
        Self { inner: Expr::Star }
    }

    #[staticmethod]
    fn tuple_(items: Vec<PyExpr>) -> Self {
        Self {
            inner: Expr::Tuple(items.into_iter().map(|e| e.inner).collect()),
        }
    }

    #[staticmethod]
    fn cast(inner: &PyExpr, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        let ty = extract_pg_type(pg_type)?;
        Ok(Self {
            inner: Expr::Cast {
                expr: Box::new(inner.inner.clone()),
                pg_type: ty,
            },
        })
    }

    #[staticmethod]
    #[pyo3(signature = (name, args, distinct=false, filter=None, null_treatment=None, partition_by=None, order_by=None, frame=None))]
    #[allow(clippy::too_many_arguments)]
    fn func(
        name: String,
        args: Vec<PyExpr>,
        distinct: bool,
        filter: Option<PyExpr>,
        null_treatment: Option<String>,
        partition_by: Option<Vec<PyExpr>>,
        order_by: Option<Vec<PyOrderSpec>>,
        frame: Option<PyFrameSpec>,
    ) -> PyResult<Self> {
        validate_func_name(&name).map_err(PyValueError::new_err)?;
        let nt = match null_treatment.as_deref() {
            None => None,
            Some("ignore") => Some(NullTreatment::IgnoreNulls),
            Some("respect") => Some(NullTreatment::RespectNulls),
            Some(other) => {
                return Err(PyValueError::new_err(format!(
                    "unknown null_treatment {other:?}: expected 'ignore' or 'respect'"
                )))
            }
        };
        let parsed_frame = frame.map(parse_window_frame).transpose()?;
        let over = if partition_by.is_some() || order_by.is_some() || parsed_frame.is_some() {
            Some(WindowSpec {
                partition_by: partition_by
                    .unwrap_or_default()
                    .into_iter()
                    .map(|e| e.inner)
                    .collect(),
                order_by: order_by
                    .unwrap_or_default()
                    .into_iter()
                    .map(|(table, column, descending, nulls_last)| OrderBy {
                        table,
                        column,
                        descending,
                        nulls_last,
                    })
                    .collect(),
                frame: parsed_frame,
            })
        } else {
            None
        };
        Ok(Self {
            inner: Expr::Func {
                name,
                args: args.into_iter().map(|e| e.inner).collect(),
                distinct,
                filter: filter.map(|f| Box::new(f.inner)),
                null_treatment: nt,
                over,
            },
        })
    }
}
