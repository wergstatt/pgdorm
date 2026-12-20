//! PyO3 compiled query handles (`RustCompiledQuery`) and wire trace recorder (`RustTraceRecorder`).

mod compose;
pub(crate) mod coverage;
pub(crate) mod insert_select;
mod joins;
pub(crate) mod specs;

use std::sync::Arc;

use crate::convert::{extract_pg_type, py_to_value, value_to_py};
use crate::expr::PyExpr;
use crate::schema::{parse_table_def, PyTableIrSpec};
use compose::{
    build_merge, build_set_op, build_with_ctes, map_order_by, parse_on_conflict,
    parse_returning_items, parse_update_sets,
};
pub use coverage::{AttachedProbe, PyBranchSpec, PyCoverageProbe, PyCoverageSchemaSpec};
use insert_select::{build_insert_many, parse_insert_values};
use joins::{
    parse_from_tables, parse_group_by, parse_join_clauses, parse_unnest_table, PyFromTableSpec,
};
use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_delete, compile_insert, compile_insert_from_select,
    compile_select, compile_truncate, compile_type_table_prune, compile_type_table_seed,
    compile_update, query_referenced_functions, query_unknown_func_names, wrap_server_json,
    CompiledQuery, DdlStmt, DeleteStmt, DmlOrigin, InsertFromSelectStmt, InsertStmt, QueryAst,
    SelectColumn, SelectItem, SelectStmt, TruncateStmt, UpdateStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use specs::{
    parse_from_func, parse_row_lock, PyCteDefSpec, PyInsertFromSelectSpec, PyInsertManySpec,
    PyInsertSpec, PyMergeSpec, PyOrderBySpec, PyReturningSpec, PySelectSpec, PyUpdateSpec,
};

#[pyclass(name = "RustCompiledQuery", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledQuery {
    pub inner: CompiledQuery,
    pub ast: Option<Arc<QueryAst>>,
    pub probe: Option<Arc<AttachedProbe>>,
}

impl PyCompiledQuery {
    pub(crate) fn from_compiled(inner: CompiledQuery) -> Self {
        Self {
            inner,
            ast: None,
            probe: None,
        }
    }

    pub(crate) fn from_ast(inner: CompiledQuery, ast: QueryAst) -> Self {
        Self {
            inner,
            ast: Some(Arc::new(ast)),
            probe: None,
        }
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
    fn params<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let mut py_vals = Vec::with_capacity(self.inner.params.len());
        for val in &self.inner.params {
            py_vals.push(value_to_py(py, val.clone())?);
        }
        PyTuple::new(py, py_vals)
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

    fn referenced_functions(&self) -> Vec<String> {
        self.ast
            .as_deref()
            .map_or_else(Vec::new, query_referenced_functions)
    }

    fn unknown_func_names(&self) -> Vec<String> {
        self.ast
            .as_deref()
            .map_or_else(Vec::new, query_unknown_func_names)
    }

    #[staticmethod]
    fn compile_select<'py>(spec: PySelectSpec<'py>) -> PyResult<Self> {
        let mut items: Vec<SelectItem> = spec
            .distinct
            .into_iter()
            .map(|on| SelectItem::Distinct(on.into_iter().map(|e| e.inner).collect()))
            .collect();
        match spec.select_exprs {
            Some(exprs) => items.extend(exprs.into_iter().map(|(e, alias)| SelectItem::Expr {
                expr: e.inner,
                alias,
            })),
            None => items.extend(
                spec.columns
                    .into_iter()
                    .map(|(table, name)| SelectItem::Column(SelectColumn { table, name })),
            ),
        }
        let stmt = SelectStmt {
            schema: spec.schema,
            table: spec.table,
            table_alias: spec.table_alias,
            is_cte_ref: spec.is_cte_ref,
            unnest_from: spec.unnest_from.map(parse_unnest_table).transpose()?,
            from_source: parse_from_func(spec.from_func)?,
            items,
            joins: parse_join_clauses(spec.joins)?,
            filter: spec.filter.map(|e| e.inner),
            group_by: parse_group_by(spec.group_by)?,
            having: spec.having.map(|e| e.inner),
            order_by: map_order_by(spec.order_by),
            limit: spec.limit,
            offset: spec.offset,
            for_lock: parse_row_lock(spec.for_lock)?,
            tag: spec.tag,
        };
        let inner = compile_select(&stmt);
        Ok(Self::from_ast(inner, QueryAst::Select(Box::new(stmt))))
    }

