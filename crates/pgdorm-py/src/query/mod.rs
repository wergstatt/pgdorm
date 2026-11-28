//! PyO3 compiled query handles (`RustCompiledQuery`) and wire trace recorder (`RustTraceRecorder`).

mod compose;
pub(crate) use compose::flush_event_to_py;
pub use compose::PyTraceRecorder;

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_delete, compile_insert, compile_insert_many,
    compile_raw, compile_select, compile_update, format_chunked_jsonb_object, CompiledQuery,
    DdlStmt, DeleteStmt, GroupByItem, InsertManyStmt, InsertStmt, JoinClause, JoinCondition,
    JoinKind, LockMode, QueryAst, RowLock, RowLockWait, SelectColumn, SelectItem, SelectStmt,
    UpdateStmt,
};
use pgdorm_ir::Value;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::convert::{extract_pg_type, py_to_value};
use crate::expr::PyExpr;
use crate::schema::parse_table_def;

use compose::{
    build_cti_insert, build_insert_subtype, build_lateral_jsonb, build_merge, build_nested_records,
    build_set_op, build_with_ctes, map_order_by, parse_insert_values, parse_on_conflict,
    parse_returning_items, parse_update_sets, PyCteDefSpec, PyMergeClause, PyOrderBySpec,
};

type PyColDefault = Option<(Vec<bool>, Option<String>)>;
type PyJoinSpec = (
    String,
    Option<String>,
    String,
    Option<String>,
    Option<Vec<String>>,
    Option<Vec<(String, String, String, String)>>,
    Option<PyExpr>,
);
type PyGroupBySpec = (String, Vec<Vec<PyExpr>>);
type PyRowLockSpec = (String, Vec<String>, String);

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
    #[pyo3(signature = (schema, table, columns, joins=None, filter=None, order_by=None, limit=None, tag=None, table_alias=None, select_exprs=None, group_by=None, having=None, qualify=None, for_lock=None, is_cte_ref=false))]
    #[allow(clippy::too_many_arguments)]
    fn compile_select(
        schema: Option<String>,
        table: String,
        columns: Vec<(Option<String>, String)>,
        joins: Option<Vec<PyJoinSpec>>,
        filter: Option<PyExpr>,
        order_by: Option<Vec<PyOrderBySpec>>,
        limit: Option<i64>,
        tag: Option<String>,
        table_alias: Option<String>,
        select_exprs: Option<Vec<(PyExpr, Option<String>)>>,
        group_by: Option<Vec<PyGroupBySpec>>,
        having: Option<PyExpr>,
        qualify: Option<PyExpr>,
        for_lock: Option<PyRowLockSpec>,
        is_cte_ref: bool,
    ) -> PyResult<Self> {
        let items: Vec<SelectItem> = if let Some(exprs) = select_exprs {
            exprs
                .into_iter()
                .map(|(e, alias)| SelectItem::Expr {
                    expr: e.inner,
                    alias,
                })
                .collect()
        } else {
            columns
                .into_iter()
                .map(|(t, name)| SelectItem::Column(SelectColumn { table: t, name }))
                .collect()
        };
        let mut join_clauses = Vec::new();
        for (kind_str, j_schema, j_table, j_alias, using_cols, on_pairs, extra_filter) in
            joins.unwrap_or_default()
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
        for (kind, sets) in group_by.unwrap_or_default() {
            match kind.as_str() {
                "expr" => {
                    for s in sets {
                        for e in s {
                            group_items.push(GroupByItem::Expr(e.inner));
                        }
                    }
                }
                "rollup" => {
                    let exprs = sets.into_iter().flatten().map(|e| e.inner).collect();
                    group_items.push(GroupByItem::Rollup(exprs));
                }
                "cube" => {
                    let exprs = sets.into_iter().flatten().map(|e| e.inner).collect();
                    group_items.push(GroupByItem::Cube(exprs));
                }
                "grouping_sets" => {
                    let gsets = sets
                        .into_iter()
                        .map(|s| s.into_iter().map(|e| e.inner).collect())
                        .collect();
                    group_items.push(GroupByItem::GroupingSets(gsets));
                }
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown group_by kind: {other}"
                    )))
                }
            }
        }
        let parsed_lock = match for_lock {
            None => None,
            Some((mode_str, of_tables, wait_str)) => {
                let mode = match mode_str.as_str() {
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
                let wait = match wait_str.as_str() {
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
                    of_tables,
                    wait,
                })
            }
        };
        let stmt = SelectStmt {
            schema,
            table,
            table_alias,
            is_cte_ref,
            items,
            joins: join_clauses,
            filter: filter.map(|e| e.inner),
            group_by: group_items,
            having: having.map(|e| e.inner),
            qualify: qualify.map(|e| e.inner),
            order_by: map_order_by(order_by),
            limit,
            for_lock: parsed_lock,
            tag,
        };
        let inner = compile_select(&stmt);
        Ok(Self {
            inner,
            ast: Some(QueryAst::Select(Box::new(stmt))),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, columns, values, value_types, returning, on_conflict=None, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_insert(
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        values: &Bound<'_, PyList>,
        value_types: &Bound<'_, PyList>,
        returning: Vec<(String, String)>,
        on_conflict: Option<&Bound<'_, PyAny>>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        let typed_vals = parse_insert_values(values, value_types)?;
        Ok(Self::from_compiled(compile_insert(&InsertStmt {
            schema,
            table,
            columns,
            values: typed_vals,
            on_conflict: parse_on_conflict(on_conflict)?,
            returning: parse_returning_items(returning)?,
            tag,
        })))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, columns, column_types, column_arrays, returning, tag=None, column_defaults=None, on_conflict=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_insert_many(
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        column_types: &Bound<'_, PyList>,
        column_arrays: &Bound<'_, PyList>,
        returning: Vec<(String, String)>,
        tag: Option<String>,
        column_defaults: Option<Vec<PyColDefault>>,
        on_conflict: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        if columns.len() != column_types.len() || columns.len() != column_arrays.len() {
            return Err(PyValueError::new_err(
                "columns, column_types, and column_arrays length mismatch",
            ));
        }
        let mut parsed_types = Vec::with_capacity(column_types.len());
        let mut parsed_arrays: Vec<Vec<Value>> = Vec::with_capacity(column_arrays.len());
        for (ty_obj, py_col) in column_types.iter().zip(column_arrays.iter()) {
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
            schema,
            table,
            columns,
            column_types: parsed_types,
            column_arrays: parsed_arrays,
            column_defaults: column_defaults.unwrap_or_default(),
            on_conflict: parse_on_conflict(on_conflict)?,
            returning: parse_returning_items(returning)?,
            tag,
        })))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, set_columns, set_values, set_types, filter=None, returning=None, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_update(
        schema: Option<String>,
        table: String,
        set_columns: Vec<String>,
        set_values: &Bound<'_, PyList>,
        set_types: &Bound<'_, PyList>,
        filter: Option<PyExpr>,
        returning: Option<Vec<(String, String)>>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        let sets = parse_update_sets(set_columns, set_values, set_types)?;
        Ok(Self::from_compiled(compile_update(&UpdateStmt {
            schema,
            table,
            sets,
            filter: filter.map(|e| e.inner),
            returning: parse_returning_items(returning.unwrap_or_default())?,
            tag,
        })))
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, filter=None, returning=None, tag=None))]
    fn compile_delete(
        schema: Option<String>,
        table: String,
        filter: Option<PyExpr>,
        returning: Option<Vec<(String, String)>>,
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
        let mut vals = Vec::with_capacity(seeds.len() * 2);
        let mut types = Vec::with_capacity(seeds.len() * 2);
        let mut placeholders = Vec::with_capacity(seeds.len());
        for item in seeds.iter() {
            let (pk_any, code_str): (Bound<'_, PyAny>, String) = item.extract()?;
            let pk_val = py_to_value(&pk_any, &pk_ty)?;
            vals.push(pk_val);
            types.push(pk_ty.clone());
            vals.push(Value::Text(code_str));
            types.push(pgdorm_ir::PgType::Text);
            let n = vals.len();
            placeholders.push(format!("(${}, ${n})", n - 1));
        }
        let q_ident = |s: &str| format!("\"{}\"", s.replace('"', "\"\""));
        let q_table = match &schema {
            Some(s) => format!("{}.{}", q_ident(s), q_ident(&table)),
            None => q_ident(&table),
        };
        let q_pk = q_ident(&pk_column);
        let sql = format!(
            "INSERT INTO {q_table} ({q_pk}, \"code\")\nVALUES {}\nON CONFLICT ({q_pk}) DO UPDATE SET \"code\" = EXCLUDED.\"code\"",
            placeholders.join(", ")
        );
        Ok(Self::from_compiled(compile_raw(sql, vals, types, false)))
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
        let mut inner = compile_raw(sql, Vec::new(), Vec::new(), false);
        inner.temp_init_key = temp_init_key;
        Self::from_compiled(inner)
    }

    #[staticmethod]
    fn compile_temp_analyze(table: String) -> Self {
        let sql = compile_ddl(&DdlStmt::AnalyzeTable {
            schema: "pg_temp".to_string(),
            table,
        });
        Self::from_compiled(compile_raw(sql, Vec::new(), Vec::new(), false))
    }

    #[staticmethod]
    #[pyo3(signature = (table_spec, temp_init_key=None))]
    fn compile_temp_ddl(
        table_spec: &Bound<'_, PyAny>,
        temp_init_key: Option<String>,
    ) -> PyResult<Vec<Self>> {
        let table = parse_table_def(table_spec)?;
        let stmts = compile_create_table(&table, None);
        Ok(stmts
            .into_iter()
            .map(|sql| {
                let mut inner = compile_raw(sql, Vec::new(), Vec::new(), false);
                inner.temp_init_key = temp_init_key.clone();
                Self::from_compiled(inner)
            })
            .collect())
    }

    #[staticmethod]
    #[pyo3(signature = (target_schema, target_table, source, on_pairs, clauses, returning, target_filter=None, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_merge(
        target_schema: Option<String>,
        target_table: String,
        source: &Bound<'_, PyAny>,
        on_pairs: Vec<(String, String)>,
        clauses: Vec<PyMergeClause>,
        returning: Vec<(String, String)>,
        target_filter: Option<PyExpr>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        build_merge(
            target_schema,
            target_table,
            source,
            on_pairs,
            clauses,
            returning,
            target_filter,
            tag,
        )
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
    #[pyo3(signature = (parent_schema, parent_table, parent_cols, parent_key, child_schema, child_table, child_fk, json_fields, alias, child_order_by=None, parent_filter=None, child_filter=None, order_by=None, limit=None, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_lateral_jsonb(
        parent_schema: Option<String>,
        parent_table: String,
        parent_cols: Vec<String>,
        parent_key: String,
        child_schema: Option<String>,
        child_table: String,
        child_fk: String,
        json_fields: Vec<(String, String)>,
        alias: String,
        child_order_by: Option<Vec<PyOrderBySpec>>,
        parent_filter: Option<PyExpr>,
        child_filter: Option<PyExpr>,
        order_by: Option<Vec<PyOrderBySpec>>,
        limit: Option<i64>,
        tag: Option<String>,
    ) -> Self {
        build_lateral_jsonb(
            parent_schema,
            parent_table,
            parent_cols,
            parent_key,
            child_schema,
            child_table,
            child_fk,
            json_fields,
            alias,
            child_order_by,
            parent_filter,
            child_filter,
            order_by,
            limit,
            tag,
        )
    }

    #[staticmethod]
    #[pyo3(signature = (parent_schema, parent_table, parent_cols, parent_key, child_schema, child_table, child_cols, child_fk, alias, child_order_by=None, parent_filter=None, child_filter=None, order_by=None, limit=None, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_nested_records(
        parent_schema: Option<String>,
        parent_table: String,
        parent_cols: Vec<String>,
        parent_key: String,
        child_schema: Option<String>,
        child_table: String,
        child_cols: Vec<String>,
        child_fk: String,
        alias: String,
        child_order_by: Option<Vec<PyOrderBySpec>>,
        parent_filter: Option<PyExpr>,
        child_filter: Option<PyExpr>,
        order_by: Option<Vec<PyOrderBySpec>>,
        limit: Option<i64>,
        tag: Option<String>,
    ) -> Self {
        build_nested_records(
            parent_schema,
            parent_table,
            parent_cols,
            parent_key,
            child_schema,
            child_table,
            child_cols,
            child_fk,
            alias,
            child_order_by,
            parent_filter,
            child_filter,
            order_by,
            limit,
            tag,
        )
    }

    #[staticmethod]
    #[pyo3(signature = (root_schema, root_table, root_cols, root_values, root_types, root_returning_cols, steps, returning, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_cti_insert(
        root_schema: Option<String>,
        root_table: String,
        root_cols: Vec<String>,
        root_values: &Bound<'_, PyList>,
        root_types: &Bound<'_, PyList>,
        root_returning_cols: Vec<String>,
        steps: &Bound<'_, PyList>,
        returning: Vec<(String, String)>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        build_cti_insert(
            root_schema,
            root_table,
            root_cols,
            root_values,
            root_types,
            root_returning_cols,
            steps,
            returning,
            tag,
        )
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, pk_name, columns, values, value_types, sub_returning_cols, ancestors, hydrate_table, returning, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_insert_subtype(
        schema: Option<String>,
        table: String,
        pk_name: String,
        columns: Vec<String>,
        values: &Bound<'_, PyList>,
        value_types: &Bound<'_, PyList>,
        sub_returning_cols: Vec<String>,
        ancestors: Vec<(Option<String>, String)>,
        hydrate_table: bool,
        returning: Vec<(String, String)>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        build_insert_subtype(
            schema,
            table,
            pk_name,
            columns,
            values,
            value_types,
            sub_returning_cols,
            ancestors,
            hydrate_table,
            returning,
            tag,
        )
    }

    #[staticmethod]
    fn format_chunked_jsonb_object(table_alias: String, fields: Vec<(String, String)>) -> String {
        format_chunked_jsonb_object(&table_alias, &fields)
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
