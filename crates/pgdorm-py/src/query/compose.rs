//! Composition query builders (MERGE, SetOp, CTEs, LATERAL JSONB, CTI) and trace recorder.

use pgdorm_compiler::{
    compile_cti_insert, compile_insert_subtype, compile_lateral_jsonb, compile_merge,
    compile_set_op, compile_with_ctes, CteCycle, CteDef, CteMaterialized, CteSearch, CtiInsertStep,
    CtiInsertStmt, Expr, FuncExpr, FuncName, InsertSubtypeStmt, InsertValue, LateralJsonbStmt,
    LockMode, MergeAction, MergeClause, MergeMatchKind, MergeSource, MergeStmt, MergeValue,
    OnConflict, OnConflictAction, OrderBy, QueryAst, ReturningItem, SearchOrder, SetOpKind,
    SetOpStmt, UpdateValue, WithStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::convert::extract_pg_type;
use crate::convert::py_to_value_ctx;
use crate::query::insert_select::parse_insert_values;
use crate::query::specs::{
    parse_merge_returning, PyCtiInsertSpec, PyInsertSubtypeSpec, PyLateralJsonbSpec,
    PyMergeAssignSpec, PyMergeSpec, PyOrderBySpec, PyReturningSpec,
};
use crate::query::specs::{PyCteDefSpec, PyOnConflictSpec, PyUpdateSetSpec};
use crate::query::PyCompiledQuery;

pub(super) fn map_order_by(v: Option<Vec<PyOrderBySpec>>) -> Vec<OrderBy> {
    v.unwrap_or_default().into_iter().map(Into::into).collect()
}

pub(super) fn parse_returning_items(items: Vec<PyReturningSpec>) -> PyResult<Vec<ReturningItem>> {
    items
        .into_iter()
        .map(|r| match r.kind.as_str() {
            "col" => Ok(r.into_column_item()),
            "old" => Ok(ReturningItem::Old(r.column)),
            "new" => Ok(ReturningItem::New(r.column)),
            "expr" => {
                let expr = r
                    .expr
                    .ok_or_else(|| PyValueError::new_err("returning expr missing inner expr"))?;
                Ok(ReturningItem::Expr {
                    expr: expr.inner,
                    alias: r.alias,
                })
            }
            other => Err(PyValueError::new_err(format!(
                "unknown returning kind: {other}"
            ))),
        })
        .collect()
}

pub(super) fn parse_update_sets(
    table: &str,
    items: Vec<PyUpdateSetSpec<'_>>,
) -> PyResult<Vec<(String, UpdateValue)>> {
    let mut sets = Vec::with_capacity(items.len());
    for item in items {
        if let Some(expr) = item.expr {
            sets.push((item.column, UpdateValue::Expr(expr.inner)));
            continue;
        }
        let ty_obj = item
            .pg_type
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("update set param missing pg_type"))?;
        let ty = extract_pg_type(ty_obj)?;
        let v = py_to_value_ctx(&item.value, &ty, table, &item.column, None)?;
        sets.push((item.column, UpdateValue::Param(v, ty)));
    }
    Ok(sets)
}

pub(super) fn parse_on_conflict(
    table: &str,
    oc: Option<PyOnConflictSpec<'_>>,
) -> PyResult<Option<OnConflict>> {
    let Some(oc_spec) = oc else {
        return Ok(None);
    };
    let action = match oc_spec.action.as_str() {
        "do_nothing" => OnConflictAction::DoNothing,
        "do_update" => {
            let sets = parse_update_sets(table, oc_spec.sets)?;
            OnConflictAction::DoUpdate {
                sets,
                where_clause: oc_spec.where_expr.map(|e| Box::new(e.inner)),
            }
        }
        "do_select" => {
            let lock = oc_spec
                .lock
                .as_deref()
                .map(|m| {
                    LockMode::from_key(m).ok_or_else(|| {
                        PyValueError::new_err(format!("unknown lock mode for DO SELECT: {m}"))
                    })
                })
                .transpose()?;
            OnConflictAction::DoSelect { lock }
        }
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown ON CONFLICT action: {other}"
            )))
        }
    };
    Ok(Some(OnConflict {
        target_columns: oc_spec.target_columns,
        action,
    }))
}

fn parse_merge_assignments(items: Vec<PyMergeAssignSpec>) -> PyResult<Vec<(String, MergeValue)>> {
    items
        .into_iter()
        .map(|item| match (item.source_col, item.expr) {
            (Some(sc), None) => Ok((item.target, MergeValue::SourceCol(sc))),
            (None, Some(expr)) => Ok((item.target, MergeValue::Expr(expr.inner))),
            _ => Err(PyValueError::new_err(format!(
                "merge assignment for {:?} must specify exactly one of source_col or expr",
                item.target
            ))),
        })
        .collect()
}

fn now_merge_value() -> MergeValue {
    MergeValue::Expr(Expr::Func(Box::new(FuncExpr {
        name: FuncName::now(),
        args: Vec::new(),
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    })))
}

