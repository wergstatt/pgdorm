//! `#[derive(FromPyObject)]` FFI specification structs for `RustCompiledQuery`.

use pgdorm_compiler::{
    GroupByItem, JoinClause, JoinCondition, JoinKind, LockMode, OrderBy, RowLock, RowLockWait,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::expr::PyExpr;
use crate::query::PyCompiledQuery;

pub(super) type PyColDefault = Option<(Vec<bool>, Option<String>)>;
pub(super) type PyJoinSpec = (
    String,
    Option<String>,
    String,
    Option<String>,
    Option<Vec<String>>,
    Option<Vec<(String, String, String, String)>>,
    Option<PyExpr>,
);
pub(super) type PyMergeClause = (bool, String, Vec<(String, String)>);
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

/// Extracts directly from Python `OrderSpec` dataclass (zero intermediate tuple allocation).
#[derive(FromPyObject)]
pub(crate) struct PyOrderBySpec {
    pub(crate) table: Option<String>,
    pub(crate) column: String,
    pub(crate) descending: bool,
    pub(crate) nulls_first: bool,
    pub(crate) nulls_last: bool,
    pub(crate) expr: Option<PyExpr>,
}

impl From<PyOrderBySpec> for OrderBy {
    fn from(o: PyOrderBySpec) -> Self {
        Self {
            table: o.table,
            column: o.column,
            descending: o.descending,
            nulls_first: o.nulls_first,
            nulls_last: o.nulls_last,
            expr: o.expr.map(|e| e.inner),
        }
    }
}

/// Extracts directly from Python `GroupBySpec` dataclass.
#[derive(FromPyObject)]
pub(super) struct PyGroupBySpec {
    pub(super) kind: String,
    pub(super) sets: Vec<Vec<PyExpr>>,
}

/// Extracts directly from Python `RowLockSpec` dataclass.
#[derive(FromPyObject)]
pub(super) struct PyRowLockSpec {
    pub(super) mode: String,
    pub(super) of_tables: Vec<String>,
    pub(super) wait: String,
}

/// Extracts directly from Python `ReturningRefBase` (`ReturningRef` / `MergeReturningRef`).
#[derive(FromPyObject)]
pub(super) struct PyReturningSpec {
    pub(super) kind: String,
    pub(super) column: String,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PySelectSpec {
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    pub(super) table: String,
    #[pyo3(default)]
    pub(super) columns: Vec<(Option<String>, String)>,
    #[pyo3(default)]
    pub(super) distinct: Option<Vec<PyExpr>>,
    #[pyo3(default)]
    pub(super) joins: Option<Vec<PyJoinSpec>>,
    #[pyo3(default)]
    pub(super) filter: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) order_by: Option<Vec<PyOrderBySpec>>,
    #[pyo3(default)]
    pub(super) limit: Option<i64>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
    #[pyo3(default)]
    pub(super) table_alias: Option<String>,
    #[pyo3(default)]
    pub(super) select_exprs: Option<Vec<(PyExpr, Option<String>)>>,
    #[pyo3(default)]
    pub(super) group_by: Option<Vec<PyGroupBySpec>>,
    #[pyo3(default)]
    pub(super) having: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) qualify: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) for_lock: Option<PyRowLockSpec>,
    #[pyo3(default)]
    pub(super) is_cte_ref: bool,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyInsertSpec<'py> {
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) values: Bound<'py, PyList>,
    pub(super) value_types: Bound<'py, PyList>,
    #[pyo3(default)]
    pub(super) returning: Vec<PyReturningSpec>,
    #[pyo3(default)]
    pub(super) on_conflict: Option<Bound<'py, PyAny>>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyInsertManySpec<'py> {
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) column_types: Bound<'py, PyList>,
    pub(super) column_arrays: Bound<'py, PyList>,
    #[pyo3(default)]
    pub(super) returning: Vec<PyReturningSpec>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
    #[pyo3(default)]
    pub(super) column_defaults: Option<Vec<PyColDefault>>,
    #[pyo3(default)]
    pub(super) on_conflict: Option<Bound<'py, PyAny>>,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyUpdateSpec<'py> {
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) set_columns: Vec<String>,
    pub(super) set_values: Bound<'py, PyList>,
    pub(super) set_types: Bound<'py, PyList>,
    #[pyo3(default)]
    pub(super) filter: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) returning: Option<Vec<PyReturningSpec>>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyMergeSpec<'py> {
    #[pyo3(default)]
    pub(super) target_schema: Option<String>,
    pub(super) target_table: String,
    pub(super) source: Bound<'py, PyAny>,
    pub(super) on_pairs: Vec<(String, String)>,
    pub(super) clauses: Vec<PyMergeClause>,
    #[pyo3(default)]
    pub(super) returning: Vec<PyReturningSpec>,
    #[pyo3(default)]
    pub(super) target_filter: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyLateralJsonbSpec {
    #[pyo3(default)]
    pub(super) parent_schema: Option<String>,
    pub(super) parent_table: String,
    pub(super) parent_cols: Vec<String>,
    pub(super) parent_key: String,
    #[pyo3(default)]
    pub(super) child_schema: Option<String>,
    pub(super) child_table: String,
    pub(super) child_fk: String,
    pub(super) json_fields: Vec<(String, String)>,
    pub(super) alias: String,
    #[pyo3(default)]
    pub(super) child_order_by: Option<Vec<PyOrderBySpec>>,
    #[pyo3(default)]
    pub(super) parent_filter: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) child_filter: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) order_by: Option<Vec<PyOrderBySpec>>,
    #[pyo3(default)]
    pub(super) limit: Option<i64>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyCtiInsertSpec<'py> {
    #[pyo3(default)]
    pub(super) root_schema: Option<String>,
    pub(super) root_table: String,
    pub(super) root_cols: Vec<String>,
    pub(super) root_values: Bound<'py, PyList>,
    pub(super) root_types: Bound<'py, PyList>,
    pub(super) root_returning_cols: Vec<String>,
    pub(super) steps: Bound<'py, PyList>,
    #[pyo3(default)]
    pub(super) returning: Vec<(String, String)>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
#[pyo3(from_item_all)]
pub(super) struct PyInsertSubtypeSpec<'py> {
    #[pyo3(default)]
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) pk_name: String,
    pub(super) columns: Vec<String>,
    pub(super) values: Bound<'py, PyList>,
    pub(super) value_types: Bound<'py, PyList>,
    pub(super) sub_returning_cols: Vec<String>,
    pub(super) ancestors: Vec<(Option<String>, String)>,
    pub(super) hydrate_table: bool,
    #[pyo3(default)]
    pub(super) returning: Vec<(String, String)>,
    #[pyo3(default)]
    pub(super) tag: Option<String>,
}

pub(super) fn parse_join_clauses(joins: Option<Vec<PyJoinSpec>>) -> PyResult<Vec<JoinClause>> {
    let mut clauses = Vec::new();
    for (kind_str, schema, table, alias, using_cols, on_pairs, extra_filter) in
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
        clauses.push(JoinClause {
            kind,
            schema,
            table,
            alias,
            condition,
            extra_filter: extra_filter.map(|e| e.inner),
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
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown group_by kind: {other}"
                )))
            }
        }
    }
    Ok(items)
}

pub(super) fn parse_row_lock(lock: Option<PyRowLockSpec>) -> PyResult<Option<RowLock>> {
    let Some(lock) = lock else { return Ok(None) };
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
    Ok(Some(RowLock {
        mode,
        of_tables: lock.of_tables,
        wait,
    }))
}
