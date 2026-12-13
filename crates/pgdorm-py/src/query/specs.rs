//! `#[derive(FromPyObject)]` FFI specification structs for `RustCompiledQuery`.

use pgdorm_compiler::{LockMode, MergeReturningItem, OrderBy, ReturningItem, RowLock, RowLockWait};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::expr::PyExpr;
use crate::query::joins::{PyFromTableSpec, PyJoinSpec};
use crate::query::PyCompiledQuery;

pub(super) type PyColDefault = Option<(Vec<bool>, Option<String>)>;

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
    #[pyo3(default)]
    pub(super) table: Option<String>,
    #[pyo3(default)]
    pub(super) expr: Option<PyExpr>,
    #[pyo3(default)]
    pub(super) alias: Option<String>,
}

impl PyReturningSpec {
    /// `RETURNING col`, or `qualifier.col` once FROM / USING tables share the statement.
    pub(super) fn into_column_item(self) -> ReturningItem {
        match self.table {
            Some(q) => ReturningItem::Qualified(q, self.column),
            None => ReturningItem::Column(self.column),
        }
    }
}

#[derive(FromPyObject)]
pub(super) struct PyUnnestSpec<'py> {
    pub(super) alias: String,
    pub(super) columns: Vec<String>,
    pub(super) column_types: Bound<'py, PyList>,
    pub(super) column_arrays: Bound<'py, PyList>,
}

#[derive(FromPyObject)]
pub(super) struct PySelectSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<(Option<String>, String)>,
    pub(super) distinct: Option<Vec<PyExpr>>,
    pub(super) joins: Option<Vec<PyJoinSpec<'py>>>,
    pub(super) filter: Option<PyExpr>,
    pub(super) order_by: Option<Vec<PyOrderBySpec>>,
    pub(super) limit: Option<i64>,
    #[pyo3(default)]
    pub(super) offset: Option<i64>,
    pub(super) tag: Option<String>,
    pub(super) table_alias: Option<String>,
    pub(super) select_exprs: Option<Vec<(PyExpr, Option<String>)>>,
    pub(super) group_by: Option<Vec<PyGroupBySpec>>,
    pub(super) having: Option<PyExpr>,
    pub(super) qualify: Option<PyExpr>,
    pub(super) for_lock: Option<PyRowLockSpec>,
    pub(super) is_cte_ref: bool,
    #[pyo3(default)]
    pub(super) unnest_from: Option<PyUnnestSpec<'py>>,
}

#[derive(FromPyObject)]
pub(super) struct PyInsertSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) values: Vec<PyInsertValueSpec<'py>>,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) on_conflict: Option<PyOnConflictSpec<'py>>,
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyInsertManySpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) column_types: Bound<'py, PyList>,
    pub(super) column_arrays: Bound<'py, PyList>,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) tag: Option<String>,
    pub(super) column_defaults: Option<Vec<PyColDefault>>,
    pub(super) on_conflict: Option<PyOnConflictSpec<'py>>,
}

#[derive(FromPyObject)]
pub(super) struct PyUpdateSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) sets: Vec<PyUpdateSetSpec<'py>>,
    pub(super) from_tables: Option<Vec<PyFromTableSpec>>,
    pub(super) filter: Option<PyExpr>,
    pub(super) returning: Option<Vec<PyReturningSpec>>,
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeSpec<'py> {
    pub(super) target_schema: Option<String>,
    pub(super) target_table: String,
    pub(super) source: PyMergeSourceSpec<'py>,
    pub(super) on_pairs: Vec<(String, String)>,
    pub(super) clauses: Vec<PyMergeClauseSpec>,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) target_filter: Option<PyExpr>,
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyLateralJsonbSpec {
    pub(super) parent_schema: Option<String>,
    pub(super) parent_table: String,
    pub(super) parent_cols: Vec<String>,
    pub(super) parent_key: String,
    pub(super) child_schema: Option<String>,
    pub(super) child_table: String,
    pub(super) child_fk: String,
    pub(super) json_fields: Vec<(String, String)>,
    pub(super) alias: String,
    pub(super) child_order_by: Option<Vec<PyOrderBySpec>>,
    pub(super) parent_filter: Option<PyExpr>,
    pub(super) child_filter: Option<PyExpr>,
    pub(super) order_by: Option<Vec<PyOrderBySpec>>,
    pub(super) limit: Option<i64>,
    pub(super) tag: Option<String>,
    pub(super) use_json: bool,
}

#[derive(FromPyObject)]
pub(super) struct PyCtiInsertSpec<'py> {
    pub(super) root_schema: Option<String>,
    pub(super) root_table: String,
    pub(super) root_cols: Vec<String>,
    pub(super) root_values: Vec<PyInsertValueSpec<'py>>,
    pub(super) root_returning_cols: Vec<String>,
    pub(super) steps: Vec<PyCtiStepSpec<'py>>,
    pub(super) returning: Vec<(String, String)>,
    pub(super) tag: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyInsertSubtypeSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) pk_name: String,
    pub(super) columns: Vec<String>,
    pub(super) values: Bound<'py, PyList>,
    pub(super) value_types: Bound<'py, PyList>,
    pub(super) sub_returning_cols: Vec<String>,
    pub(super) ancestors: Vec<(Option<String>, String)>,
    pub(super) hydrate_table: bool,
    pub(super) returning: Vec<(String, String)>,
    pub(super) tag: Option<String>,
}