fn parse_merge_source(
    target_table: &str,
    src: crate::query::specs::PyMergeSourceSpec<'_>,
) -> PyResult<MergeSource> {
    match src.kind.as_str() {
        "table" => Ok(MergeSource::Table {
            schema: src.schema,
            table: src
                .table
                .ok_or_else(|| PyValueError::new_err("MERGE USING table requires table name"))?,
            is_temp: src.is_temp,
        }),
        "unnest" => {
            let mut column_types = Vec::with_capacity(src.column_types.len());
            let mut column_arrays = Vec::with_capacity(src.column_arrays.len());
            for (col_idx, (ty_obj, py_list)) in src
                .column_types
                .iter()
                .zip(src.column_arrays.iter())
                .enumerate()
            {
                let ty = extract_pg_type(ty_obj)?;
                let col_name = src.columns.get(col_idx).map(String::as_str).unwrap_or("?");
                let vals = py_list
                    .iter()
                    .enumerate()
                    .map(|(row_idx, item)| {
                        py_to_value_ctx(&item, &ty, target_table, col_name, Some(row_idx))
                    })
                    .collect::<PyResult<Vec<_>>>()?;
                column_types.push(ty);
                column_arrays.push(vals);
            }
            Ok(MergeSource::Unnest {
                table: src.table,
                columns: src.columns,
                column_types,
                column_arrays,
            })
        }
        "select" => match src
            .select_query
            .ok_or_else(|| PyValueError::new_err("MERGE USING select requires select_query"))?
            .ast
            .as_deref()
        {
            Some(QueryAst::Select(sel)) => Ok(MergeSource::Select(sel.clone())),
            _ => Err(PyValueError::new_err(
                "MERGE USING select requires a SELECT query",
            )),
        },
        other => Err(PyValueError::new_err(format!(
            "unknown merge source kind: {other}"
        ))),
    }
}

pub(super) fn build_merge(spec: PyMergeSpec<'_>) -> PyResult<PyCompiledQuery> {
    let parsed_source = parse_merge_source(&spec.target_table, spec.source)?;
    let mut parsed_clauses = Vec::with_capacity(spec.clauses.len());
    for clause in spec.clauses {
        let kind = match clause.kind.as_str() {
            "matched" => MergeMatchKind::Matched,
            "not_matched" => MergeMatchKind::NotMatchedByTarget,
            "not_matched_by_source" => MergeMatchKind::NotMatchedBySource,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown merge clause kind: {other}"
                )))
            }
        };
        let action = match clause.action.as_str() {
            "update" => {
                let mut sets = parse_merge_assignments(clause.assignments)?;
                sets.extend(
                    clause
                        .stamp_now_columns
                        .into_iter()
                        .map(|col| (col, now_merge_value())),
                );
                MergeAction::Update { sets }
            }
            "insert" => MergeAction::Insert {
                columns: parse_merge_assignments(clause.assignments)?,
            },
            "delete" => MergeAction::Delete,
            "do_nothing" => MergeAction::DoNothing,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown merge action: {other}"
                )))
            }
        };
        parsed_clauses.push(MergeClause {
            kind,
            condition: clause.condition.map(|e| e.inner),
            action,
        });
    }

    let parsed_ret = parse_merge_returning(spec.returning)?;

    let stmt = MergeStmt {
        target_schema: spec.target_schema,
        target_table: spec.target_table,
        source: parsed_source,
        on: spec.on_pairs,
        target_filter: spec.target_filter.map(|e| e.inner),
        clauses: parsed_clauses,
        returning: parsed_ret,
        tag: spec.tag,
    };
    let inner = compile_merge(&stmt);
    Ok(PyCompiledQuery::from_ast(
        inner,
        QueryAst::Merge(Box::new(stmt)),
    ))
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
    let left_ast =
        left.ast.as_deref().cloned().ok_or_else(|| {
            PyValueError::new_err("SetOp left operand must be a SELECT/SetOp/With")
        })?;
    let right_ast =
        right.ast.as_deref().cloned().ok_or_else(|| {
            PyValueError::new_err("SetOp right operand must be a SELECT/SetOp/With")
        })?;
    let stmt = SetOpStmt {
        op: kind,
        left: left_ast,
        right: right_ast,
        order_by: map_order_by(order_by),
        limit,
        tag,
    };
    let inner = compile_set_op(&stmt);
    Ok(PyCompiledQuery::from_ast(
        inner,
        QueryAst::SetOp(Box::new(stmt)),
    ))
}

