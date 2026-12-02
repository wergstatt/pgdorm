//! PyO3 helpers for `INSERT ... SELECT`, server-side JSON wrapping, and temp table DDL.

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_insert_from_select, wrap_server_json, CompiledQuery,
    DdlStmt, InsertFromSelectStmt, QueryAst,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::query::compose::{parse_on_conflict, parse_returning_items};
use crate::query::specs::PyReturningSpec;
use crate::query::PyCompiledQuery;
use crate::schema::{parse_table_def, PyTableIrSpec};

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyInsertFromSelectSpec<'py> {
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) source: PyCompiledQuery,
    #[pyo3(default)]
    pub(super) returning: Vec<PyReturningSpec>,
    #[pyo3(default)]
    pub(super) on_conflict: Option<Bound<'py, PyAny>>,
    #[pyo3(default)]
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