pub(super) fn parse_merge_returning(
    items: Vec<PyReturningSpec>,
) -> PyResult<Vec<MergeReturningItem>> {
    items
        .into_iter()
        .map(|r| match r.kind.as_str() {
            "merge_action" => Ok(MergeReturningItem::MergeAction),
            "col" => Ok(MergeReturningItem::TargetCol(r.column)),
            "old" => Ok(MergeReturningItem::Old(r.column)),
            "new" => Ok(MergeReturningItem::New(r.column)),
            "expr" => {
                let expr = r
                    .expr
                    .ok_or_else(|| PyValueError::new_err("returning expr missing inner expr"))?;
                Ok(MergeReturningItem::Expr {
                    expr: expr.inner,
                    alias: r.alias,
                })
            }
            other => Err(PyValueError::new_err(format!(
                "unknown merge returning kind: {other}"
            ))),
        })
        .collect()
}

#[derive(FromPyObject)]
pub(super) struct PyInsertFromSelectSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) columns: Vec<String>,
    pub(super) source: PyCompiledQuery,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) on_conflict: Option<PyOnConflictSpec<'py>>,
    pub(super) tag: Option<String>,
}

pub(super) fn parse_row_lock(lock: Option<PyRowLockSpec>) -> PyResult<Option<RowLock>> {
    let Some(lock) = lock else { return Ok(None) };
    let mode = LockMode::from_key(&lock.mode)
        .ok_or_else(|| PyValueError::new_err(format!("unknown row lock mode: {}", lock.mode)))?;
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

#[derive(FromPyObject)]
pub(super) struct PyInsertValueSpec<'py> {
    pub(super) kind: String,
    pub(super) value: Bound<'py, PyAny>,
    pub(super) pg_type: Option<Bound<'py, PyAny>>,
    pub(super) currval_schema: Option<String>,
    pub(super) currval_table: Option<String>,
    pub(super) currval_column: Option<String>,
    pub(super) slot_name: Option<String>,
    pub(super) expr: Option<PyExpr>,
}

#[derive(FromPyObject)]
pub(super) struct PyUpdateSetSpec<'py> {
    pub(super) column: String,
    pub(super) value: Bound<'py, PyAny>,
    pub(super) pg_type: Option<Bound<'py, PyAny>>,
    pub(super) expr: Option<PyExpr>,
}

#[derive(FromPyObject)]
pub(super) struct PyOnConflictSpec<'py> {
    pub(super) action: String,
    pub(super) target_columns: Vec<String>,
    pub(super) sets: Vec<PyUpdateSetSpec<'py>>,
    pub(super) where_expr: Option<PyExpr>,
    pub(super) lock: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeSourceSpec<'py> {
    pub(super) kind: String,
    pub(super) schema: Option<String>,
    pub(super) table: Option<String>,
    pub(super) is_temp: bool,
    pub(super) select_query: Option<PyCompiledQuery>,
    pub(super) columns: Vec<String>,
    pub(super) column_types: Vec<Bound<'py, PyAny>>,
    pub(super) column_arrays: Vec<Bound<'py, PyList>>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeAssignSpec {
    pub(super) target: String,
    pub(super) source_col: Option<String>,
    pub(super) expr: Option<PyExpr>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeClauseSpec {
    pub(super) kind: String,
    pub(super) action: String,
    pub(super) condition: Option<PyExpr>,
    pub(super) assignments: Vec<PyMergeAssignSpec>,
    pub(super) stamp_now_columns: Vec<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyCteSearchSpec {
    pub(super) order: String,
    pub(super) by_columns: Vec<String>,
    pub(super) set_column: String,
}

#[derive(FromPyObject)]
pub(super) struct PyCteCycleSpec {
    pub(super) columns: Vec<String>,
    pub(super) set_column: String,
    pub(super) using_column: String,
}

#[derive(FromPyObject)]
pub(super) struct PyCteDefSpec {
    pub(super) name: String,
    pub(super) columns: Vec<String>,
    pub(super) recursive: bool,
    pub(super) materialized: Option<bool>,
    pub(super) base: PyCompiledQuery,
    pub(super) recursive_step: Option<(bool, PyCompiledQuery)>,
    pub(super) search: Option<PyCteSearchSpec>,
    pub(super) cycle: Option<PyCteCycleSpec>,
}

#[derive(FromPyObject)]
pub(super) struct PyCtiColBindSpec<'py> {
    pub(super) name: String,
    pub(super) value: Bound<'py, PyAny>,
    pub(super) pg_type: Bound<'py, PyAny>,
}

#[derive(FromPyObject)]
pub(super) struct PyCtiStepSpec<'py> {
    pub(super) schema: Option<String>,
    pub(super) table: String,
    pub(super) pk_name: String,
    pub(super) disc_name: Option<String>,
    pub(super) extra_cols: Vec<PyCtiColBindSpec<'py>>,
    pub(super) returning_cols: Vec<String>,
}
