//! PyO3 compiled query handles (`RustCompiledQuery`) and wire trace recorder (`RustTraceRecorder`).

mod compose;
mod specs;
pub(crate) use compose::flush_event_to_py;
pub use compose::PyTraceRecorder;

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_delete, compile_insert, compile_insert_many,
    compile_select, compile_type_table_seed, compile_update, CompiledQuery, DdlStmt, DeleteStmt,
    GroupByItem, InsertManyStmt, InsertStmt, JoinClause, JoinCondition, JoinKind, LockMode,
    QueryAst, RowLock, RowLockWait, SelectColumn, SelectItem, SelectStmt, UpdateStmt,
};
use pgdorm_ir::Value;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::convert::{extract_pg_type, py_to_value};
use crate::expr::PyExpr;
use crate::schema::{parse_table_def, PyTableIrSpec};

use compose::{
    build_cti_insert, build_insert_subtype, build_lateral_jsonb, build_merge, build_set_op,
    build_with_ctes, map_order_by, parse_insert_values, parse_on_conflict, parse_returning_items,
    parse_update_sets,
};
use specs::{
    PyCteDefSpec, PyCtiInsertSpec, PyInsertManySpec, PyInsertSpec, PyInsertSubtypeSpec,
    PyLateralJsonbSpec, PyMergeSpec, PyOrderBySpec, PyReturningSpec, PySelectSpec, PyUpdateSpec,
};

#[pyclass(name = "RustCompiledQuery", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledQuery {
    pub inner: CompiledQuery,
    pub ast: Option<QueryAst>,
}

impl PyCompiledQuery {
    pub(super) fn from_compiled(inner: CompiledQuery) -> Self {
        Self { inner, ast: None }
    }
}

#[pymethods]
impl PyCompiledQuery {
    #[getter]
    fn sql(&self) -> &str {
        &self.inner.sql
    }

    #[getter]
    fn shape_hash(&self) -> u64 {
        self.inner.shape_hash
    }

    #[getter]
    fn param_types(&self) -> Vec<String> {
        self.inner
            .param_types
            .iter()
            .map(|ty| ty.sql_name().to_string())
            .collect()
    }

    #[getter]
    fn cacheable(&self) -> bool {
        self.inner.is_safe_to_cache_prepared
    }

    #[getter]
    fn requires_pg19(&self) -> bool {
        self.inner.requires_pg19
    }

    #[getter]
    fn op_tag(&self) -> Option<&str> {
        self.inner.op_tag.as_deref()
    }

