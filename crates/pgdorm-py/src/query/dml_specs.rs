//! `#[derive(FromPyObject)]` FFI sub-specification structs for DML, CTE, CTI, and MERGE queries.

use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::expr::PyExpr;
use crate::query::PyCompiledQuery;

#[derive(FromPyObject)]
pub(super) struct PyInsertValueSpec<'py> {
    pub(super) kind: String,
    pub(super) value: Bound<'py, PyAny>,
    pub(super) pg_type: Option<Bound<'py, PyAny>>,
    pub(super) currval_schema: Option<String>,
    pub(super) currval_table: Option<String>,
    pub(super) currval_column: Option<String>,
    pub(super) slot_name: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyUpdateSetSpec<'py> {
    pub(super) column: String,
    pub(super) value: Bound<'py, PyAny>,
    pub(super) pg_type: Option<Bound<'py, PyAny>>,
    pub(super) expr: Option<PyExpr>,
}

#[derive(FromPyObject)]
pub(super) struct PyOnConflictSpec<'py> {
    pub(super) action: String,
    pub(super) target_columns: Vec<String>,
    pub(super) sets: Vec<PyUpdateSetSpec<'py>>,
    pub(super) where_expr: Option<PyExpr>,
    pub(super) lock: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeSourceSpec<'py> {
    pub(super) kind: String,
    pub(super) schema: Option<String>,
    pub(super) table: Option<String>,
    pub(super) is_temp: bool,
    pub(super) select_query: Option<PyCompiledQuery>,
    pub(super) columns: Vec<String>,
    pub(super) column_types: Vec<Bound<'py, PyAny>>,
    pub(super) column_arrays: Vec<Bound<'py, PyList>>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeClauseSpec {
    pub(super) matched: bool,
    pub(super) action: String,
    pub(super) pairs: Vec<(String, String)>,
    pub(super) stamp_now_columns: Vec<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyCteSearchSpec {
    pub(super) order: String,
    pub(super) by_columns: Vec<String>,
    pub(super) set_column: String,
}

#[derive(FromPyObject)]
pub(super) struct PyCteCycleSpec {
    pub(super) columns: Vec<String>,
    pub(super) set_column: String,
    pub(super) using_column: String,
}

#[derive(FromPyObject)]
pub(super) struct PyCteDefSpec {
    pub(super) name: String,
    pub(super) columns: Vec<String>,
    pub(super) recursive: bool,
    pub(super) materialized: Option<bool>,
    pub(super) base: PyCompiledQuery,
    pub(super) recursive_step: Option<(bool, PyCompiledQuery)>,
    pub(super) search: Option<PyCteSearchSpec>,
    pub(super) cycle: Option<PyCteCycleSpec>,
}

#[derive(FromPyObject)]
pub(super) struct PyCtiColBindSpec<'py> {
    pub(super) name: String,
    pub(super) value: Bound<'py, PyAny>,
    pub(super) pg_type: Bound<'py, PyAny>,
}

#[derive(FromPyObject)]
pub(super) struct PyCtiStepSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) pk_name: String,
    pub(super) disc_name: Option<String>,
    pub(super) extra_cols: Vec<PyCtiColBindSpec<'py>>,
    pub(super) returning_cols: Vec<String>,
}
