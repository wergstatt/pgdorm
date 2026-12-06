//! Join, `FROM`/`USING` table, and `GROUP BY` FFI extraction helpers for `RustCompiledQuery`.

use pgdorm_compiler::{
    compile_delete, compile_update, DeleteStmt, FromTable, GroupByItem, JoinClause, JoinCondition,
    JoinKind, QueryAst, UnnestTable, UpdateStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::extract_pg_type;
use crate::convert::py_to_value_ctx;
use crate::expr::PyExpr;
use crate::query::compose::{parse_returning_items, parse_update_sets};
use crate::query::specs::{PyGroupBySpec, PyReturningSpec, PyUnnestSpec, PyUpdateSpec};
use crate::query::PyCompiledQuery;

#[derive(FromPyObject)]
pub(super) struct PyFromTableSpec {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) alias: Option<String>,
    pub(super) is_cte_ref: bool,
}

#[derive(FromPyObject)]
pub(super) struct PyJoinOnPairSpec {
    pub(super) left_table: String,
    pub(super) left_col: String,
    pub(super) right_table: String,
    pub(super) right_col: String,
}

#[derive(FromPyObject)]
pub(super) struct PyJoinSpec<'py> {
    pub(super) kind: String,
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) alias: Option<String>,
    pub(super) using_cols: Option<Vec<String>>,
    pub(super) on_pairs: Option<Vec<PyJoinOnPairSpec>>,
    pub(super) on_expr: Option<PyExpr>,
    pub(super) extra_filter: Option<PyExpr>,
    pub(super) lateral_subquery: Option<PyCompiledQuery>,
    #[pyo3(default)]
    pub(super) unnest: Option<PyUnnestSpec<'py>>,
}

pub(super) fn parse_unnest_table(spec: PyUnnestSpec<'_>) -> PyResult<UnnestTable> {
    if spec.columns.len() != spec.column_types.len()
        || spec.columns.len() != spec.column_arrays.len()
    {
        return Err(PyValueError::new_err(
            "unnest columns/types/arrays length mismatch",
        ));
    }
    let mut column_types = Vec::with_capacity(spec.columns.len());
    let mut column_arrays = Vec::with_capacity(spec.columns.len());
    for ((col, ty_obj), arr_obj) in spec
        .columns
        .iter()
        .zip(spec.column_types.iter())
        .zip(spec.column_arrays.iter())
    {
        let ty = extract_pg_type(&ty_obj)?;
        let arr_list: Bound<'_, PyList> = arr_obj.cast_into()?;
        let mut vals = Vec::with_capacity(arr_list.len());
        for (row_idx, item) in arr_list.iter().enumerate() {
            vals.push(py_to_value_ctx(
                &item,
                &ty,
                &spec.alias,
                col,
                Some(row_idx),
            )?);
        }
        column_types.push(ty);
        column_arrays.push(vals);
    }
    Ok(UnnestTable {
        alias: spec.alias,
        columns: spec.columns,
        column_types,
        column_arrays,
    })
}

fn parse_join_kind(kind_str: &str) -> PyResult<JoinKind> {
    match kind_str {
        "inner" => Ok(JoinKind::Inner),
        "left" => Ok(JoinKind::Left),
        "right" => Ok(JoinKind::Right),
        "full" => Ok(JoinKind::Full),
        "cross" => Ok(JoinKind::Cross),
        other => Err(PyValueError::new_err(format!("unknown join kind: {other}"))),
    }
}

pub(super) fn parse_from_tables(tables: Option<Vec<PyFromTableSpec>>) -> Vec<FromTable> {
    tables
        .unwrap_or_default()
        .into_iter()
        .map(|t| FromTable {
            schema: t.schema,
            table: t.table,
            alias: t.alias,
            is_cte_ref: t.is_cte_ref,
        })
        .collect()
}

