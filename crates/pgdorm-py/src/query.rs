//! PyO3 compiled query handles (`RustCompiledQuery`) and wire trace recorder (`RustTraceRecorder`).

use pgdorm_compiler::{
    compile_create_table, compile_cti_insert, compile_ddl, compile_delete, compile_insert,
    compile_insert_many, compile_insert_subtype, compile_lateral_jsonb, compile_merge,
    compile_nested_records, compile_raw, compile_select, compile_set_op, compile_update,
    compile_with_ctes, format_chunked_jsonb_object, CompiledQuery, CteCycle, CteDef,
    CteMaterialized, CteSearch, CtiInsertStep, CtiInsertStmt, DdlStmt, DeleteStmt, GroupByItem,
    InsertManyStmt, InsertStmt, InsertSubtypeStmt, InsertValue, JoinClause, JoinCondition,
    JoinKind, LateralJsonbStmt, LockMode, MergeAction, MergeClause, MergeReturningItem,
    MergeSource, MergeStmt, NestedRecordsStmt, OnConflict, OnConflictAction, OrderBy, QueryAst,
    ReturningItem, RowLock, RowLockWait, SearchOrder, SelectColumn, SelectItem, SelectStmt,
    SetOpKind, SetOpStmt, UpdateStmt, UpdateValue, WithStmt,
};
use pgdorm_ir::Value;
use pgdorm_wire::{TraceRecorder, WireFlushEvent};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::convert::{extract_pg_type, py_to_value};
use crate::expr::PyExpr;
use crate::schema::parse_table_def;

type PyMergeClause = (bool, String, Vec<(String, String)>);
type PyColDefault = Option<(Vec<bool>, Option<String>)>;
type PyOrderBySpec = (Option<String>, String, bool, bool);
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
type PyCteSearchSpec = (String, Vec<String>, String);
type PyCteCycleSpec = (Vec<String>, String, String);
type PyCteDefSpec = (
    String,
    Vec<String>,
    bool,
    Option<bool>,
    PyCompiledQuery,
    Option<(bool, PyCompiledQuery)>,
    Option<PyCteSearchSpec>,
    Option<PyCteCycleSpec>,
);

#[pyclass(name = "RustCompiledQuery", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledQuery {
    pub inner: CompiledQuery,
    pub ast: Option<QueryAst>,
}

impl PyCompiledQuery {
    fn from_compiled(inner: CompiledQuery) -> Self {
        Self { inner, ast: None }
    }
}

fn parse_insert_values(
    values: &Bound<'_, PyList>,
    value_types: &Bound<'_, PyList>,
) -> PyResult<Vec<InsertValue>> {
    if values.len() != value_types.len() {
        return Err(PyValueError::new_err(
            "values and value_types length mismatch",
        ));
    }
    let mut typed_vals = Vec::with_capacity(values.len());
    for (py_val, ty_obj) in values.iter().zip(value_types.iter()) {
        if let Ok(s) = ty_obj.extract::<String>() {
            if s == "__currval__" {
                let (schema, table, column): (Option<String>, String, String) = py_val.extract()?;
                typed_vals.push(InsertValue::Currval {
                    schema,
                    table,
                    column,
                });
                continue;
            }
        }
        let ty = extract_pg_type(&ty_obj)?;
        let v = py_to_value(&py_val, &ty)?;
        typed_vals.push(InsertValue::Param(v, ty));
    }
    Ok(typed_vals)
}

fn parse_returning_items(items: Vec<(String, String)>) -> PyResult<Vec<ReturningItem>> {
    items
        .into_iter()
        .map(|(kind, col)| match kind.as_str() {
            "col" => Ok(ReturningItem::Column(col)),
            "old" => Ok(ReturningItem::Old(col)),
            "new" => Ok(ReturningItem::New(col)),
            other => Err(PyValueError::new_err(format!(
                "unknown returning kind: {other}"
            ))),
        })
        .collect()
}

fn parse_update_sets(
    set_columns: Vec<String>,
    set_values: &Bound<'_, PyList>,
    set_types: &Bound<'_, PyList>,
) -> PyResult<Vec<(String, UpdateValue)>> {
    if set_columns.len() != set_values.len() || set_columns.len() != set_types.len() {
        return Err(PyValueError::new_err("SET columns/values/types mismatch"));
    }
    let mut sets = Vec::with_capacity(set_columns.len());
    for ((col, py_val), ty_obj) in set_columns
        .into_iter()
        .zip(set_values.iter())
        .zip(set_types.iter())
    {
        if let Ok(s) = ty_obj.extract::<String>() {
            if s == "__expr__" {
                let expr: PyExpr = py_val.extract()?;
                sets.push((col, UpdateValue::Expr(expr.inner)));
                continue;
            }
        }
        let ty = extract_pg_type(&ty_obj)?;
        let v = py_to_value(&py_val, &ty)?;
        sets.push((col, UpdateValue::Param(v, ty)));
    }
    Ok(sets)
}

