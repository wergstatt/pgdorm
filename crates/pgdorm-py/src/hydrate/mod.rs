//! PyO3 Rust hydration entrypoints (`QueryResult` -> `pg.Table`, flat/nested `.into()`, or tuples).

mod nested;
mod slots;
mod table;

use pgdorm_wire::QueryResult;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

use crate::convert::py_types;
use crate::decode_py::decode_row_col_to_py;

pub fn hydrate_query_result_with_py(
    py: Python<'_>,
    res: QueryResult,
    hydrate_cls: Option<&Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    let py_rows = if let Some(cls_obj) = hydrate_cls {
        let bound = cls_obj.bind(py);
        if bound.hasattr("__pg_nested_plan__")? {
            nested::hydrate_nested_model(py, bound, &res)?
        } else if bound.hasattr("__pg_is_type_table__")?
            && bound.getattr("__pg_is_type_table__")?.is_truthy()?
        {
            let cache = py_types(py)?;
            let mut rows = Vec::with_capacity(res.rows.len());
            for row in &res.rows {
                let pk_val = decode_row_col_to_py(py, row, 0, cache)?;
                rows.push(bound.call1((pk_val,))?.unbind());
            }
            rows
        } else if bound.hasattr("__pg_column_order__")? {
            table::get_or_build_plan(py, bound)?
                .borrow()
                .hydrate_rows(py, &res)?
        } else {
            nested::hydrate_into_model(py, bound, &res)?
        }
    } else {
        let cache = py_types(py)?;
        let mut rows = Vec::with_capacity(res.rows.len());
        let ncols = res.columns.len();
        for row in &res.rows {
            let mut cols = Vec::with_capacity(ncols);
            for i in 0..ncols {
                cols.push(decode_row_col_to_py(py, row, i, cache)?);
            }
            rows.push(PyTuple::new(py, cols)?.into_any().unbind());
        }
        rows
    };
    let rows_list = PyList::new(py, py_rows)?;
    Ok(PyTuple::new(
        py,
        [
            rows_list.into_any().unbind(),
            res.rows_affected.into_pyobject(py)?.into_any().unbind(),
        ],
    )?
    .into_any()
    .unbind())
}

pub fn hydrate_query_result(
    res: QueryResult,
    hydrate_cls: Option<Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    Python::attach(|py| hydrate_query_result_with_py(py, res, hydrate_cls.as_ref()))
}

pub fn hydrate_pipeline_results(
    results: Vec<QueryResult>,
    hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
) -> PyResult<Py<PyAny>> {
    Python::attach(|py| {
        let out = PyList::empty(py);
        match hydrate_classes {
            Some(classes) => {
                for (res, cls_opt) in results.into_iter().zip(classes) {
                    out.append(hydrate_query_result_with_py(py, res, cls_opt.as_ref())?)?;
                }
            }
            None => {
                for res in results {
                    out.append(hydrate_query_result_with_py(py, res, None)?)?;
                }
            }
        }
        Ok(out.into_any().unbind())
    })
}