pub(super) fn build_with_ctes(
    ctes: Vec<PyCteDefSpec>,
    main: &PyCompiledQuery,
    tag: Option<String>,
) -> PyResult<PyCompiledQuery> {
    let mut parsed = Vec::with_capacity(ctes.len());
    for cte in ctes {
        let materialized = cte.materialized.map(|m| {
            if m {
                CteMaterialized::Materialized
            } else {
                CteMaterialized::NotMaterialized
            }
        });
        let parsed_search = match cte.search {
            None => None,
            Some(s) => {
                let order = match s.order.as_str() {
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
                    by_columns: s.by_columns,
                    set_column: s.set_column,
                })
            }
        };
        let parsed_cycle = cte.cycle.map(|c| CteCycle {
            columns: c.columns,
            set_column: c.set_column,
            using_column: c.using_column,
        });
        let base_ast = cte
            .base
            .ast
            .as_deref()
            .cloned()
            .ok_or_else(|| PyValueError::new_err("CTE base must be a SELECT/SetOp/With"))?;
        let step_ast = match cte.recursive_step {
            None => None,
            Some((ua, q)) => Some((
                ua,
                q.ast.as_deref().cloned().ok_or_else(|| {
                    PyValueError::new_err("CTE recursive step must be a SELECT/SetOp/With")
                })?,
            )),
        };
        parsed.push(CteDef {
            name: cte.name,
            columns: cte.columns,
            recursive: cte.recursive,
            materialized,
            base: base_ast,
            recursive_step: step_ast,
            search: parsed_search,
            cycle: parsed_cycle,
        });
    }
    let main_ast = main
        .ast
        .as_deref()
        .cloned()
        .ok_or_else(|| PyValueError::new_err("WITH main query must be a SELECT/SetOp/With"))?;
    let stmt = WithStmt {
        ctes: parsed,
        main: main_ast,
        tag,
    };
    let inner = compile_with_ctes(&stmt);
    Ok(PyCompiledQuery::from_ast(
        inner,
        QueryAst::With(Box::new(stmt)),
    ))
}

pub(super) fn build_lateral_jsonb(spec: PyLateralJsonbSpec) -> PyCompiledQuery {
    let stmt = LateralJsonbStmt {
        parent_schema: spec.parent_schema,
        parent_table: spec.parent_table,
        parent_cols: spec.parent_cols,
        parent_key: spec.parent_key,
        child_schema: spec.child_schema,
        child_table: spec.child_table,
        child_fk: spec.child_fk,
        json_fields: spec.json_fields,
        alias: spec.alias,
        child_order_by: map_order_by(spec.child_order_by),
        parent_filter: spec.parent_filter.map(|e| e.inner),
        child_filter: spec.child_filter.map(|e| e.inner),
        order_by: map_order_by(spec.order_by),
        limit: spec.limit,
        tag: spec.tag,
        use_json: spec.use_json,
    };
    let inner = compile_lateral_jsonb(&stmt);
    PyCompiledQuery::from_ast(inner, QueryAst::LateralJsonb(Box::new(stmt)))
}

pub(super) fn build_cti_insert(spec: PyCtiInsertSpec<'_>) -> PyResult<PyCompiledQuery> {
    let typed_root = parse_insert_values(&spec.root_table, &spec.root_cols, spec.root_values)?;
    let mut parsed_steps = Vec::with_capacity(spec.steps.len());
    for step in spec.steps {
        let mut parsed_extra = Vec::with_capacity(step.extra_cols.len());
        for ec in step.extra_cols {
            let ty = extract_pg_type(&ec.pg_type)?;
            let v = py_to_value_ctx(&ec.value, &ty, &step.table, &ec.name, None)?;
            parsed_extra.push((ec.name, v, ty));
        }
        parsed_steps.push(CtiInsertStep {
            schema: step.schema,
            table: step.table,
            pk_name: step.pk_name,
            disc_name: step.disc_name,
            extra_cols: parsed_extra,
            returning_cols: step.returning_cols,
        });
    }
    Ok(PyCompiledQuery::from_compiled(compile_cti_insert(
        &CtiInsertStmt {
            root_schema: spec.root_schema,
            root_table: spec.root_table,
            root_cols: spec.root_cols,
            root_values: typed_root,
            root_returning_cols: spec.root_returning_cols,
            steps: parsed_steps,
            returning: spec.returning,
            tag: spec.tag,
        },
    )))
}

pub(super) fn build_insert_subtype(spec: PyInsertSubtypeSpec<'_>) -> PyResult<PyCompiledQuery> {
    if spec.values.len() != spec.value_types.len() {
        return Err(PyValueError::new_err(
            "values and value_types length mismatch",
        ));
    }
    let mut typed_vals = Vec::with_capacity(spec.values.len());
    for (idx, (py_val, ty_obj)) in spec.values.iter().zip(spec.value_types.iter()).enumerate() {
        let ty = extract_pg_type(&ty_obj)?;
        let col = spec.columns.get(idx).map(String::as_str).unwrap_or("?");
        let v = py_to_value_ctx(&py_val, &ty, &spec.table, col, None)?;
        typed_vals.push(InsertValue::Param(v, ty));
    }
    Ok(PyCompiledQuery::from_compiled(compile_insert_subtype(
        &InsertSubtypeStmt {
            schema: spec.schema,
            table: spec.table,
            pk_name: spec.pk_name,
            columns: spec.columns,
            values: typed_vals,
            sub_returning_cols: spec.sub_returning_cols,
            ancestors: spec.ancestors,
            hydrate_table: spec.hydrate_table,
            returning: spec.returning,
            tag: spec.tag,
        },
    )))
}
