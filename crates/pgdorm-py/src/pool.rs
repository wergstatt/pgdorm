//! PyO3 async Pool, Schema/Expr/Query bridge, and direct binary -> Python tuple hydration.

use pgdorm_compiler::{
    compile_create_table, compile_insert, compile_select, BinOp, Expr, InsertStmt, OrderBy,
    SelectStmt,
};
use pgdorm_ir::{ColumnDef, ForeignKeyDef, IndexDef, ReferentialAction, TableDef};
use pgdorm_wire::{PgConfig, PgPool, WireError};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

use crate::convert::{parse_pg_type, py_to_value, value_to_py};

pub fn wire_err_to_py(err: WireError) -> PyErr {
    PyRuntimeError::new_err(err.to_string())
}

/// Rust-owned expression handle wrapped by Python's `Expr` DSL.
#[pyclass(name = "RustExpr", frozen)]
#[derive(Clone)]
pub struct PyExpr {
    pub inner: Expr,
}

#[pymethods]
impl PyExpr {
    #[staticmethod]
    fn column(name: String) -> Self {
        Self {
            inner: Expr::Column { name },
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
            "<" => BinOp::Lt,
            "<=" => BinOp::Le,
            ">" => BinOp::Gt,
            ">=" => BinOp::Ge,
            "AND" => BinOp::And,
            "OR" => BinOp::Or,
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

/// Parse a Python table specification dict into a Rust `TableDef`.
pub fn parse_table_def(spec: &Bound<'_, PyDict>) -> PyResult<TableDef> {
    let schema: Option<String> = spec.get_item("schema")?.and_then(|v| v.extract().ok());
    let name: String = spec
        .get_item("name")?
        .ok_or_else(|| PyValueError::new_err("table spec missing 'name'"))?
        .extract()?;

    let mut columns = Vec::new();
    let py_cols = spec
        .get_item("columns")?
        .ok_or_else(|| PyValueError::new_err("table spec missing 'columns'"))?;
    for item in py_cols.downcast::<PyList>()?.iter() {
        let d = item.downcast::<PyDict>()?;
        let pg_type_str: String = d.get_item("pg_type")?.unwrap().extract()?;
        columns.push(ColumnDef {
            name: d.get_item("name")?.unwrap().extract()?,
            pg_type: parse_pg_type(&pg_type_str)?,
            nullable: d.get_item("nullable")?.unwrap().extract()?,
            primary_key: d.get_item("primary_key")?.unwrap().extract()?,
            unique: d.get_item("unique")?.unwrap().extract()?,
            identity: d.get_item("identity")?.unwrap().extract()?,
            default_sql: d.get_item("default_sql")?.and_then(|v| v.extract().ok()),
        });
    }

    let mut foreign_keys = Vec::new();
    if let Some(py_fks) = spec.get_item("foreign_keys")? {
        for item in py_fks.downcast::<PyList>()?.iter() {
            let d = item.downcast::<PyDict>()?;
            let on_delete_str: Option<String> =
                d.get_item("on_delete")?.and_then(|v| v.extract().ok());
            let on_delete = match on_delete_str.as_deref() {
                None => None,
                Some("no_action") => Some(ReferentialAction::NoAction),
                Some("restrict") => Some(ReferentialAction::Restrict),
                Some("cascade") => Some(ReferentialAction::Cascade),
                Some("set_null") => Some(ReferentialAction::SetNull),
                Some(other) => {
                    return Err(PyValueError::new_err(format!("unknown on_delete: {other}")))
                }
            };
            foreign_keys.push(ForeignKeyDef {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                columns: d.get_item("columns")?.unwrap().extract()?,
                ref_schema: d.get_item("ref_schema")?.and_then(|v| v.extract().ok()),
                ref_table: d.get_item("ref_table")?.unwrap().extract()?,
                ref_columns: d.get_item("ref_columns")?.unwrap().extract()?,
                on_delete,
                auto_index: d
                    .get_item("auto_index")?
                    .map(|v| v.extract())
                    .transpose()?
                    .unwrap_or(true),
            });
        }
    }

    let mut indexes = Vec::new();
    if let Some(py_idxs) = spec.get_item("indexes")? {
        for item in py_idxs.downcast::<PyList>()?.iter() {
            let d = item.downcast::<PyDict>()?;
            indexes.push(IndexDef {
                name: d.get_item("name")?.unwrap().extract()?,
                columns: d.get_item("columns")?.unwrap().extract()?,
                unique: d
                    .get_item("unique")?
                    .map(|v| v.extract())
                    .transpose()?
                    .unwrap_or(false),
                where_sql: d.get_item("where_sql")?.and_then(|v| v.extract().ok()),
            });
        }
    }

    Ok(TableDef {
        schema,
        name,
        columns,
        foreign_keys,
        indexes,
    })
}

#[pyclass(name = "RustPool")]
pub struct PyPool {
    inner: PgPool,
}

#[pymethods]
impl PyPool {
    #[staticmethod]
    #[pyo3(signature = (dsn, max_size=8, search_path=None))]
    fn connect<'py>(
        py: Python<'py>,
        dsn: String,
        max_size: usize,
        search_path: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let cfg = PgConfig::from_dsn(&dsn, search_path).map_err(wire_err_to_py)?;
            let pool = PgPool::connect(cfg, max_size)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyPool { inner: pool })
        })
    }

    #[getter]
    fn server_version_num(&self) -> u32 {
        self.inner.capabilities().server_version_num()
    }

    #[getter]
    fn is_pg19(&self) -> bool {
        self.inner.capabilities().is_pg19_or_newer()
    }

    #[pyo3(signature = (table_spec, schema_override=None))]
    fn create_table<'py>(
        &self,
        py: Python<'py>,
        table_spec: &Bound<'py, PyDict>,
        schema_override: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let table = parse_table_def(table_spec)?;
        let stmts = compile_create_table(&table, schema_override.as_deref());
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            for sql in &stmts {
                pool.execute_simple(sql).await.map_err(wire_err_to_py)?;
            }
            Ok(stmts)
        })
    }

    fn execute_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.execute_simple(&sql).await.map_err(wire_err_to_py)?;
            Ok(())
        })
    }

    #[pyo3(signature = (schema, table, columns, values, value_types, returning))]
    #[allow(clippy::too_many_arguments)]
    fn execute_insert<'py>(
        &self,
        py: Python<'py>,
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        values: &Bound<'py, PyList>,
        value_types: Vec<String>,
        returning: Vec<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if values.len() != value_types.len() {
            return Err(PyValueError::new_err(
                "values and value_types length mismatch",
            ));
        }
        let mut typed_vals = Vec::with_capacity(values.len());
        for (py_val, ty_str) in values.iter().zip(value_types.iter()) {
            let ty = parse_pg_type(ty_str)?;
            let v = py_to_value(&py_val, &ty)?;
            typed_vals.push((v, ty));
        }
        let compiled = compile_insert(&InsertStmt {
            schema,
            table,
            columns,
            values: typed_vals,
            returning,
        });
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool
                .query_compiled(&compiled)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_rows_to_tuples(res)
        })
    }

    #[pyo3(signature = (schema, table, columns, filter=None, order_by=None, limit=None))]
    #[allow(clippy::too_many_arguments)]
    fn execute_select<'py>(
        &self,
        py: Python<'py>,
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        filter: Option<PyExpr>,
        order_by: Option<Vec<(String, bool, bool)>>,
        limit: Option<i64>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let order_specs = order_by
            .unwrap_or_default()
            .into_iter()
            .map(|(column, descending, nulls_last)| OrderBy {
                column,
                descending,
                nulls_last,
            })
            .collect();
        let compiled = compile_select(&SelectStmt {
            schema,
            table,
            columns,
            filter: filter.map(|e| e.inner),
            order_by: order_specs,
            limit,
        });
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool
                .query_compiled(&compiled)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_rows_to_tuples(res)
        })
    }
}

fn hydrate_rows_to_tuples(res: pgdorm_wire::QueryResult) -> PyResult<PyObject> {
    Python::with_gil(|py| {
        let mut py_rows = Vec::with_capacity(res.rows.len());
        let ncols = res.columns.len();
        for row in &res.rows {
            let mut cols = Vec::with_capacity(ncols);
            for i in 0..ncols {
                let val = row.decode_col(i).map_err(wire_err_to_py)?;
                cols.push(value_to_py(py, val)?);
            }
            py_rows.push(PyTuple::new(py, cols)?.into_any().unbind());
        }
        Ok(PyList::new(py, py_rows)?.into_any().unbind())
    })
}
