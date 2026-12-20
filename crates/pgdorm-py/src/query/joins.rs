//! Join, `FROM`/`USING` table, and `GROUP BY` FFI extraction helpers for `RustCompiledQuery`.

use pgdorm_compiler::{
    FromTable, GroupByItem, JoinClause, JoinCondition, JoinKind, JoinOrigin, QueryAst, UnnestTable,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::expr::PyExpr;
use crate::query::insert_select::parse_typed_column_arrays;
use crate::query::specs::{PyGroupBySpec, PyUnnestSpec};
use crate::query::PyCompiledQuery;

#[derive(FromPyObject)]
pub(super) struct PyFromTableSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) alias: Option<String>,
    pub(super) is_cte_ref: bool,
    #[pyo3(default)]
    pub(super) unnest: Option<PyUnnestSpec<'py>>,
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
    #[pyo3(default)]
    pub(super) origin: Option<String>,
}

pub(super) fn parse_unnest_table(spec: PyUnnestSpec<'_>) -> PyResult<UnnestTable> {
    let (column_types, column_arrays) = parse_typed_column_arrays(
        &spec.alias,
        &spec.columns,
        spec.column_types.iter(),
        spec.column_arrays.iter(),
    )?;
    Ok(UnnestTable {
        alias: spec.alias,
        columns: spec.columns,
        column_types,
        column_arrays,
    })
}

pub(super) fn parse_from_tables(
    tables: Option<Vec<PyFromTableSpec<'_>>>,
) -> PyResult<Vec<FromTable>> {
    tables
        .unwrap_or_default()
        .into_iter()
        .map(|t| {
            let unnest = t.unnest.map(parse_unnest_table).transpose()?;
            Ok(FromTable {
                schema: t.schema,
                table: t.table,
                alias: t.alias,
                is_cte_ref: t.is_cte_ref,
                unnest,
            })
        })
        .collect()
}

pub(super) fn parse_join_clauses(joins: Option<Vec<PyJoinSpec<'_>>>) -> PyResult<Vec<JoinClause>> {
    let mut clauses = Vec::new();
    for j in joins.unwrap_or_default() {
        let kind = JoinKind::from_key(&j.kind)
            .ok_or_else(|| PyValueError::new_err(format!("unknown join kind: {}", j.kind)))?;
        let lateral_subquery = match j.lateral_subquery {
            Some(q) => match q.ast.as_deref() {
                Some(ast @ (QueryAst::Select(_) | QueryAst::SetOp(_) | QueryAst::With(_))) => {
                    Some(Box::new(ast.clone()))
                }
                _ => {
                    return Err(PyValueError::new_err(
                        "LATERAL join requires a SELECT, set-op, or WITH subquery",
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
        let origin = j
            .origin
            .as_deref()
            .map(|o| {
                JoinOrigin::from_key(o)
                    .ok_or_else(|| PyValueError::new_err(format!("unknown join origin: {o}")))
            })
            .transpose()?;
        clauses.push(JoinClause {
            kind,
            schema: j.schema,
            table: j.table,
            alias: j.alias,
            condition,
            extra_filter: j.extra_filter.map(|e| e.inner),
            lateral_subquery,
            unnest,
            origin,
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
