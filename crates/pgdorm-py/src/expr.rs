//! PyO3 expression AST handle (`RustExpr`).

use pgdorm_compiler::{
    compile_ddl_expr, compile_plpgsql_expr, BinOp, CompileError, Expr, ExtractField, FrameBound,
    FrameUnits, FuncExpr, FuncName, OrderBy, SelectStmt, WindowFrame, WindowSpec,
};
use pgdorm_ir::{PgType, Value};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::{extract_pg_type, py_to_value};
use crate::query::specs::PyOrderBySpec;
use crate::query::PyCompiledQuery;

#[derive(FromPyObject)]
struct PyWindowSpec<'py> {
    partition_by: Option<Vec<PyExpr>>,
    order_by: Option<Vec<PyOrderBySpec>>,
    frame: Option<PyWindowFrame<'py>>,
    agg_order_by: Option<Vec<PyOrderBySpec>>,
    within_group: Option<Vec<PyOrderBySpec>>,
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
    fn table_row(qualifier: String) -> Self {
        Self::wrap(Expr::TableRow(qualifier))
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
        let bin_op = parse_bin_op(op)?;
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
    fn extract(field: &str, source: &PyExpr) -> PyResult<Self> {
        let field: ExtractField = field
            .parse()
            .map_err(|e: CompileError| PyValueError::new_err(e.to_string()))?;
        Ok(Self::wrap(Expr::Extract {
            field,
            source: Box::new(source.inner.clone()),
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (name, args, distinct=false, filter=None, window=None))]
    fn func<'py>(
        name: String,
        args: Vec<PyExpr>,
        distinct: bool,
        filter: Option<PyExpr>,
        window: Option<PyWindowSpec<'py>>,
    ) -> PyResult<Self> {
        let name = FuncName::parse(name).map_err(|e| PyValueError::new_err(e.to_string()))?;
        let (partition_by, order_by, frame, agg_order_by, within_group) = match window {
            Some(w) => (
                w.partition_by,
                w.order_by,
                w.frame,
                w.agg_order_by,
                w.within_group,
            ),
            None => (None, None, None, None, None),
        };
        let parsed_frame = frame.map(parse_window_frame).transpose()?;
        let over =
            (partition_by.is_some() || order_by.is_some() || parsed_frame.is_some()).then(|| {
                WindowSpec {
                    partition_by: partition_by
                        .unwrap_or_default()
                        .into_iter()
                        .map(|e| e.inner)
                        .collect(),
                    order_by: order_by
                        .unwrap_or_default()
                        .into_iter()
                        .map(OrderBy::from)
                        .collect(),
                    frame: parsed_frame,
                }
            });
        Ok(Self::wrap(Expr::Func(Box::new(FuncExpr {
            name,
            args: args.into_iter().map(|e| e.inner).collect(),
            distinct,
            order_by: agg_order_by
                .unwrap_or_default()
                .into_iter()
                .map(OrderBy::from)
                .collect(),
            within_group: within_group
                .unwrap_or_default()
                .into_iter()
                .map(OrderBy::from)
                .collect(),
            filter: filter.map(|f| Box::new(f.inner)),
            over,
        }))))
    }

    fn to_ddl_sql(&self) -> PyResult<String> {
        compile_ddl_expr(&self.inner).map_err(|e| PyValueError::new_err(e.to_string()))
    }

    fn to_plpgsql_sql(&self) -> PyResult<String> {
        compile_plpgsql_expr(&self.inner).map_err(|e| PyValueError::new_err(e.to_string()))
    }
}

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
        "<<" => Ok(BinOp::InetContainedBy),
        "<<=" => Ok(BinOp::InetContainedByOrEq),
        ">>" => Ok(BinOp::InetContains),
        ">>=" => Ok(BinOp::InetContainsOrEq),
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
