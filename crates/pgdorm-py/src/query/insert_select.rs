//! PyO3 helpers for `INSERT ... SELECT`, server-side JSON wrapping, and temp table DDL.

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_insert_from_select, compile_insert_many,
    compile_type_table_prune, compile_type_table_seed, wrap_server_json, CompiledQuery, DdlStmt,
    InsertFromSelectStmt, InsertManyStmt, InsertValue, QueryAst,
};
use pgdorm_ir::Value;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::py_to_value_ctx;
use crate::convert::{extract_pg_type, py_to_value};

use crate::query::compose::{parse_on_conflict, parse_returning_items};
use crate::query::specs::{PyInsertManySpec, PyReturningSpec};
use crate::query::specs::{PyInsertValueSpec, PyOnConflictSpec};
use crate::query::PyCompiledQuery;
use crate::schema::{parse_table_def, PyTableIrSpec};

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
    if spec.columns.len() != spec.column_types.len()
        || spec.columns.len() != spec.column_arrays.len()
    {
        return Err(PyValueError::new_err(
            "columns, column_types, and column_arrays length mismatch",
        ));
    }
    let mut parsed_types = Vec::with_capacity(spec.column_types.len());
    let mut parsed_arrays: Vec<Vec<Value>> = Vec::with_capacity(spec.column_arrays.len());
    for (col_name, (ty_obj, py_col)) in spec
        .columns
        .iter()
        .zip(spec.column_types.iter().zip(spec.column_arrays.iter()))
    {
        let ty = extract_pg_type(&ty_obj)?;
        let py_list = py_col.cast::<PyList>()?;
        let mut vals = Vec::with_capacity(py_list.len());
        for (row_idx, item) in py_list.iter().enumerate() {
            vals.push(py_to_value_ctx(
                &item,
                &ty,
                &spec.table,
                col_name,
                Some(row_idx),
            )?);
        }
        parsed_types.push(ty);
        parsed_arrays.push(vals);
    }
    let on_conflict = parse_on_conflict(&spec.table, spec.on_conflict)?;
    Ok(PyCompiledQuery::from_compiled(compile_insert_many(
        &InsertManyStmt {
            schema: spec.schema,
            table: spec.table,
            columns: spec.columns,
            column_types: parsed_types,
            column_arrays: parsed_arrays,
            column_defaults: spec.column_defaults.unwrap_or_default(),
            on_conflict,
            returning: parse_returning_items(spec.returning)?,
            tag: spec.tag,
        },
    )))
}

#[derive(FromPyObject)]
pub(super) struct PyInsertFromSelectSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) source: PyCompiledQuery,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) on_conflict: Option<PyOnConflictSpec<'py>>,
    pub(super) tag: Option<String>,
}

pub(super) fn build_insert_from_select(
    spec: PyInsertFromSelectSpec<'_>,
) -> PyResult<PyCompiledQuery> {
    let source = spec.source.ast.ok_or_else(|| {
        PyValueError::new_err("INSERT ... SELECT source must be a Select, SetOp, or WithQuery")
    })?;
    let on_conflict = parse_on_conflict(&spec.table, spec.on_conflict)?;
    let stmt = InsertFromSelectStmt {
        schema: spec.schema,
        table: spec.table,
        columns: spec.columns,
        source,
        on_conflict,
        returning: parse_returning_items(spec.returning)?,
        tag: spec.tag,
    };
    let inner = compile_insert_from_select(&stmt);
    Ok(PyCompiledQuery {
        inner,
        ast: Some(QueryAst::InsertFromSelect(Box::new(stmt))),
    })
}

pub(super) fn wrap_query_server_json(
    query: &PyCompiledQuery,
    single_object: bool,
) -> PyResult<PyCompiledQuery> {
    let inner = wrap_server_json(&query.inner, single_object)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyCompiledQuery { inner, ast: None })
}

pub(super) fn build_temp_index(
    table: String,
    name: String,
    columns: Vec<String>,
    temp_init_key: Option<String>,
) -> PyCompiledQuery {
    let sql = compile_ddl(&DdlStmt::CreateIndex {
        schema: "pg_temp".to_string(),
        table,
        name,
        columns,
        unique: false,
        nulls_not_distinct: false,
        concurrently: false,
        where_sql: None,
    });
    PyCompiledQuery::from_compiled(CompiledQuery::from_ddl_sql(sql, temp_init_key))
}

pub(super) fn build_temp_analyze(table: String) -> PyCompiledQuery {
    let sql = compile_ddl(&DdlStmt::AnalyzeTable {
        schema: "pg_temp".to_string(),
        table,
    });
    PyCompiledQuery::from_compiled(CompiledQuery::from_ddl_sql(sql, None))
}

pub(super) fn build_temp_ddl(
    table_spec: PyTableIrSpec,
    temp_init_key: Option<String>,
) -> PyResult<Vec<PyCompiledQuery>> {
    let table = parse_table_def(table_spec)?;
    let stmts = compile_create_table(&table, None);
    Ok(stmts
        .into_iter()
        .map(|sql| {
            PyCompiledQuery::from_compiled(CompiledQuery::from_ddl_sql(sql, temp_init_key.clone()))
        })
        .collect())
}

pub(super) fn build_type_table_seed(
    schema: Option<String>,
    table: String,
    pk_column: String,
    pk_pg_type: &Bound<'_, PyAny>,
    seeds: &Bound<'_, PyList>,
) -> PyResult<PyCompiledQuery> {
    let pk_ty = extract_pg_type(pk_pg_type)?;
    let mut parsed_seeds = Vec::with_capacity(seeds.len());
    for item in seeds.iter() {
        let (pk_any, code_str): (Bound<'_, PyAny>, String) = item.extract()?;
        parsed_seeds.push((py_to_value(&pk_any, &pk_ty)?, code_str));
    }
    Ok(PyCompiledQuery::from_compiled(compile_type_table_seed(
        schema.as_deref(),
        &table,
        &pk_column,
        &pk_ty,
        &parsed_seeds,
    )))
}

pub(super) fn build_type_table_prune(
    schema: Option<String>,
    table: String,
    pk_column: String,
    pk_pg_type: &Bound<'_, PyAny>,
    keep_pks: &Bound<'_, PyList>,
) -> PyResult<PyCompiledQuery> {
    let pk_ty = extract_pg_type(pk_pg_type)?;
    let mut parsed_pks = Vec::with_capacity(keep_pks.len());
    for item in keep_pks.iter() {
        parsed_pks.push(py_to_value(&item, &pk_ty)?);
    }
    Ok(PyCompiledQuery::from_compiled(compile_type_table_prune(
        schema.as_deref(),
        &table,
        &pk_column,
        &pk_ty,
        &parsed_pks,
    )))
}
