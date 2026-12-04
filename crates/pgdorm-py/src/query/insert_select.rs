//! PyO3 helpers for `INSERT ... SELECT`, server-side JSON wrapping, and temp table DDL.

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_insert_from_select, compile_type_table_prune,
    compile_type_table_seed, wrap_server_json, CompiledQuery, DdlStmt, InsertFromSelectStmt,
    QueryAst,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::{extract_pg_type, py_to_value};

use crate::query::compose::{parse_on_conflict, parse_returning_items};
use crate::query::specs::PyReturningSpec;
use crate::query::PyCompiledQuery;
use crate::schema::{parse_table_def, PyTableIrSpec};

#[derive(FromPyObject)]
pub(super) struct PyInsertFromSelectSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) source: PyCompiledQuery,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) on_conflict: Option<Bound<'py, PyAny>>,
    pub(super) tag: Option<String>,
}

pub(super) fn build_insert_from_select(
    spec: PyInsertFromSelectSpec<'_>,
) -> PyResult<PyCompiledQuery> {
    let source = spec.source.ast.ok_or_else(|| {
        PyValueError::new_err("INSERT ... SELECT source must be a Select, SetOp, or WithQuery")
    })?;
    let stmt = InsertFromSelectStmt {
        schema: spec.schema,
        table: spec.table,
        columns: spec.columns,
        source,
        on_conflict: parse_on_conflict(spec.on_conflict.as_ref())?,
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
    let inner = wrap_server_json(&query.inner, single_object).map_err(PyValueError::new_err)?;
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
