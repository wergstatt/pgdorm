//! PyO3 expression AST handle (`RustExpr`).

use pgdorm_compiler::{BinOp, Expr};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::{parse_pg_type, py_to_value};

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
    fn param(value: &Bound<'_, PyAny>, pg_type: &str) -> PyResult<Self> {
        let ty = parse_pg_type(pg_type)?;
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
    fn eq_any(expr: &PyExpr, values: &Bound<'_, PyList>, elem_type: &str) -> PyResult<Self> {
        let ty = parse_pg_type(elem_type)?;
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
}
