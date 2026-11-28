//! Composition query builders (MERGE, SetOp, CTEs, LATERAL JSONB, RECORD[], CTI) and trace recorder.

use pgdorm_compiler::{
    compile_cti_insert, compile_insert_subtype, compile_lateral_jsonb, compile_merge,
    compile_nested_records, compile_set_op, compile_with_ctes, CteCycle, CteDef, CteMaterialized,
    CteSearch, CtiInsertStep, CtiInsertStmt, InsertSubtypeStmt, InsertValue, LateralJsonbStmt,
    LockMode, MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt,
    NestedRecordsStmt, OnConflict, OnConflictAction, OrderBy, QueryAst, ReturningItem, SearchOrder,
    SetOpKind, SetOpStmt, UpdateValue, WithStmt,
};
use pgdorm_wire::{TraceRecorder, WireFlushEvent};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::convert::{extract_pg_type, py_to_value};
use crate::expr::PyExpr;
use crate::query::PyCompiledQuery;

pub(super) type PyMergeClause = (bool, String, Vec<(String, String)>);
pub(super) type PyOrderBySpec = (Option<String>, String, bool, bool);
pub(super) type PyCteSearchSpec = (String, Vec<String>, String);
pub(super) type PyCteCycleSpec = (Vec<String>, String, String);
pub(super) type PyCteDefSpec = (
    String,
    Vec<String>,
    bool,
    Option<bool>,
    PyCompiledQuery,
    Option<(bool, PyCompiledQuery)>,
    Option<PyCteSearchSpec>,
    Option<PyCteCycleSpec>,
);

pub(super) fn map_order_by(v: Option<Vec<PyOrderBySpec>>) -> Vec<OrderBy> {
    v.unwrap_or_default()
        .into_iter()
        .map(|(table, column, descending, nulls_last)| OrderBy {
            table,
            column,
            descending,
            nulls_last,
        })
        .collect()
}

pub(super) fn parse_insert_values(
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
            if s == "__param_slot__" {
                let (name, slot_ty): (String, Bound<'_, PyAny>) = py_val.extract()?;
                let ty = extract_pg_type(&slot_ty)?;
                typed_vals.push(InsertValue::ParamSlot(name, ty));
                continue;
            }
        }
        let ty = extract_pg_type(&ty_obj)?;
        let v = py_to_value(&py_val, &ty)?;
        typed_vals.push(InsertValue::Param(v, ty));
    }
    Ok(typed_vals)
}

pub(super) fn parse_returning_items(items: Vec<(String, String)>) -> PyResult<Vec<ReturningItem>> {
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

pub(super) fn parse_update_sets(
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

pub(super) fn parse_on_conflict(oc: Option<&Bound<'_, PyAny>>) -> PyResult<Option<OnConflict>> {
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

#[allow(clippy::too_many_arguments)]
pub(super) fn build_merge(
    target_schema: Option<String>,
    target_table: String,
    source: &Bound<'_, PyAny>,
    on_pairs: Vec<(String, String)>,
    clauses: Vec<PyMergeClause>,
    returning: Vec<(String, String)>,
    target_filter: Option<PyExpr>,
    tag: Option<String>,
) -> PyResult<PyCompiledQuery> {
    let (src_kind, src_payload): (String, Bound<'_, PyAny>) = source.extract()?;
    let parsed_source = match src_kind.as_str() {
        "table" => {
            let (schema, table, is_temp): (Option<String>, String, bool) = src_payload.extract()?;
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

    Ok(PyCompiledQuery::from_compiled(compile_merge(&MergeStmt {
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

pub(super) fn build_set_op(
    op: &str,
    left: &PyCompiledQuery,
    right: &PyCompiledQuery,
    order_by: Option<Vec<PyOrderBySpec>>,
    limit: Option<i64>,
    tag: Option<String>,
) -> PyResult<PyCompiledQuery> {
    let kind = match op {
        "union" => SetOpKind::Union,
        "union_all" => SetOpKind::UnionAll,
        "intersect" => SetOpKind::Intersect,
        "intersect_all" => SetOpKind::IntersectAll,
        "except" => SetOpKind::Except,
        "except_all" => SetOpKind::ExceptAll,
        other => return Err(PyValueError::new_err(format!("unknown set op: {other}"))),
    };
    let left_ast = left
        .ast
        .clone()
        .ok_or_else(|| PyValueError::new_err("SetOp left operand must be a SELECT/SetOp/With"))?;
    let right_ast = right
        .ast
        .clone()
        .ok_or_else(|| PyValueError::new_err("SetOp right operand must be a SELECT/SetOp/With"))?;
    let stmt = SetOpStmt {
        op: kind,
        left: left_ast,
        right: right_ast,
        order_by: map_order_by(order_by),
        limit,
        tag,
    };
    let inner = compile_set_op(&stmt);
    Ok(PyCompiledQuery {
        inner,
        ast: Some(QueryAst::SetOp(Box::new(stmt))),
    })
}

pub(super) fn build_with_ctes(
    ctes: Vec<PyCteDefSpec>,
    main: &PyCompiledQuery,
    tag: Option<String>,
) -> PyResult<PyCompiledQuery> {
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
    Ok(PyCompiledQuery {
        inner,
        ast: Some(QueryAst::With(Box::new(stmt))),
    })
}

#[allow(clippy::too_many_arguments)]
pub(super) fn build_lateral_jsonb(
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
) -> PyCompiledQuery {
    PyCompiledQuery::from_compiled(compile_lateral_jsonb(&LateralJsonbStmt {
        parent_schema,
        parent_table,
        parent_cols,
        parent_key,
        child_schema,
        child_table,
        child_fk,
        json_fields,
        alias,
        child_order_by: map_order_by(child_order_by),
        parent_filter: parent_filter.map(|e| e.inner),
        child_filter: child_filter.map(|e| e.inner),
        order_by: map_order_by(order_by),
        limit,
        tag,
    }))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn build_nested_records(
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
) -> PyCompiledQuery {
    PyCompiledQuery::from_compiled(compile_nested_records(&NestedRecordsStmt {
        parent_schema,
        parent_table,
        parent_cols,
        parent_key,
        child_schema,
        child_table,
        child_cols,
        child_fk,
        alias,
        child_order_by: map_order_by(child_order_by),
        parent_filter: parent_filter.map(|e| e.inner),
        child_filter: child_filter.map(|e| e.inner),
        order_by: map_order_by(order_by),
        limit,
        tag,
    }))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn build_cti_insert(
    root_schema: Option<String>,
    root_table: String,
    root_cols: Vec<String>,
    root_values: &Bound<'_, PyList>,
    root_types: &Bound<'_, PyList>,
    root_returning_cols: Vec<String>,
    steps: &Bound<'_, PyList>,
    returning: Vec<(String, String)>,
    tag: Option<String>,
) -> PyResult<PyCompiledQuery> {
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
    Ok(PyCompiledQuery::from_compiled(compile_cti_insert(
        &CtiInsertStmt {
            root_schema,
            root_table,
            root_cols,
            root_values: typed_root,
            root_returning_cols,
            steps: parsed_steps,
            returning,
            tag,
        },
    )))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn build_insert_subtype(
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
) -> PyResult<PyCompiledQuery> {
    let typed_vals = parse_insert_values(values, value_types)?;
    Ok(PyCompiledQuery::from_compiled(compile_insert_subtype(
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
