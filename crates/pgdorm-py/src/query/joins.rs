//! Join, `FROM`/`USING` table, and `GROUP BY` FFI extraction helpers for `RustCompiledQuery`.

use pgdorm_compiler::{
    compile_delete, compile_update, DeleteStmt, FromTable, GroupByItem, JoinClause, JoinCondition,
    JoinKind, QueryAst, UpdateStmt,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::expr::PyExpr;
use crate::query::compose::{parse_returning_items, parse_update_sets};
use crate::query::specs::{PyGroupBySpec, PyReturningSpec, PyUpdateSpec};
use crate::query::PyCompiledQuery;

pub(super) type PyFromTableSpec = (Option<String>, String, Option<String>, bool);

pub(super) type PyJoinTupleSpec = (
    String,
    Option<String>,
    String,
    Option<String>,
    Option<Vec<String>>,
    Option<Vec<(String, String, String, String)>>,
    Option<PyExpr>,
);

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyRichJoinSpec {
    pub(super) kind: String,
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    #[pyo3(default)]
    pub(super) table: String,
    #[pyo3(default)]
    pub(super) alias: Option<String>,
    #[pyo3(default)]
    pub(super) using_cols: Option<Vec<String>>,
    #[pyo3(default)]
    pub(super) on_pairs: Option<Vec<(String, String, String, String)>>,
    #[pyo3(default)]
    pub(super) on_expr: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) extra_filter: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) lateral_subquery: Option<PyCompiledQuery>,
}

#[allow(clippy::large_enum_variant)]
#[derive(FromPyObject)]
pub(super) enum PyJoinItem {
    Tuple(PyJoinTupleSpec),
    Rich(PyRichJoinSpec),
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
        .map(|(schema, table, alias, is_cte_ref)| FromTable {
            schema,
            table,
            alias,
            is_cte_ref,
        })
        .collect()
}

pub(super) fn parse_join_clauses(joins: Option<Vec<PyJoinItem>>) -> PyResult<Vec<JoinClause>> {
    let mut clauses = Vec::new();
    for item in joins.unwrap_or_default() {
        let clause = match item {
            PyJoinItem::Tuple((
                kind_str,
                schema,
                table,
                alias,
                using_cols,
                on_pairs,
                extra_filter,
            )) => {
                let kind = parse_join_kind(&kind_str)?;
                let condition = if let Some(u) = using_cols {
                    JoinCondition::Using(u)
                } else if let Some(on) = on_pairs {
                    JoinCondition::On(on)
                } else if matches!(kind, JoinKind::Cross) {
                    JoinCondition::None
                } else {
                    return Err(PyValueError::new_err(
                        "join requires using_cols or on_pairs",
                    ));
                };
                JoinClause {
                    kind,
                    schema,
                    table,
                    alias,
                    condition,
                    extra_filter: extra_filter.map(|e| e.inner),
                    lateral_subquery: None,
                }
            }
            PyJoinItem::Rich(r) => {
                let kind = parse_join_kind(&r.kind)?;
                let lateral_subquery = match r.lateral_subquery {
                    Some(q) => match q.ast {
                        Some(QueryAst::Select(sel)) => Some(sel),
                        _ => {
                            return Err(PyValueError::new_err(
                                "LATERAL join requires a SELECT subquery",
                            ))
                        }
                    },
                    None => None,
                };
                let condition = if let Some(u) = r.using_cols {
                    JoinCondition::Using(u)
                } else if let Some(on) = r.on_pairs {
                    JoinCondition::On(on)
                } else if let Some(expr) = r.on_expr {
                    JoinCondition::OnExpr(expr.inner)
                } else if matches!(kind, JoinKind::Cross) || lateral_subquery.is_some() {
                    JoinCondition::None
                } else {
                    return Err(PyValueError::new_err(
                        "join requires using_cols, on_pairs, or on_expr",
                    ));
                };
                JoinClause {
                    kind,
                    schema: r.schema,
                    table: r.table,
                    alias: r.alias,
                    condition,
                    extra_filter: r.extra_filter.map(|e| e.inner),
                    lateral_subquery,
                }
            }
        };
        clauses.push(clause);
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
    let stmt = UpdateStmt {
        schema: spec.schema,
        table: spec.table,
        sets: parse_update_sets(spec.set_columns, &spec.set_values, &spec.set_types)?,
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
