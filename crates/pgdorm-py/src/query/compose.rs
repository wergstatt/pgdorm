//! Composition query builders (MERGE, SetOp, CTEs) and trace recorder.

use pgdorm_compiler::{
    compile_merge, compile_set_op, compile_with_ctes, flatten_with_stmt, CteCycle, CteDef,
    CteMaterialized, CteSearch, Expr, FuncExpr, FuncName, LockMode, MergeAction, MergeClause,
    MergeMatchKind, MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction, OrderBy,
    QueryAst, ReturningItem, SearchOrder, SetOpKind, SetOpStmt, UpdateValue, WithStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::convert::{extract_pg_type, py_to_value_ctx};
use crate::query::insert_select::parse_typed_column_arrays;
use crate::query::specs::{
    parse_merge_returning, parse_returning_expr, wrap_returning_alias, PyMergeAssignSpec,
    PyMergeSpec, PyOrderBySpec, PyReturningSpec,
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
            "col" => r.into_column_item(),
            "old" => wrap_returning_alias(ReturningItem::Old(r.column), r.output_alias),
            "new" => wrap_returning_alias(ReturningItem::New(r.column), r.output_alias),
            "expr" => {
                let (expr, alias) = parse_returning_expr(r)?;
                Ok(ReturningItem::Expr { expr, alias })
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
    has_returning: bool,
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
    let parsed = OnConflict {
        target_columns: oc_spec.target_columns,
        action,
    };
    pgdorm_compiler::validate_on_conflict(&parsed, has_returning)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(Some(parsed))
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
        "cte" => Ok(MergeSource::Cte(
            src.table
                .filter(|t| !t.is_empty())
                .ok_or_else(|| PyValueError::new_err("MERGE USING cte requires CTE name"))?,
        )),
        "unnest" => {
            let (column_types, column_arrays) = parse_typed_column_arrays(
                target_table,
                &src.columns,
                src.column_types.into_iter(),
                src.column_arrays.into_iter().map(Bound::into_any),
            )?;
            let column_defaults = src.column_defaults.unwrap_or_default();
            if !column_defaults.is_empty() && column_defaults.len() != src.columns.len() {
                return Err(PyValueError::new_err(
                    "columns and column_defaults length mismatch",
                ));
            }
            Ok(MergeSource::Unnest {
                table: src.table,
                columns: src.columns,
                column_types,
                column_arrays,
                column_defaults,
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
    if spec.on_never && !spec.on_pairs.is_empty() {
        return Err(PyValueError::new_err(
            "MERGE cannot specify both `on_never=True` and non-empty `on_pairs`",
        ));
    }
    if !spec.on_never && spec.on_pairs.is_empty() {
        return Err(PyValueError::new_err(
            "MERGE requires non-empty `on_pairs` unless `on_never=True`",
        ));
    }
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
        on_never: spec.on_never,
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
    let stmt = flatten_with_stmt(WithStmt {
        ctes: parsed,
        main: main_ast,
        tag,
    });
    let inner = compile_with_ctes(&stmt);
    Ok(PyCompiledQuery::from_ast(
        inner,
        QueryAst::With(Box::new(stmt)),
    ))
}