pub(super) fn parse_join_clauses(joins: Option<Vec<PyJoinSpec<'_>>>) -> PyResult<Vec<JoinClause>> {
    let mut clauses = Vec::new();
    for j in joins.unwrap_or_default() {
        let kind = parse_join_kind(&j.kind)?;
        let lateral_subquery = match j.lateral_subquery {
            Some(q) => match q.ast {
                Some(ast @ (QueryAst::Select(_) | QueryAst::SetOp(_))) => Some(Box::new(ast)),
                _ => {
                    return Err(PyValueError::new_err(
                        "LATERAL join requires a SELECT or set-op subquery",
                    ))
                }
            },
            None => None,
        };
        let condition = if let Some(u) = j.using_cols {
            JoinCondition::Using(u)
        } else if let Some(on) = j.on_pairs {
            JoinCondition::On(
                on.into_iter()
                    .map(|p| (p.left_table, p.left_col, p.right_table, p.right_col))
                    .collect(),
            )
        } else if let Some(expr) = j.on_expr {
            JoinCondition::OnExpr(expr.inner)
        } else if matches!(kind, JoinKind::Cross) || lateral_subquery.is_some() {
            JoinCondition::None
        } else {
            return Err(PyValueError::new_err(
                "join requires using_cols, on_pairs, or on_expr",
            ));
        };
        let unnest = j.unnest.map(parse_unnest_table).transpose()?;
        clauses.push(JoinClause {
            kind,
            schema: j.schema,
            table: j.table,
            alias: j.alias,
            condition,
            extra_filter: j.extra_filter.map(|e| e.inner),
            lateral_subquery,
            unnest,
        });
    }
    Ok(clauses)
}

pub(super) fn parse_group_by(groups: Option<Vec<PyGroupBySpec>>) -> PyResult<Vec<GroupByItem>> {
    let mut items = Vec::new();
    for g in groups.unwrap_or_default() {
        match g.kind.as_str() {
            "expr" => items.extend(
                g.sets
                    .into_iter()
                    .flatten()
                    .map(|e| GroupByItem::Expr(e.inner)),
            ),
            "rollup" => items.push(GroupByItem::Rollup(
                g.sets.into_iter().flatten().map(|e| e.inner).collect(),
            )),
            "cube" => items.push(GroupByItem::Cube(
                g.sets.into_iter().flatten().map(|e| e.inner).collect(),
            )),
            "grouping_sets" => items.push(GroupByItem::GroupingSets(
                g.sets
                    .into_iter()
                    .map(|s| s.into_iter().map(|e| e.inner).collect())
                    .collect(),
            )),
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown group_by kind: {other}"
                )))
            }
        }
    }
    Ok(items)
}

pub(super) fn build_update(spec: PyUpdateSpec<'_>) -> PyResult<PyCompiledQuery> {
    let sets = parse_update_sets(&spec.table, spec.sets)?;
    let stmt = UpdateStmt {
        schema: spec.schema,
        table: spec.table,
        sets,
        from: parse_from_tables(spec.from_tables),
        filter: spec.filter.map(|e| e.inner),
        returning: parse_returning_items(spec.returning.unwrap_or_default())?,
        tag: spec.tag,
    };
    Ok(PyCompiledQuery {
        inner: compile_update(&stmt),
        ast: Some(QueryAst::Update(Box::new(stmt))),
    })
}

pub(super) fn build_delete(
    schema: Option<String>,
    table: String,
    filter: Option<PyExpr>,
    returning: Option<Vec<PyReturningSpec>>,
    tag: Option<String>,
    using_tables: Option<Vec<PyFromTableSpec>>,
) -> PyResult<PyCompiledQuery> {
    let stmt = DeleteStmt {
        schema,
        table,
        using: parse_from_tables(using_tables),
        filter: filter.map(|e| e.inner),
        returning: parse_returning_items(returning.unwrap_or_default())?,
        tag,
    };
    Ok(PyCompiledQuery {
        inner: compile_delete(&stmt),
        ast: Some(QueryAst::Delete(Box::new(stmt))),
    })
}