    #[staticmethod]
    fn compile_insert<'py>(spec: PyInsertSpec<'py>) -> PyResult<Self> {
        let values = parse_insert_values(&spec.table, &spec.columns, spec.values)?;
        let on_conflict = parse_on_conflict(&spec.table, spec.on_conflict)?;
        let stmt = InsertStmt {
            schema: spec.schema,
            table: spec.table,
            columns: spec.columns,
            values,
            on_conflict,
            returning: parse_returning_items(spec.returning)?,
            tag: spec.tag,
        };
        Ok(Self::from_ast(
            compile_insert(&stmt),
            QueryAst::Insert(Box::new(stmt)),
        ))
    }

    #[staticmethod]
    fn compile_insert_many<'py>(spec: PyInsertManySpec<'py>) -> PyResult<Self> {
        build_insert_many(spec)
    }

    #[staticmethod]
    fn compile_update<'py>(spec: PyUpdateSpec<'py>) -> PyResult<Self> {
        let sets = parse_update_sets(&spec.table, spec.sets)?;
        let origin = spec
            .origin
            .as_deref()
            .map(|o| {
                DmlOrigin::from_key(o)
                    .ok_or_else(|| PyValueError::new_err(format!("unknown update origin: {o}")))
            })
            .transpose()?;
        let stmt = UpdateStmt {
            schema: spec.schema,
            table: spec.table,
            table_alias: None,
            sets,
            from: parse_from_tables(spec.from_tables)?,
            filter: spec.filter.map(|e| e.inner),
            returning: parse_returning_items(spec.returning.unwrap_or_default())?,
            tag: spec.tag,
            origin,
        };
        Ok(Self::from_ast(
            compile_update(&stmt),
            QueryAst::Update(Box::new(stmt)),
        ))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, filter=None, returning=None, tag=None, using_tables=None))]
    fn compile_delete(
        schema: Option<String>,
        table: String,
        filter: Option<PyExpr>,
        returning: Option<Vec<PyReturningSpec>>,
        tag: Option<String>,
        using_tables: Option<Vec<PyFromTableSpec<'_>>>,
    ) -> PyResult<Self> {
        let stmt = DeleteStmt {
            schema,
            table,
            table_alias: None,
            using: parse_from_tables(using_tables)?,
            filter: filter.map(|e| e.inner),
            returning: parse_returning_items(returning.unwrap_or_default())?,
            tag,
        };
        Ok(Self::from_ast(
            compile_delete(&stmt),
            QueryAst::Delete(Box::new(stmt)),
        ))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, op_tag=None))]
    fn compile_truncate(schema: Option<String>, table: String, op_tag: Option<String>) -> Self {
        let stmt = TruncateStmt {
            schema,
            table,
            tag: op_tag,
        };
        Self::from_ast(compile_truncate(&stmt), QueryAst::Truncate(Box::new(stmt)))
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
        let mut parsed = Vec::with_capacity(seeds.len());
        for item in seeds.iter() {
            let (pk_any, code_str): (Bound<'_, PyAny>, String) = item.extract()?;
            parsed.push((py_to_value(&pk_any, &pk_ty)?, code_str));
        }
        Ok(Self::from_compiled(compile_type_table_seed(
            schema.as_deref(),
            &table,
            &pk_column,
            &pk_ty,
            &parsed,
        )))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, pk_column, pk_pg_type, keep_pks))]
    fn compile_type_table_prune(
        schema: Option<String>,
        table: String,
        pk_column: String,
        pk_pg_type: &Bound<'_, PyAny>,
        keep_pks: &Bound<'_, PyList>,
    ) -> PyResult<Self> {
        let pk_ty = extract_pg_type(pk_pg_type)?;
        let parsed = keep_pks
            .iter()
            .map(|item| py_to_value(&item, &pk_ty))
            .collect::<PyResult<Vec<_>>>()?;
        Ok(Self::from_compiled(compile_type_table_prune(
            schema.as_deref(),
            &table,
            &pk_column,
            &pk_ty,
            &parsed,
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
            nulls_not_distinct: false,
            concurrently: false,
            where_sql: None,
            method: pgdorm_ir::IndexMethod::Btree,
            opclasses: Vec::new(),
            include: Vec::new(),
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
    #[pyo3(signature = (tables, mode, nowait=false))]
    fn compile_lock_table(
        tables: Vec<(Option<String>, String)>,
        mode: &str,
        nowait: bool,
    ) -> PyResult<Self> {
        let parsed: pgdorm_compiler::TableLockMode = mode
            .parse()
            .map_err(|e: pgdorm_compiler::CompileError| PyValueError::new_err(e.to_string()))?;
        let compiled = pgdorm_compiler::compile_lock_table(&tables, parsed, nowait)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self::from_compiled(compiled))
    }

    #[staticmethod]
    #[pyo3(signature = (table_spec, temp_init_key=None))]
    fn compile_temp_ddl(
        table_spec: PyTableIrSpec,
        temp_init_key: Option<String>,
    ) -> PyResult<Vec<Self>> {
        let table = parse_table_def(table_spec)?;
        Ok(compile_create_table(&table, None)
            .into_iter()
            .map(|sql| Self::from_compiled(CompiledQuery::from_ddl_sql(sql, temp_init_key.clone())))
            .collect())
    }

    #[staticmethod]
    fn compile_insert_from_select<'py>(spec: PyInsertFromSelectSpec<'py>) -> PyResult<Self> {
        let source = spec.source.ast.as_deref().cloned().ok_or_else(|| {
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
        Ok(Self::from_ast(
            compile_insert_from_select(&stmt),
            QueryAst::InsertFromSelect(Box::new(stmt)),
        ))
    }

    fn wrap_server_json(&self, single_object: bool) -> PyResult<Self> {
        let inner = wrap_server_json(&self.inner, single_object)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self {
            inner,
            ast: self.ast.clone(),
            probe: self.probe.clone(),
        })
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

    fn with_result_formats(&self, formats: Vec<i16>) -> Self {
        let mut inner = self.inner.clone();
        inner.result_formats = formats;
        Self {
            inner,
            ast: self.ast.clone(),
            probe: self.probe.clone(),
        }
    }

    fn with_statement_timeout(&self, timeout_ms: u64) -> Self {
        let mut inner = self.inner.clone();
        inner.statement_timeout_ms = Some(timeout_ms);
        Self {
            inner,
            ast: self.ast.clone(),
            probe: self.probe.clone(),
        }
    }

    fn attach_coverage_probe(
        &self,
        schema: PyCoverageSchemaSpec,
    ) -> PyResult<(Self, PyCoverageProbe)> {
        let (attached, py_probe) =
            PyCoverageProbe::from_compiled(self.ast.as_deref(), &self.inner, schema)?;
        let cloned = Self {
            inner: self.inner.clone(),
            ast: self.ast.clone(),
            probe: attached,
        };
        Ok((cloned, py_probe))
    }

    fn inspect_coverage(&self, schema: PyCoverageSchemaSpec) -> PyResult<PyCoverageProbe> {
        PyCoverageProbe::inspect_compiled(self.ast.as_deref(), &self.inner, schema)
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

    #[getter]
    fn result_formats(&self) -> Vec<i16> {
        self.inner.result_formats.clone()
    }

    fn bind_slots(&self, bound: &Bound<'_, PyDict>) -> PyResult<Self> {
        let mut inner = self.inner.clone();
        let mut expected: std::collections::HashSet<&str> = std::collections::HashSet::new();
        for (idx, name) in self
            .inner
            .param_slots
            .iter()
            .enumerate()
            .filter_map(|(i, s)| s.as_deref().map(|n| (i, n)))
        {
            expected.insert(name);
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
        Ok(Self {
            inner,
            ast: self.ast.clone(),
            probe: None,
        })
    }
}
