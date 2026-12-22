//! PyO3 helpers for `INSERT ... SELECT`, server-side JSON wrapping, and temp table DDL.

use pgdorm_compiler::{compile_insert_many, InsertManyStmt, InsertValue, QueryAst};
use pgdorm_ir::{PgType, Value};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::{extract_pg_type, py_to_value_ctx};
use crate::query::compose::{parse_on_conflict, parse_returning_items};
use crate::query::specs::{PyInsertManySpec, PyInsertValueSpec};
use crate::query::PyCompiledQuery;

pub(crate) fn parse_typed_column_arrays<'py>(
    table: &str,
    columns: &[String],
    column_types: impl ExactSizeIterator<Item = Bound<'py, PyAny>>,
    column_arrays: impl ExactSizeIterator<Item = Bound<'py, PyAny>>,
) -> PyResult<(Vec<PgType>, Vec<Vec<Value>>)> {
    if columns.len() != column_types.len() || columns.len() != column_arrays.len() {
        return Err(PyValueError::new_err(
            "columns, column_types, and column_arrays length mismatch",
        ));
    }
    let mut parsed_types = Vec::with_capacity(columns.len());
    let mut parsed_arrays = Vec::with_capacity(columns.len());
    for (col_name, (ty_obj, py_col)) in columns.iter().zip(column_types.zip(column_arrays)) {
        let ty = extract_pg_type(&ty_obj)?;
        let py_list = py_col.cast::<PyList>()?;
        let mut vals = Vec::with_capacity(py_list.len());
        for (row_idx, item) in py_list.iter().enumerate() {
            vals.push(py_to_value_ctx(&item, &ty, table, col_name, Some(row_idx))?);
        }
        parsed_types.push(ty);
        parsed_arrays.push(vals);
    }
    Ok((parsed_types, parsed_arrays))
}

pub(super) fn parse_insert_values(
    table: &str,
    columns: &[String],
    values: Vec<PyInsertValueSpec<'_>>,
) -> PyResult<Vec<InsertValue>> {
    if values.len() != columns.len() {
        return Err(PyValueError::new_err("values and columns length mismatch"));
    }
    let mut typed_vals = Vec::with_capacity(values.len());
    for (idx, item) in values.into_iter().enumerate() {
        match item.kind.as_str() {
            "currval" => {
                let ref_table = item
                    .currval_table
                    .ok_or_else(|| PyValueError::new_err("currval value missing currval_table"))?;
                let ref_col = item
                    .currval_column
                    .ok_or_else(|| PyValueError::new_err("currval value missing currval_column"))?;
                typed_vals.push(InsertValue::Currval {
                    schema: item.currval_schema,
                    table: ref_table,
                    column: ref_col,
                });
            }
            "param_slot" => {
                let name = item
                    .slot_name
                    .ok_or_else(|| PyValueError::new_err("param_slot value missing slot_name"))?;
                let ty_obj = item
                    .pg_type
                    .as_ref()
                    .ok_or_else(|| PyValueError::new_err("param_slot value missing pg_type"))?;
                let ty = extract_pg_type(ty_obj)?;
                typed_vals.push(InsertValue::ParamSlot(name, ty));
            }
            "param" => {
                let ty_obj = item
                    .pg_type
                    .as_ref()
                    .ok_or_else(|| PyValueError::new_err("param value missing pg_type"))?;
                let ty = extract_pg_type(ty_obj)?;
                let col = columns.get(idx).map(String::as_str).unwrap_or("?");
                let v = py_to_value_ctx(&item.value, &ty, table, col, None)?;
                typed_vals.push(InsertValue::Param(v, ty));
            }
            "expr" => {
                let expr = item
                    .expr
                    .ok_or_else(|| PyValueError::new_err("expr value missing expr"))?;
                typed_vals.push(InsertValue::Expr(expr.inner));
            }
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown insert value kind: {other}"
                )))
            }
        }
    }
    Ok(typed_vals)
}

pub(super) fn build_insert_many(spec: PyInsertManySpec<'_>) -> PyResult<PyCompiledQuery> {
    let (column_types, column_arrays) = parse_typed_column_arrays(
        &spec.table,
        &spec.columns,
        spec.column_types.iter(),
        spec.column_arrays.iter(),
    )?;
    let returning = parse_returning_items(spec.returning)?;
    let on_conflict = parse_on_conflict(&spec.table, spec.on_conflict, !returning.is_empty())?;
    let stmt = InsertManyStmt {
        schema: spec.schema,
        table: spec.table,
        columns: spec.columns,
        column_types,
        column_arrays,
        column_defaults: spec.column_defaults.unwrap_or_default(),
        on_conflict,
        returning,
        tag: spec.tag,
    };
    let inner = compile_insert_many(&stmt);
    Ok(PyCompiledQuery::from_ast(
        inner,
        QueryAst::InsertMany(Box::new(stmt)),
    ))
}
