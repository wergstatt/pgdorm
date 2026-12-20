//! `#[derive(FromPyObject)]` FFI specification structs for `RustCompiledQuery`.

use pgdorm_compiler::{
    Expr, FromSource, LockMode, MergeReturningItem, OrderBy, ReturningItem, RowLock, RowLockWait,
};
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
    pub(super) output_alias: Option<String>,
}

pub(super) fn validate_returning_alias(alias: Option<String>) -> PyResult<Option<String>> {
    match alias {
        Some(a) if a.trim().is_empty() => {
            Err(PyValueError::new_err("returning alias must be non-empty"))
        }
        other => Ok(other),
    }
}

pub(super) fn wrap_returning_alias(
    item: ReturningItem,
    alias: Option<String>,
) -> PyResult<ReturningItem> {
    Ok(match validate_returning_alias(alias)? {
        Some(alias) => ReturningItem::Aliased {
            item: Box::new(item),
            alias,
        },
        None => item,
    })
}

fn wrap_merge_returning_alias(
    item: MergeReturningItem,
    alias: Option<String>,
) -> PyResult<MergeReturningItem> {
    Ok(match validate_returning_alias(alias)? {
        Some(alias) => MergeReturningItem::Aliased {
            item: Box::new(item),
            alias,
        },
        None => item,
    })
}

impl PyReturningSpec {
    /// `RETURNING col`, or `qualifier.col` once FROM / USING tables share the statement.
    pub(super) fn into_column_item(self) -> PyResult<ReturningItem> {
        let base = match self.table {
            Some(q) => ReturningItem::Qualified(q, self.column),
            None => ReturningItem::Column(self.column),
        };
        wrap_returning_alias(base, self.output_alias)
    }
}

#[derive(FromPyObject)]
pub(super) struct PyUnnestSpec<'py> {
    pub(super) alias: String,
    pub(super) columns: Vec<String>,
    pub(super) column_types: Bound<'py, PyList>,
    pub(super) column_arrays: Bound<'py, PyList>,
}

pub(super) struct PyFromFuncSpec {
    pub(super) func: PyExpr,
    pub(super) alias: String,
}

impl<'a, 'py> FromPyObject<'a, 'py> for PyFromFuncSpec {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        if let Ok((func, alias)) = obj.extract::<(PyExpr, String)>() {
            return Ok(Self { func, alias });
        }
        let func: PyExpr = obj.getattr("func")?.extract()?;
        let alias: String = obj.getattr("alias")?.extract()?;
        Ok(Self { func, alias })
    }
}

pub(super) fn parse_from_func(spec: Option<PyFromFuncSpec>) -> PyResult<Option<FromSource>> {
    let Some(spec) = spec else {
        return Ok(None);
    };
    if spec.alias.trim().is_empty() {
        return Err(PyValueError::new_err("from_func alias must be non-empty"));
    }
    match spec.func.inner {
        Expr::Func(func) => Ok(Some(FromSource::Function {
            func: *func,
            alias: spec.alias,
        })),
        _ => Err(PyValueError::new_err(
            "from_func requires a RustExpr.func(...) expression",
        )),
    }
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
    pub(super) for_lock: Option<PyRowLockSpec>,
    pub(super) is_cte_ref: bool,
    #[pyo3(default)]
    pub(super) unnest_from: Option<PyUnnestSpec<'py>>,
    #[pyo3(default)]
    pub(super) from_func: Option<PyFromFuncSpec>,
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
    pub(super) from_tables: Option<Vec<PyFromTableSpec<'py>>>,
    pub(super) filter: Option<PyExpr>,
    pub(super) returning: Option<Vec<PyReturningSpec>>,
    pub(super) tag: Option<String>,
    #[pyo3(default)]
    pub(super) origin: Option<String>,
}

#[derive(FromPyObject)]
pub(super) struct PyMergeSpec<'py> {
    pub(super) target_schema: Option<String>,
    pub(super) target_table: String,
    pub(super) source: PyMergeSourceSpec<'py>,
    pub(super) on_pairs: Vec<(String, String)>,
    #[pyo3(default)]
    pub(super) on_never: bool,
    pub(super) clauses: Vec<PyMergeClauseSpec>,
    pub(super) returning: Vec<PyReturningSpec>,
    pub(super) target_filter: Option<PyExpr>,
    pub(super) tag: Option<String>,
}

pub(super) fn parse_returning_expr(r: PyReturningSpec) -> PyResult<(Expr, Option<String>)> {
    let expr = r
        .expr
        .ok_or_else(|| PyValueError::new_err("returning expr missing inner expr"))?;
    Ok((expr.inner, validate_returning_alias(r.output_alias)?))
}

pub(super) fn parse_merge_returning(
    items: Vec<PyReturningSpec>,
) -> PyResult<Vec<MergeReturningItem>> {
    items
        .into_iter()
        .map(|r| match r.kind.as_str() {
            "merge_action" => {
                wrap_merge_returning_alias(MergeReturningItem::MergeAction, r.output_alias)
            }
            "col" => {
                wrap_merge_returning_alias(MergeReturningItem::TargetCol(r.column), r.output_alias)
            }
            "source_col" => {
                wrap_merge_returning_alias(MergeReturningItem::SourceCol(r.column), r.output_alias)
            }
            "old" => wrap_merge_returning_alias(MergeReturningItem::Old(r.column), r.output_alias),
            "new" => wrap_merge_returning_alias(MergeReturningItem::New(r.column), r.output_alias),
            "expr" => {
                let (expr, alias) = parse_returning_expr(r)?;
                Ok(MergeReturningItem::Expr { expr, alias })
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
    #[pyo3(default)]
    pub(super) column_defaults: Option<Vec<PyColDefault>>,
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