    #[staticmethod]
    fn compile_select(spec: PySelectSpec) -> PyResult<Self> {
        let items: Vec<SelectItem> = if let Some(exprs) = spec.select_exprs {
            exprs
                .into_iter()
                .map(|(e, alias)| SelectItem::Expr {
                    expr: e.inner,
                    alias,
                })
                .collect()
        } else {
            spec.columns
                .into_iter()
                .map(|(t, name)| SelectItem::Column(SelectColumn { table: t, name }))
                .collect()
        };
        let mut join_clauses = Vec::new();
        for (kind_str, j_schema, j_table, j_alias, using_cols, on_pairs, extra_filter) in
            spec.joins.unwrap_or_default()
        {
            let kind = match kind_str.as_str() {
                "inner" => JoinKind::Inner,
                "left" => JoinKind::Left,
                other => return Err(PyValueError::new_err(format!("unknown join kind: {other}"))),
            };
            let condition = if let Some(u) = using_cols {
                JoinCondition::Using(u)
            } else if let Some(on) = on_pairs {
                JoinCondition::On(on)
            } else {
                return Err(PyValueError::new_err(
                    "join requires using_cols or on_pairs",
                ));
            };
            join_clauses.push(JoinClause {
                kind,
                schema: j_schema,
                table: j_table,
                alias: j_alias,
                condition,
                extra_filter: extra_filter.map(|e| e.inner),
            });
        }
        let mut group_items = Vec::new();
        for g in spec.group_by.unwrap_or_default() {
            match g.kind.as_str() {
                "expr" => {
                    for s in g.sets {
                        for e in s {
                            group_items.push(GroupByItem::Expr(e.inner));
                        }
                    }
                }
                "rollup" => {
                    let exprs = g.sets.into_iter().flatten().map(|e| e.inner).collect();
                    group_items.push(GroupByItem::Rollup(exprs));
                }
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown group_by kind: {other}"
                    )))
                }
            }
        }
        let parsed_lock = match spec.for_lock {
            None => None,
            Some(lock) => {
                let mode = match lock.mode.as_str() {
                    "update" => LockMode::ForUpdate,
                    "no_key_update" => LockMode::ForNoKeyUpdate,
                    "share" => LockMode::ForShare,
                    "key_share" => LockMode::ForKeyShare,
                    other => {
                        return Err(PyValueError::new_err(format!(
                            "unknown row lock mode: {other}"
                        )))
                    }
                };
                let wait = match lock.wait.as_str() {
                    "wait" => RowLockWait::Wait,
                    "nowait" => RowLockWait::Nowait,
                    "skip_locked" => RowLockWait::SkipLocked,
                    other => {
                        return Err(PyValueError::new_err(format!(
                            "unknown row lock wait policy: {other}"
                        )))
                    }
                };
                Some(RowLock {
                    mode,
                    of_tables: lock.of_tables,
                    wait,
                })
            }
        };
        let stmt = SelectStmt {
            schema: spec.schema,
            table: spec.table,
            table_alias: spec.table_alias,
            is_cte_ref: spec.is_cte_ref,
            items,
            joins: join_clauses,
            filter: spec.filter.map(|e| e.inner),
            group_by: group_items,
            having: spec.having.map(|e| e.inner),
            qualify: spec.qualify.map(|e| e.inner),
            order_by: map_order_by(spec.order_by),
            limit: spec.limit,
            for_lock: parsed_lock,
            tag: spec.tag,
        };
        let inner = compile_select(&stmt);
        Ok(Self {
            inner,
            ast: Some(QueryAst::Select(Box::new(stmt))),
        })
    }

    #[staticmethod]
    fn compile_insert<'py>(spec: PyInsertSpec<'py>) -> PyResult<Self> {
        let typed_vals = parse_insert_values(&spec.values, &spec.value_types)?;
        Ok(Self::from_compiled(compile_insert(&InsertStmt {
            schema: spec.schema,
            table: spec.table,
            columns: spec.columns,
            values: typed_vals,
            on_conflict: parse_on_conflict(spec.on_conflict.as_ref())?,
            returning: parse_returning_items(spec.returning)?,
            tag: spec.tag,
        })))
    }

    #[staticmethod]
    fn compile_insert_many<'py>(spec: PyInsertManySpec<'py>) -> PyResult<Self> {
        if spec.columns.len() != spec.column_types.len()
            || spec.columns.len() != spec.column_arrays.len()
        {
            return Err(PyValueError::new_err(
                "columns, column_types, and column_arrays length mismatch",
            ));
        }
        let mut parsed_types = Vec::with_capacity(spec.column_types.len());
        let mut parsed_arrays: Vec<Vec<Value>> = Vec::with_capacity(spec.column_arrays.len());
        for (ty_obj, py_col) in spec.column_types.iter().zip(spec.column_arrays.iter()) {
            let ty = extract_pg_type(&ty_obj)?;
            let py_list = py_col.cast::<PyList>()?;
            let mut vals = Vec::with_capacity(py_list.len());
            for item in py_list.iter() {
                vals.push(py_to_value(&item, &ty)?);
            }
            parsed_types.push(ty);
            parsed_arrays.push(vals);
        }
        Ok(Self::from_compiled(compile_insert_many(&InsertManyStmt {
            schema: spec.schema,
            table: spec.table,
            columns: spec.columns,
            column_types: parsed_types,
            column_arrays: parsed_arrays,
            column_defaults: spec.column_defaults.unwrap_or_default(),
            on_conflict: parse_on_conflict(spec.on_conflict.as_ref())?,
            returning: parse_returning_items(spec.returning)?,
            tag: spec.tag,
        })))
    }

    #[staticmethod]
    fn compile_update<'py>(spec: PyUpdateSpec<'py>) -> PyResult<Self> {
        let sets = parse_update_sets(spec.set_columns, &spec.set_values, &spec.set_types)?;
        Ok(Self::from_compiled(compile_update(&UpdateStmt {
            schema: spec.schema,
            table: spec.table,
            sets,
            filter: spec.filter.map(|e| e.inner),
            returning: parse_returning_items(spec.returning.unwrap_or_default())?,
            tag: spec.tag,
        })))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, filter=None, returning=None, tag=None))]
    fn compile_delete(
        schema: Option<String>,
        table: String,
        filter: Option<PyExpr>,
        returning: Option<Vec<PyReturningSpec>>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        Ok(Self::from_compiled(compile_delete(&DeleteStmt {
            schema,
            table,
            filter: filter.map(|e| e.inner),
            returning: parse_returning_items(returning.unwrap_or_default())?,
            tag,
        })))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, pk_column, pk_pg_type, seeds))]
    fn compile_type_table_seed(
        schema: Option<String>,
        table: String,
        pk_column: String,
        pk_pg_type: &Bound<'_, PyAny>,
        seeds: &Bound<'_, PyList>,
    ) -> PyResult<Self> {
        let pk_ty = extract_pg_type(pk_pg_type)?;
        let mut parsed_seeds = Vec::with_capacity(seeds.len());
        for item in seeds.iter() {
            let (pk_any, code_str): (Bound<'_, PyAny>, String) = item.extract()?;
            parsed_seeds.push((py_to_value(&pk_any, &pk_ty)?, code_str));
        }
        Ok(Self::from_compiled(compile_type_table_seed(
            schema.as_deref(),
            &table,
            &pk_column,
            &pk_ty,
            &parsed_seeds,
        )))
    }

    #[staticmethod]
    #[pyo3(signature = (table, name, columns, temp_init_key=None))]
    fn compile_temp_index(
        table: String,
        name: String,
        columns: Vec<String>,
        temp_init_key: Option<String>,
    ) -> Self {
        let sql = compile_ddl(&DdlStmt::CreateIndex {
            schema: "pg_temp".to_string(),
            table,
            name,
            columns,
            unique: false,
            concurrently: false,
            where_sql: None,
        });
        Self::from_compiled(CompiledQuery::from_ddl_sql(sql, temp_init_key))
    }

    #[staticmethod]
    fn compile_temp_analyze(table: String) -> Self {
        let sql = compile_ddl(&DdlStmt::AnalyzeTable {
            schema: "pg_temp".to_string(),
            table,
        });
        Self::from_compiled(CompiledQuery::from_ddl_sql(sql, None))
    }

    #[staticmethod]
    #[pyo3(signature = (table_spec, temp_init_key=None))]
    fn compile_temp_ddl(
        table_spec: PyTableIrSpec,
        temp_init_key: Option<String>,
    ) -> PyResult<Vec<Self>> {
        let table = parse_table_def(table_spec)?;
        let stmts = compile_create_table(&table, None);
        Ok(stmts
            .into_iter()
            .map(|sql| Self::from_compiled(CompiledQuery::from_ddl_sql(sql, temp_init_key.clone())))
            .collect())
    }

    #[staticmethod]
    fn compile_merge<'py>(spec: PyMergeSpec<'py>) -> PyResult<Self> {
        build_merge(spec)
    }

    #[staticmethod]
    #[pyo3(signature = (op, left, right, order_by=None, limit=None, tag=None))]
    fn compile_set_op(
        op: &str,
        left: &PyCompiledQuery,
        right: &PyCompiledQuery,
        order_by: Option<Vec<PyOrderBySpec>>,
        limit: Option<i64>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        build_set_op(op, left, right, order_by, limit, tag)
    }

    #[staticmethod]
    #[pyo3(signature = (ctes, main, tag=None))]
    fn compile_with_ctes(
        ctes: Vec<PyCteDefSpec>,
        main: &PyCompiledQuery,
        tag: Option<String>,
    ) -> PyResult<Self> {
        build_with_ctes(ctes, main, tag)
    }

    #[staticmethod]
    fn compile_lateral_jsonb(spec: PyLateralJsonbSpec) -> Self {
        build_lateral_jsonb(spec)
    }

    #[staticmethod]
    fn compile_cti_insert<'py>(spec: PyCtiInsertSpec<'py>) -> PyResult<Self> {
        build_cti_insert(spec)
    }

    #[staticmethod]
    fn compile_insert_subtype<'py>(spec: PyInsertSubtypeSpec<'py>) -> PyResult<Self> {
        build_insert_subtype(spec)
    }

    fn with_result_formats(&self, formats: Vec<i16>) -> Self {
        let mut inner = self.inner.clone();
        inner.result_formats = formats;
        Self {
            inner,
            ast: self.ast.clone(),
        }
    }

    fn with_statement_timeout(&self, timeout_ms: u64) -> Self {
        let mut inner = self.inner.clone();
        inner.statement_timeout_ms = Some(timeout_ms);
        Self {
            inner,
            ast: self.ast.clone(),
        }
    }

    #[getter]
    fn param_slot_names(&self) -> Vec<String> {
        let mut seen = Vec::new();
        for name in self.inner.param_slots.iter().flatten() {
            if !seen.contains(name) {
                seen.push(name.clone());
            }
        }
        seen
    }

    fn bind_slots(&self, bound: &Bound<'_, PyDict>) -> PyResult<Self> {
        let mut inner = self.inner.clone();
        let mut expected: std::collections::HashSet<&str> = std::collections::HashSet::new();
        for (idx, slot_opt) in self.inner.param_slots.iter().enumerate() {
            let Some(name) = slot_opt else {
                continue;
            };
            expected.insert(name.as_str());
            let py_val = bound.get_item(name)?.ok_or_else(|| {
                PyValueError::new_err(format!(
                    "missing bind parameter {name:?} for prepared query"
                ))
            })?;
            inner.params[idx] = py_to_value(&py_val, &inner.param_types[idx])?;
        }
        for key in bound.keys() {
            let k: String = key.extract()?;
            if !expected.contains(k.as_str()) {
                return Err(PyValueError::new_err(format!(
                    "unexpected bind parameter {k:?} for prepared query"
                )));
            }
        }
        inner.param_slots.clear();
        Ok(Self { inner, ast: None })
    }
}