fn parse_on_conflict(oc: Option<&Bound<'_, PyAny>>) -> PyResult<Option<OnConflict>> {
    let Some(oc_obj) = oc else {
        return Ok(None);
    };
    let (action_str, target_columns, payload): (String, Vec<String>, Bound<'_, PyAny>) =
        oc_obj.extract()?;
    let action = match action_str.as_str() {
        "do_nothing" => OnConflictAction::DoNothing,
        "do_update" => {
            let (set_cols, set_vals, set_types, where_expr): (
                Vec<String>,
                Bound<'_, PyList>,
                Bound<'_, PyList>,
                Option<PyExpr>,
            ) = payload.extract()?;
            let sets = parse_update_sets(set_cols, &set_vals, &set_types)?;
            OnConflictAction::DoUpdate {
                sets,
                where_clause: where_expr.map(|e| e.inner),
            }
        }
        "do_select" => {
            let lock_str: Option<String> = payload.extract()?;
            let lock = match lock_str.as_deref() {
                None => None,
                Some("update") => Some(LockMode::ForUpdate),
                Some("no_key_update") => Some(LockMode::ForNoKeyUpdate),
                Some("share") => Some(LockMode::ForShare),
                Some("key_share") => Some(LockMode::ForKeyShare),
                Some(other) => {
                    return Err(PyValueError::new_err(format!(
                        "unknown lock mode for DO SELECT: {other}"
                    )))
                }
            };
            OnConflictAction::DoSelect { lock }
        }
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown ON CONFLICT action: {other}"
            )))
        }
    };
    Ok(Some(OnConflict {
        target_columns,
        action,
    }))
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
        let order_specs = order_by
            .unwrap_or_default()
            .into_iter()
            .map(|(table, column, descending, nulls_last)| OrderBy {
                table,
                column,
                descending,
                nulls_last,
            })
            .collect();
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
            order_by: order_specs,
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
        let (src_kind, src_payload): (String, Bound<'_, PyAny>) = source.extract()?;
        let parsed_source = match src_kind.as_str() {
            "table" => {
                let (schema, table, is_temp): (Option<String>, String, bool) =
                    src_payload.extract()?;
                MergeSource::Table {
                    schema,
                    table,
                    is_temp,
                }
            }
            "unnest" => {
                let (columns, col_types, col_arrays): (
                    Vec<String>,
                    Bound<'_, PyList>,
                    Bound<'_, PyList>,
                ) = src_payload.extract()?;
                let mut parsed_types = Vec::with_capacity(col_types.len());
                let mut parsed_arrays = Vec::with_capacity(col_arrays.len());
                for (ty_obj, py_col) in col_types.iter().zip(col_arrays.iter()) {
                    let ty = extract_pg_type(&ty_obj)?;
                    let py_list = py_col.cast::<PyList>()?;
                    let mut vals = Vec::with_capacity(py_list.len());
                    for item in py_list.iter() {
                        vals.push(py_to_value(&item, &ty)?);
                    }
                    parsed_types.push(ty);
                    parsed_arrays.push(vals);
                }
                MergeSource::Unnest {
                    columns,
                    column_types: parsed_types,
                    column_arrays: parsed_arrays,
                }
            }
            "select" => {
                let sub: PyRef<'_, PyCompiledQuery> = src_payload.extract()?;
                let Some(QueryAst::Select(sel)) = &sub.ast else {
                    return Err(PyValueError::new_err(
                        "MERGE USING select requires a SELECT query",
                    ));
                };
                MergeSource::Select(sel.clone())
            }
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown merge source kind: {other}"
                )))
            }
        };
        let mut parsed_clauses = Vec::with_capacity(clauses.len());
        for (matched, kind, pairs) in clauses {
            let action = match kind.as_str() {
                "update" => MergeAction::Update { sets: pairs },
                "insert" => MergeAction::Insert { columns: pairs },
                "delete" => MergeAction::Delete,
                "do_nothing" => MergeAction::DoNothing,
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown merge action: {other}"
                    )))
                }
            };
            parsed_clauses.push(MergeClause { matched, action });
        }

        let mut parsed_ret = Vec::with_capacity(returning.len());
        for (kind, col) in returning {
            match kind.as_str() {
                "merge_action" => parsed_ret.push(MergeReturningItem::MergeAction),
                "col" => parsed_ret.push(MergeReturningItem::TargetCol(col)),
                "old" => parsed_ret.push(MergeReturningItem::Old(col)),
                "new" => parsed_ret.push(MergeReturningItem::New(col)),
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown merge returning kind: {other}"
                    )))
                }
            }
        }

        Ok(Self::from_compiled(compile_merge(&MergeStmt {
            target_schema,
            target_table,
            source: parsed_source,
            on: on_pairs,
            target_filter: target_filter.map(|e| e.inner),
            clauses: parsed_clauses,
            returning: parsed_ret,
            tag,
        })))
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
        let kind = match op {
            "union" => SetOpKind::Union,
            "union_all" => SetOpKind::UnionAll,
            "intersect" => SetOpKind::Intersect,
            "intersect_all" => SetOpKind::IntersectAll,
            "except" => SetOpKind::Except,
            "except_all" => SetOpKind::ExceptAll,
            other => return Err(PyValueError::new_err(format!("unknown set op: {other}"))),
        };
        let left_ast = left.ast.clone().ok_or_else(|| {
            PyValueError::new_err("SetOp left operand must be a SELECT/SetOp/With")
        })?;
        let right_ast = right.ast.clone().ok_or_else(|| {
            PyValueError::new_err("SetOp right operand must be a SELECT/SetOp/With")
        })?;
        let order_specs: Vec<OrderBy> = order_by
            .unwrap_or_default()
            .into_iter()
            .map(|(table, column, descending, nulls_last)| OrderBy {
                table,
                column,
                descending,
                nulls_last,
            })
            .collect();
        let stmt = SetOpStmt {
            op: kind,
            left: left_ast,
            right: right_ast,
            order_by: order_specs,
            limit,
            tag,
        };
        let inner = compile_set_op(&stmt);
        Ok(Self {
            inner,
            ast: Some(QueryAst::SetOp(Box::new(stmt))),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (ctes, main, tag=None))]
    fn compile_with_ctes(
        ctes: Vec<PyCteDefSpec>,
        main: &PyCompiledQuery,
        tag: Option<String>,
    ) -> PyResult<Self> {
        let mut parsed = Vec::with_capacity(ctes.len());
        for (name, columns, recursive, mat, base, rec_step, search, cycle) in ctes {
            let materialized = mat.map(|m| {
                if m {
                    CteMaterialized::Materialized
                } else {
                    CteMaterialized::NotMaterialized
                }
            });
            let parsed_search = match search {
                None => None,
                Some((order_str, by_columns, set_column)) => {
                    let order = match order_str.as_str() {
                        "depth" => SearchOrder::Depth,
                        "breadth" => SearchOrder::Breadth,
                        other => {
                            return Err(PyValueError::new_err(format!(
                                "unknown CTE SEARCH order: {other}"
                            )))
                        }
                    };
                    Some(CteSearch {
                        order,
                        by_columns,
                        set_column,
                    })
                }
            };
            let parsed_cycle = cycle.map(|(columns, set_column, using_column)| CteCycle {
                columns,
                set_column,
                using_column,
            });
            let base_ast = base
                .ast
                .ok_or_else(|| PyValueError::new_err("CTE base must be a SELECT/SetOp/With"))?;
            let step_ast = match rec_step {
                None => None,
                Some((ua, q)) => Some((
                    ua,
                    q.ast.ok_or_else(|| {
                        PyValueError::new_err("CTE recursive step must be a SELECT/SetOp/With")
                    })?,
                )),
            };
            parsed.push(CteDef {
                name,
                columns,
                recursive,
                materialized,
                base: base_ast,
                recursive_step: step_ast,
                search: parsed_search,
                cycle: parsed_cycle,
            });
        }
        let main_ast = main
            .ast
            .clone()
            .ok_or_else(|| PyValueError::new_err("WITH main query must be a SELECT/SetOp/With"))?;
        let stmt = WithStmt {
            ctes: parsed,
            main: main_ast,
            tag,
        };
        let inner = compile_with_ctes(&stmt);
        Ok(Self {
            inner,
            ast: Some(QueryAst::With(Box::new(stmt))),
        })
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
        let map_order = |v: Option<Vec<PyOrderBySpec>>| -> Vec<OrderBy> {
            v.unwrap_or_default()
                .into_iter()
                .map(|(table, column, descending, nulls_last)| OrderBy {
                    table,
                    column,
                    descending,
                    nulls_last,
                })
                .collect()
        };
        Self::from_compiled(compile_lateral_jsonb(&LateralJsonbStmt {
            parent_schema,
            parent_table,
            parent_cols,
            parent_key,
            child_schema,
            child_table,
            child_fk,
            json_fields,
            alias,
            child_order_by: map_order(child_order_by),
            parent_filter: parent_filter.map(|e| e.inner),
            child_filter: child_filter.map(|e| e.inner),
            order_by: map_order(order_by),
            limit,
            tag,
        }))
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
        let map_order = |v: Option<Vec<PyOrderBySpec>>| -> Vec<OrderBy> {
            v.unwrap_or_default()
                .into_iter()
                .map(|(table, column, descending, nulls_last)| OrderBy {
                    table,
                    column,
                    descending,
                    nulls_last,
                })
                .collect()
        };
        Self::from_compiled(compile_nested_records(&NestedRecordsStmt {
            parent_schema,
            parent_table,
            parent_cols,
            parent_key,
            child_schema,
            child_table,
            child_cols,
            child_fk,
            alias,
            child_order_by: map_order(child_order_by),
            parent_filter: parent_filter.map(|e| e.inner),
            child_filter: child_filter.map(|e| e.inner),
            order_by: map_order(order_by),
            limit,
            tag,
        }))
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
        let typed_root = parse_insert_values(root_values, root_types)?;
        let mut parsed_steps = Vec::with_capacity(steps.len());
        for item in steps.iter() {
            let (schema, table, pk_name, disc_name, extra_cols, ret_cols): (
                Option<String>,
                String,
                String,
                Option<String>,
                Bound<'_, PyList>,
                Vec<String>,
            ) = item.extract()?;
            let mut parsed_extra = Vec::with_capacity(extra_cols.len());
            for ec in extra_cols.iter() {
                let (cname, py_val, ty_obj): (String, Bound<'_, PyAny>, Bound<'_, PyAny>) =
                    ec.extract()?;
                let ty = extract_pg_type(&ty_obj)?;
                let v = py_to_value(&py_val, &ty)?;
                parsed_extra.push((cname, v, ty));
            }
            parsed_steps.push(CtiInsertStep {
                schema,
                table,
                pk_name,
                disc_name,
                extra_cols: parsed_extra,
                returning_cols: ret_cols,
            });
        }
        Ok(Self::from_compiled(compile_cti_insert(&CtiInsertStmt {
            root_schema,
            root_table,
            root_cols,
            root_values: typed_root,
            root_returning_cols,
            steps: parsed_steps,
            returning,
            tag,
        })))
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
        let typed_vals = parse_insert_values(values, value_types)?;
        Ok(Self::from_compiled(compile_insert_subtype(
            &InsertSubtypeStmt {
                schema,
                table,
                pk_name,
                columns,
                values: typed_vals,
                sub_returning_cols,
                ancestors,
                hydrate_table,
                returning,
                tag,
            },
        )))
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

#[pyclass(name = "RustTraceRecorder", from_py_object)]
#[derive(Clone)]
pub struct PyTraceRecorder {
    pub inner: TraceRecorder,
}

pub(crate) fn flush_event_to_py<'py>(
    py: Python<'py>,
    ev: &WireFlushEvent,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("wave_index", ev.wave_index)?;
    d.set_item("sync_count", ev.sync_count)?;
    d.set_item("bytes_sent", ev.bytes_sent)?;
    d.set_item("bytes_recv", ev.bytes_recv)?;
    d.set_item("wall_us", ev.wall_us)?;
    d.set_item("pool_wait_us", ev.pool_wait_us)?;
    d.set_item("error_sqlstate", ev.error_sqlstate.as_deref())?;
    d.set_item("error_message", ev.error_message.as_deref())?;
    let stmts = PyList::empty(py);
    for st in &ev.statements {
        let sd = PyDict::new(py);
        sd.set_item("sql", &st.sql)?;
        sd.set_item("op_tag", st.op_tag.as_deref())?;
        sd.set_item("shape_hash", st.shape_hash)?;
        sd.set_item("prepared_hit", st.prepared_hit)?;
        sd.set_item("rows", st.rows)?;
        sd.set_item("rows_affected", st.rows_affected)?;
        stmts.append(sd)?;
    }
    d.set_item("statements", stmts)?;
    Ok(d)
}

#[pymethods]
impl PyTraceRecorder {
    #[new]
    fn new() -> Self {
        Self {
            inner: TraceRecorder::new(),
        }
    }

    fn snapshot(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        let events = self.inner.snapshot();
        let py_events = PyList::empty(py);
        for ev in &events {
            py_events.append(flush_event_to_py(py, ev)?)?;
        }
        Ok(py_events.into_any().unbind())
    }

    fn clear(&self) {
        self.inner.clear();
    }
}
