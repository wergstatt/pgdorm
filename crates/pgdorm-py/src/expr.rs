//! PyO3 expression AST handle (`RustExpr`).

use pgdorm_compiler::{
    validate_func_name, BinOp, Expr, FrameBound, FrameUnits, OrderBy, SelectStmt, WindowFrame,
    WindowSpec,
};
use pgdorm_ir::{PgType, Value};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::convert::{extract_pg_type, py_to_value};
use crate::query::PyCompiledQuery;

type PyOrderSpec = (Option<String>, String, bool, bool);
type PyFrameBound = (String, Option<u64>);
type PyFrameSpec = (String, PyFrameBound, Option<PyFrameBound>);

fn extract_opt<T>(d: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<T>>
where
    for<'a, 'py> T: FromPyObject<'a, 'py>,
    for<'a, 'py> PyErr: From<<T as FromPyObject<'a, 'py>>::Error>,
{
    match d.get_item(key)? {
        Some(v) if !v.is_none() => Ok(Some(v.extract()?)),
        _ => Ok(None),
    }
}

fn extract_list_values(
    values: &Bound<'_, PyList>,
    elem_type: &Bound<'_, PyAny>,
) -> PyResult<(PgType, Vec<Value>)> {
    let ty = extract_pg_type(elem_type)?;
    let mut vals = Vec::with_capacity(values.len());
    for item in values.iter() {
        vals.push(py_to_value(&item, &ty)?);
    }
    Ok((ty, vals))
}

fn require_select_subquery(subquery: &PyCompiledQuery, msg: &str) -> PyResult<Box<SelectStmt>> {
    match &subquery.ast {
        Some(pgdorm_compiler::QueryAst::Select(sel)) => Ok(sel.clone()),
        _ => Err(PyValueError::new_err(msg.to_string())),
    }
}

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

fn parse_window_frame((units_s, start_raw, end_raw): PyFrameSpec) -> PyResult<WindowFrame> {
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

#[pyclass(name = "RustExpr", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyExpr {
    pub inner: Expr,
}

impl PyExpr {
    fn wrap(inner: Expr) -> Self {
        Self { inner }
    }
}

#[pymethods]
impl PyExpr {
    #[staticmethod]
    #[pyo3(signature = (name, table=None))]
    fn column(name: String, table: Option<String>) -> Self {
        Self::wrap(Expr::Column { table, name })
    }

    #[staticmethod]
    fn excluded(name: String) -> Self {
        Self::wrap(Expr::Excluded(name))
    }

    #[staticmethod]
    fn param(value: &Bound<'_, PyAny>, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        let ty = extract_pg_type(pg_type)?;
        let val = py_to_value(value, &ty)?;
        Ok(Self::wrap(Expr::Param {
            value: val,
            pg_type: ty,
        }))
    }

    #[staticmethod]
    fn param_slot(name: String, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self::wrap(Expr::ParamSlot {
            name,
            pg_type: extract_pg_type(pg_type)?,
        }))
    }

    #[staticmethod]
    fn eq_any_slot(expr: &PyExpr, name: String, elem_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self::wrap(Expr::EqAnySlot {
            expr: Box::new(expr.inner.clone()),
            name,
            elem_type: extract_pg_type(elem_type)?,
        }))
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
            "||" => BinOp::Concat,
            "->" => BinOp::JsonGet,
            "->>" => BinOp::JsonText,
            "#>" => BinOp::JsonPath,
            "?" => BinOp::JsonHasKey,
            "@?" => BinOp::JsonPathExists,
            "+" => BinOp::Add,
            "-" => BinOp::Sub,
            "*" => BinOp::Mul,
            "/" => BinOp::Div,
            "%" => BinOp::Mod,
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
        let (elem_type, values) = extract_list_values(values, elem_type)?;
        Ok(Self {
            inner: Expr::EqAny {
                expr: Box::new(expr.inner.clone()),
                elem_type,
                values,
            },
        })
    }

    #[staticmethod]
    fn ne_all(
        expr: &PyExpr,
        values: &Bound<'_, PyList>,
        elem_type: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let (elem_type, values) = extract_list_values(values, elem_type)?;
        Ok(Self {
            inner: Expr::NeAll {
                expr: Box::new(expr.inner.clone()),
                elem_type,
                values,
            },
        })
    }

    #[staticmethod]
    #[pyo3(signature = (expr, low, high, negated=false))]
    fn between(expr: &PyExpr, low: &PyExpr, high: &PyExpr, negated: bool) -> Self {
        Self::wrap(Expr::Between {
            expr: Box::new(expr.inner.clone()),
            low: Box::new(low.inner.clone()),
            high: Box::new(high.inner.clone()),
            negated,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (expr, expected, negated=false))]
    fn is_bool(expr: &PyExpr, expected: bool, negated: bool) -> Self {
        Self::wrap(Expr::IsBool {
            expr: Box::new(expr.inner.clone()),
            expected,
            negated,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (whens, else_expr=None))]
    fn case(whens: Vec<(PyExpr, PyExpr)>, else_expr: Option<PyExpr>) -> PyResult<Self> {
        if whens.is_empty() {
            return Err(PyValueError::new_err(
                "CASE requires at least one WHEN branch",
            ));
        }
        Ok(Self::wrap(Expr::Case {
            whens: whens.into_iter().map(|(c, r)| (c.inner, r.inner)).collect(),
            else_expr: else_expr.map(|e| Box::new(e.inner)),
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (subquery, negated=false))]
    fn exists(subquery: &PyCompiledQuery, negated: bool) -> PyResult<Self> {
        Ok(Self::wrap(Expr::Exists {
            subquery: require_select_subquery(subquery, "EXISTS requires a SELECT subquery")?,
            negated,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (expr, subquery, negated=false))]
    fn in_subquery(expr: &PyExpr, subquery: &PyCompiledQuery, negated: bool) -> PyResult<Self> {
        Ok(Self::wrap(Expr::InSubquery {
            expr: Box::new(expr.inner.clone()),
            subquery: require_select_subquery(subquery, "IN subquery requires a SELECT")?,
            negated,
        }))
    }

    #[staticmethod]
    fn scalar_subquery(subquery: &PyCompiledQuery) -> PyResult<Self> {
        Ok(Self::wrap(Expr::ScalarSubquery(require_select_subquery(
            subquery,
            "Scalar subquery requires a SELECT",
        )?)))
    }

    #[staticmethod]
    fn collate(expr: &PyExpr, collation: String) -> PyResult<Self> {
        if collation.is_empty() || collation.contains('\0') {
            return Err(PyValueError::new_err("Invalid collation name"));
        }
        Ok(Self::wrap(Expr::Collate {
            expr: Box::new(expr.inner.clone()),
            collation,
        }))
    }

    #[staticmethod]
    fn at_time_zone(expr: &PyExpr, tz: &PyExpr) -> Self {
        Self::wrap(Expr::AtTimeZone {
            expr: Box::new(expr.inner.clone()),
            tz: Box::new(tz.inner.clone()),
        })
    }

    #[staticmethod]
    fn is_null(inner: &PyExpr) -> Self {
        Self::wrap(Expr::IsNull(Box::new(inner.inner.clone())))
    }

    #[staticmethod]
    fn is_not_null(inner: &PyExpr) -> Self {
        Self::wrap(Expr::IsNotNull(Box::new(inner.inner.clone())))
    }

    #[staticmethod]
    fn not_(inner: &PyExpr) -> Self {
        Self::wrap(Expr::Not(Box::new(inner.inner.clone())))
    }

    #[staticmethod]
    fn star() -> Self {
        Self::wrap(Expr::Star)
    }

    #[staticmethod]
    fn tuple_(items: Vec<PyExpr>) -> Self {
        Self::wrap(Expr::Tuple(items.into_iter().map(|e| e.inner).collect()))
    }

    #[staticmethod]
    fn cast(inner: &PyExpr, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self::wrap(Expr::Cast {
            expr: Box::new(inner.inner.clone()),
            pg_type: extract_pg_type(pg_type)?,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (name, args, distinct=false, filter=None, **window))]
    fn func(
        name: String,
        args: Vec<PyExpr>,
        distinct: bool,
        filter: Option<PyExpr>,
        window: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        validate_func_name(&name).map_err(PyValueError::new_err)?;
        let (partition_by, order_by, frame) = match window {
            Some(d) => (
                extract_opt::<Vec<PyExpr>>(d, "partition_by")?,
                extract_opt::<Vec<PyOrderSpec>>(d, "order_by")?,
                extract_opt::<PyFrameSpec>(d, "frame")?,
            ),
            None => (None, None, None),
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
                over,
            },
        })
    }
}
