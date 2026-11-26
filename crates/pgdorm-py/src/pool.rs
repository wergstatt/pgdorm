//! PyO3 async Pool, compiled query handles, pipelining, EXPLAIN, WireObserver, and Mermaid ERD.

use std::sync::Arc;

use pgdorm_compiler::{
    compile_create_table, compile_delete, compile_insert, compile_insert_many, compile_merge,
    compile_raw, compile_select, compile_update, BinOp, CompiledQuery, DeleteStmt, Expr,
    InsertManyStmt, InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind, LockMode,
    MergeAction, MergeClause, MergeReturningItem, MergeStmt, OnConflict, OnConflictAction, OrderBy,
    ReturningItem, SelectColumn, SelectStmt, UpdateStmt,
};
use pgdorm_ir::{
    to_svg_erd, CheckConstraint, ColumnDef, ForeignKeyDef, GeneratedCol, IndexDef, PartitionSpec,
    PartitionStrategy, ReferentialAction, TableDef, TempMode, TemporalConstraint, Value,
};
use pgdorm_wire::{IsolationLevel, PgConfig, PgPool, PgTx, TraceRecorder, TxOptions, WireError};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use tokio::sync::Mutex as AsyncMutex;

use crate::convert::{parse_pg_type, py_to_value, value_to_py};

pyo3::create_exception!(_pgdorm, SubtransactionLimitError, PyRuntimeError);
pyo3::create_exception!(_pgdorm, RetryablePgError, PyRuntimeError);

pub fn wire_err_to_py(err: WireError) -> PyErr {
    match &err {
        WireError::SubtransactionLimit { .. } => SubtransactionLimitError::new_err(err.to_string()),
        _ if err.is_retryable() => RetryablePgError::new_err(err.to_string()),
        _ => PyRuntimeError::new_err(err.to_string()),
    }
}

/// Rust-owned expression handle wrapped by Python's `Expr` DSL.
#[pyclass(name = "RustExpr", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyExpr {
    pub inner: Expr,
}

#[pymethods]
impl PyExpr {
    #[staticmethod]
    #[pyo3(signature = (name, table=None))]
    fn column(name: String, table: Option<String>) -> Self {
        Self {
            inner: Expr::Column { table, name },
        }
    }

    #[staticmethod]
    fn param(value: &Bound<'_, PyAny>, pg_type: &str) -> PyResult<Self> {
        let ty = parse_pg_type(pg_type)?;
        let val = py_to_value(value, &ty)?;
        Ok(Self {
            inner: Expr::Param {
                value: val,
                pg_type: ty,
            },
        })
    }

    #[staticmethod]
    fn binary(left: &PyExpr, op: &str, right: &PyExpr) -> PyResult<Self> {
        let bin_op = match op {
            "=" => BinOp::Eq,
            "<>" => BinOp::Ne,
            "<" => BinOp::Lt,
            "<=" => BinOp::Le,
            ">" => BinOp::Gt,
            ">=" => BinOp::Ge,
            "AND" => BinOp::And,
            "OR" => BinOp::Or,
            "&&" => BinOp::Overlaps,
            "@>" => BinOp::Contains,
            other => return Err(PyValueError::new_err(format!("unknown BinOp: {other}"))),
        };
        Ok(Self {
            inner: Expr::Binary {
                left: Box::new(left.inner.clone()),
                op: bin_op,
                right: Box::new(right.inner.clone()),
            },
        })
    }

    #[staticmethod]
    fn eq_any(expr: &PyExpr, values: &Bound<'_, PyList>, elem_type: &str) -> PyResult<Self> {
        let ty = parse_pg_type(elem_type)?;
        let mut vals = Vec::with_capacity(values.len());
        for item in values.iter() {
            vals.push(py_to_value(&item, &ty)?);
        }
        Ok(Self {
            inner: Expr::EqAny {
                expr: Box::new(expr.inner.clone()),
                elem_type: ty,
                values: vals,
            },
        })
    }

    #[staticmethod]
    fn is_null(inner: &PyExpr) -> Self {
        Self {
            inner: Expr::IsNull(Box::new(inner.inner.clone())),
        }
    }

    #[staticmethod]
    fn is_not_null(inner: &PyExpr) -> Self {
        Self {
            inner: Expr::IsNotNull(Box::new(inner.inner.clone())),
        }
    }

    #[staticmethod]
    fn not_(inner: &PyExpr) -> Self {
        Self {
            inner: Expr::Not(Box::new(inner.inner.clone())),
        }
    }
}

/// Immutable compiled PostgreSQL statement handle (canonical SQL + binary binds + ShapeHash).
#[pyclass(name = "RustCompiledQuery", frozen, from_py_object)]
#[derive(Clone)]
pub struct PyCompiledQuery {
    pub inner: CompiledQuery,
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

fn parse_on_conflict(
    oc: Option<(String, Vec<String>, Option<String>)>,
) -> PyResult<Option<OnConflict>> {
    let Some((action_str, target_columns, lock_str)) = oc else {
        return Ok(None);
    };
    let action = match action_str.as_str() {
        "do_nothing" => OnConflictAction::DoNothing,
        "do_select" => {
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

type PyMergeClause = (bool, String, Vec<(String, String)>);
type PyOrderBySpec = (Option<String>, String, bool, bool);
type PyJoinSpec = (
    String,
    Option<String>,
    String,
    Option<Vec<String>>,
    Option<Vec<(String, String, String, String)>>,
);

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

    #[staticmethod]
    #[pyo3(signature = (schema, table, columns, joins=None, filter=None, order_by=None, limit=None, tag=None))]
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
    ) -> PyResult<Self> {
        let cols = columns
            .into_iter()
            .map(|(t, name)| SelectColumn { table: t, name })
            .collect();
        let mut join_clauses = Vec::new();
        for (kind_str, j_schema, j_table, using_cols, on_pairs) in joins.unwrap_or_default() {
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
                condition,
            });
        }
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
        Ok(Self {
            inner: compile_select(&SelectStmt {
                schema,
                table,
                columns: cols,
                joins: join_clauses,
                filter: filter.map(|e| e.inner),
                order_by: order_specs,
                limit,
                tag,
            }),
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
        value_types: Vec<String>,
        returning: Vec<(String, String)>,
        on_conflict: Option<(String, Vec<String>, Option<String>)>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        if values.len() != value_types.len() {
            return Err(PyValueError::new_err(
                "values and value_types length mismatch",
            ));
        }
        let mut typed_vals = Vec::with_capacity(values.len());
        for (py_val, ty_str) in values.iter().zip(value_types.iter()) {
            if ty_str == "__sql__" {
                let raw_sql: String = py_val.extract()?;
                typed_vals.push(InsertValue::SqlExpr(raw_sql));
            } else {
                let ty = parse_pg_type(ty_str)?;
                let v = py_to_value(&py_val, &ty)?;
                typed_vals.push(InsertValue::Param(v, ty));
            }
        }
        Ok(Self {
            inner: compile_insert(&InsertStmt {
                schema,
                table,
                columns,
                values: typed_vals,
                on_conflict: parse_on_conflict(on_conflict)?,
                returning: parse_returning_items(returning)?,
                tag,
            }),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, columns, column_types, column_arrays, returning, tag=None))]
    fn compile_insert_many(
        schema: Option<String>,
        table: String,
        columns: Vec<String>,
        column_types: Vec<String>,
        column_arrays: &Bound<'_, PyList>,
        returning: Vec<(String, String)>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        if columns.len() != column_types.len() || columns.len() != column_arrays.len() {
            return Err(PyValueError::new_err(
                "columns, column_types, and column_arrays length mismatch",
            ));
        }
        let mut parsed_types = Vec::with_capacity(column_types.len());
        let mut parsed_arrays: Vec<Vec<Value>> = Vec::with_capacity(column_arrays.len());
        for (ty_str, py_col) in column_types.iter().zip(column_arrays.iter()) {
            let ty = parse_pg_type(ty_str)?;
            let py_list = py_col.cast::<PyList>()?;
            let mut vals = Vec::with_capacity(py_list.len());
            for item in py_list.iter() {
                vals.push(py_to_value(&item, &ty)?);
            }
            parsed_types.push(ty);
            parsed_arrays.push(vals);
        }
        Ok(Self {
            inner: compile_insert_many(&InsertManyStmt {
                schema,
                table,
                columns,
                column_types: parsed_types,
                column_arrays: parsed_arrays,
                returning: parse_returning_items(returning)?,
                tag,
            }),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (schema, table, set_columns, set_values, set_types, filter=None, returning=None, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_update(
        schema: Option<String>,
        table: String,
        set_columns: Vec<String>,
        set_values: &Bound<'_, PyList>,
        set_types: Vec<String>,
        filter: Option<PyExpr>,
        returning: Option<Vec<(String, String)>>,
        tag: Option<String>,
    ) -> PyResult<Self> {
        if set_columns.len() != set_values.len() || set_columns.len() != set_types.len() {
            return Err(PyValueError::new_err("SET columns/values/types mismatch"));
        }
        let mut sets = Vec::with_capacity(set_columns.len());
        for ((col, py_val), ty_str) in set_columns
            .into_iter()
            .zip(set_values.iter())
            .zip(set_types.iter())
        {
            let ty = parse_pg_type(ty_str)?;
            let v = py_to_value(&py_val, &ty)?;
            sets.push((col, v, ty));
        }
        Ok(Self {
            inner: compile_update(&UpdateStmt {
                schema,
                table,
                sets,
                filter: filter.map(|e| e.inner),
                returning: parse_returning_items(returning.unwrap_or_default())?,
                tag,
            }),
        })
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
        Ok(Self {
            inner: compile_delete(&DeleteStmt {
                schema,
                table,
                filter: filter.map(|e| e.inner),
                returning: parse_returning_items(returning.unwrap_or_default())?,
                tag,
            }),
        })
    }

    #[staticmethod]
    #[pyo3(signature = (sql, values, value_types, cache_prepared=true, temp_init_key=None))]
    fn compile_raw(
        sql: String,
        values: &Bound<'_, PyList>,
        value_types: Vec<String>,
        cache_prepared: bool,
        temp_init_key: Option<String>,
    ) -> PyResult<Self> {
        if values.len() != value_types.len() {
            return Err(PyValueError::new_err(
                "values and value_types length mismatch",
            ));
        }
        let mut params = Vec::with_capacity(values.len());
        let mut param_types = Vec::with_capacity(value_types.len());
        for (py_val, ty_str) in values.iter().zip(value_types.iter()) {
            let ty = parse_pg_type(ty_str)?;
            params.push(py_to_value(&py_val, &ty)?);
            param_types.push(ty);
        }
        let mut inner = compile_raw(sql, params, param_types, cache_prepared);
        inner.temp_init_key = temp_init_key;
        Ok(Self { inner })
    }

    #[staticmethod]
    #[pyo3(signature = (table_spec, temp_init_key=None))]
    fn compile_temp_ddl(
        table_spec: &Bound<'_, PyDict>,
        temp_init_key: Option<String>,
    ) -> PyResult<Vec<Self>> {
        let table = parse_table_def(table_spec)?;
        let stmts = compile_create_table(&table, None);
        Ok(stmts
            .into_iter()
            .map(|sql| {
                let mut inner = compile_raw(sql, Vec::new(), Vec::new(), false);
                inner.temp_init_key = temp_init_key.clone();
                Self { inner }
            })
            .collect())
    }

    #[staticmethod]
    #[pyo3(signature = (target_schema, target_table, source_schema, source_table, source_is_temp, on_pairs, clauses, returning, tag=None))]
    #[allow(clippy::too_many_arguments)]
    fn compile_merge(
        target_schema: Option<String>,
        target_table: String,
        source_schema: Option<String>,
        source_table: String,
        source_is_temp: bool,
        on_pairs: Vec<(String, String)>,
        clauses: Vec<PyMergeClause>,
        returning: Vec<(String, String)>,
        tag: Option<String>,
    ) -> PyResult<Self> {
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

        Ok(Self {
            inner: compile_merge(&MergeStmt {
                target_schema,
                target_table,
                source_schema,
                source_table,
                source_is_temp,
                on: on_pairs,
                clauses: parsed_clauses,
                returning: parsed_ret,
                tag,
            }),
        })
    }
}

/// Rust-backed trace collector recording exact PG wire flush events (RTTs).
#[pyclass(name = "RustTraceRecorder", from_py_object)]
#[derive(Clone)]
pub struct PyTraceRecorder {
    pub inner: TraceRecorder,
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
        for ev in events {
            let d = PyDict::new(py);
            d.set_item("wave_index", ev.wave_index)?;
            d.set_item("sync_count", ev.sync_count)?;
            d.set_item("bytes_sent", ev.bytes_sent)?;
            d.set_item("bytes_recv", ev.bytes_recv)?;
            d.set_item("wall_us", ev.wall_us)?;
            let stmts = PyList::empty(py);
            for st in ev.statements {
                let sd = PyDict::new(py);
                sd.set_item("sql", st.sql)?;
                sd.set_item("shape_hash", st.shape_hash)?;
                sd.set_item("prepared_hit", st.prepared_hit)?;
                sd.set_item("rows", st.rows)?;
                sd.set_item("rows_affected", st.rows_affected)?;
                stmts.append(sd)?;
            }
            d.set_item("statements", stmts)?;
            py_events.append(d)?;
        }
        Ok(py_events.into_any().unbind())
    }

    fn clear(&self) {
        self.inner.clear();
    }
}

/// Generate a crisp SVG ERD from a list of Python table spec dicts.
#[pyfunction]
pub fn render_svg_erd(table_specs: &Bound<'_, PyList>) -> PyResult<String> {
    let mut defs = Vec::with_capacity(table_specs.len());
    for item in table_specs.iter() {
        let d = item.cast::<PyDict>()?;
        defs.push(parse_table_def(d)?);
    }
    Ok(to_svg_erd(&defs))
}

/// Parse a Python table specification dict into a Rust `TableDef`.
pub fn parse_table_def(spec: &Bound<'_, PyDict>) -> PyResult<TableDef> {
    let schema: Option<String> = spec.get_item("schema")?.and_then(|v| v.extract().ok());
    let name: String = spec
        .get_item("name")?
        .ok_or_else(|| PyValueError::new_err("table spec missing 'name'"))?
        .extract()?;

    let mut columns = Vec::new();
    let py_cols = spec
        .get_item("columns")?
        .ok_or_else(|| PyValueError::new_err("table spec missing 'columns'"))?;
    for item in py_cols.cast::<PyList>()?.iter() {
        let d = item.cast::<PyDict>()?;
        let pg_type_str: String = d.get_item("pg_type")?.unwrap().extract()?;
        let generated = match d.get_item("generated")? {
            Some(g) if !g.is_none() => {
                let gd = g.cast::<PyDict>()?;
                Some(GeneratedCol {
                    expr_sql: gd.get_item("expr_sql")?.unwrap().extract()?,
                    stored: gd.get_item("stored")?.unwrap().extract()?,
                })
            }
            _ => None,
        };
        columns.push(ColumnDef {
            name: d.get_item("name")?.unwrap().extract()?,
            pg_type: parse_pg_type(&pg_type_str)?,
            nullable: d.get_item("nullable")?.unwrap().extract()?,
            primary_key: d.get_item("primary_key")?.unwrap().extract()?,
            unique: d.get_item("unique")?.unwrap().extract()?,
            identity: d.get_item("identity")?.unwrap().extract()?,
            default_sql: d.get_item("default_sql")?.and_then(|v| v.extract().ok()),
            generated,
        });
    }

    let mut foreign_keys = Vec::new();
    if let Some(py_fks) = spec.get_item("foreign_keys")? {
        for item in py_fks.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            let on_delete_str: Option<String> =
                d.get_item("on_delete")?.and_then(|v| v.extract().ok());
            let on_delete_cols: Vec<String> = d
                .get_item("on_delete_columns")?
                .and_then(|v| v.extract().ok())
                .unwrap_or_default();
            let on_delete = match on_delete_str.as_deref() {
                None => None,
                Some("no_action") => Some(ReferentialAction::NoAction),
                Some("restrict") => Some(ReferentialAction::Restrict),
                Some("cascade") => Some(ReferentialAction::Cascade),
                Some("set_null") => Some(ReferentialAction::SetNull(on_delete_cols)),
                Some(other) => {
                    return Err(PyValueError::new_err(format!("unknown on_delete: {other}")))
                }
            };
            foreign_keys.push(ForeignKeyDef {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                columns: d.get_item("columns")?.unwrap().extract()?,
                ref_schema: d.get_item("ref_schema")?.and_then(|v| v.extract().ok()),
                ref_table: d.get_item("ref_table")?.unwrap().extract()?,
                ref_columns: d.get_item("ref_columns")?.unwrap().extract()?,
                on_delete,
                auto_index: d
                    .get_item("auto_index")?
                    .map(|v| v.extract())
                    .transpose()?
                    .unwrap_or(true),
            });
        }
    }

    let mut indexes = Vec::new();
    if let Some(py_idxs) = spec.get_item("indexes")? {
        for item in py_idxs.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            indexes.push(IndexDef {
                name: d.get_item("name")?.unwrap().extract()?,
                columns: d.get_item("columns")?.unwrap().extract()?,
                unique: d
                    .get_item("unique")?
                    .map(|v| v.extract())
                    .transpose()?
                    .unwrap_or(false),
                where_sql: d.get_item("where_sql")?.and_then(|v| v.extract().ok()),
            });
        }
    }

    let mut temporal_constraints = Vec::new();
    if let Some(py_tcs) = spec.get_item("temporal_constraints")? {
        for item in py_tcs.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            temporal_constraints.push(TemporalConstraint {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                columns: d.get_item("columns")?.unwrap().extract()?,
                range_column: d.get_item("range_column")?.unwrap().extract()?,
                is_primary_key: d.get_item("is_primary_key")?.unwrap().extract()?,
            });
        }
    }

    let mut checks = Vec::new();
    if let Some(py_chks) = spec.get_item("checks")? {
        for item in py_chks.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            checks.push(CheckConstraint {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                expr_sql: d.get_item("expr_sql")?.unwrap().extract()?,
            });
        }
    }

    let partition_by = match spec.get_item("partition_by")? {
        Some(p) if !p.is_none() => {
            let pd = p.cast::<PyDict>()?;
            let strat_str: String = pd.get_item("strategy")?.unwrap().extract()?;
            let strategy = match strat_str.as_str() {
                "range" => PartitionStrategy::Range,
                "list" => PartitionStrategy::List,
                "hash" => PartitionStrategy::Hash,
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown partition strategy: {other}"
                    )))
                }
            };
            let columns: Vec<String> = pd.get_item("columns")?.unwrap().extract()?;
            Some(PartitionSpec { strategy, columns })
        }
        _ => None,
    };

    let temp_mode_str: Option<String> = spec.get_item("temp_mode")?.and_then(|v| v.extract().ok());
    let temp_mode = match temp_mode_str.as_deref() {
        None => None,
        Some("delete_rows") => Some(TempMode::DeleteRows),
        Some("drop") => Some(TempMode::Drop),
        Some(other) => return Err(PyValueError::new_err(format!("unknown temp_mode: {other}"))),
    };

    Ok(TableDef {
        schema,
        name,
        columns,
        foreign_keys,
        indexes,
        temporal_constraints,
        checks,
        partition_by,
        temp_mode,
    })
}

#[pyclass(name = "RustPool")]
pub struct PyPool {
    inner: PgPool,
}

#[pymethods]
impl PyPool {
    #[staticmethod]
    #[pyo3(signature = (dsn, max_size=8, search_path=None))]
    fn connect<'py>(
        py: Python<'py>,
        dsn: String,
        max_size: usize,
        search_path: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let cfg = PgConfig::from_dsn(&dsn, search_path).map_err(wire_err_to_py)?;
            let pool = PgPool::connect(cfg, max_size)
                .await
                .map_err(wire_err_to_py)?;
            Ok(PyPool { inner: pool })
        })
    }

    #[getter]
    fn server_version_num(&self) -> u32 {
        self.inner.capabilities().server_version_num()
    }

    #[getter]
    fn is_pg19(&self) -> bool {
        self.inner.capabilities().is_pg19_or_newer()
    }

    fn close(&self) {
        self.inner.close();
    }

    #[pyo3(signature = (recorder=None))]
    fn set_observer(&self, recorder: Option<PyTraceRecorder>) -> Option<PyTraceRecorder> {
        self.inner
            .set_observer(recorder.map(|r| r.inner))
            .map(|inner| PyTraceRecorder { inner })
    }

    #[pyo3(signature = (table_spec, schema_override=None))]
    fn create_table<'py>(
        &self,
        py: Python<'py>,
        table_spec: &Bound<'py, PyDict>,
        schema_override: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let table = parse_table_def(table_spec)?;
        let stmts = compile_create_table(&table, schema_override.as_deref());
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            for sql in &stmts {
                pool.execute_simple(sql).await.map_err(wire_err_to_py)?;
            }
            Ok(stmts)
        })
    }

    fn execute_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.execute_simple(&sql).await.map_err(wire_err_to_py)?;
            Ok(())
        })
    }

    fn execute_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res)
        })
    }

    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let compiled: Vec<CompiledQuery> = queries.into_iter().map(|q| q.inner).collect();
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let results = pool
                .query_pipeline(&compiled)
                .await
                .map_err(wire_err_to_py)?;
            Python::attach(|py| {
                let out = PyList::empty(py);
                for res in results {
                    out.append(hydrate_query_result_with_py(py, res)?)?;
                }
                Ok(out.into_any().unbind())
            })
        })
    }

    #[pyo3(signature = (query, disable_seqscan=true, analyze=false, buffers=false))]
    fn explain_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            pool.explain_compiled(&query.inner, disable_seqscan, analyze, buffers)
                .await
                .map_err(wire_err_to_py)
        })
    }

    fn query_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let res = pool.query_raw(&sql).await.map_err(wire_err_to_py)?;
            hydrate_query_result(res)
        })
    }

    #[pyo3(signature = (isolation=None, read_only=false, deferrable=false, local_settings=None, max_savepoints=64))]
    fn begin<'py>(
        &self,
        py: Python<'py>,
        isolation: Option<String>,
        read_only: bool,
        deferrable: bool,
        local_settings: Option<Vec<(String, String)>>,
        max_savepoints: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let iso = match isolation.as_deref() {
            None => None,
            Some("read_committed") => Some(IsolationLevel::ReadCommitted),
            Some("repeatable_read") => Some(IsolationLevel::RepeatableRead),
            Some("serializable") => Some(IsolationLevel::Serializable),
            Some(other) => {
                return Err(PyValueError::new_err(format!(
                    "unknown isolation level: {other}"
                )))
            }
        };
        let opts = TxOptions {
            isolation: iso,
            read_only,
            deferrable,
            local_settings: local_settings.unwrap_or_default(),
            max_savepoints,
        };
        let pool = self.inner.clone();
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let tx = pool.begin(opts).await.map_err(wire_err_to_py)?;
            Ok(PyTx {
                inner: Arc::new(AsyncMutex::new(tx)),
            })
        })
    }
}

/// Pinned PostgreSQL transaction handle supporting 0-RTT pipelining and guarded savepoints.
#[pyclass(name = "RustTx")]
pub struct PyTx {
    inner: Arc<AsyncMutex<PgTx>>,
}

#[pymethods]
impl PyTx {
    fn execute_compiled<'py>(
        &self,
        py: Python<'py>,
        query: PyCompiledQuery,
    ) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let res = guard
                .query_compiled(&query.inner)
                .await
                .map_err(wire_err_to_py)?;
            hydrate_query_result(res)
        })
    }

    #[pyo3(signature = (queries, commit=false))]
    fn execute_pipeline<'py>(
        &self,
        py: Python<'py>,
        queries: Vec<PyCompiledQuery>,
        commit: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let compiled: Vec<CompiledQuery> = queries.into_iter().map(|q| q.inner).collect();
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let results = guard
                .query_pipeline(&compiled, commit)
                .await
                .map_err(wire_err_to_py)?;
            Python::attach(|py| {
                let out = PyList::empty(py);
                for res in results {
                    out.append(hydrate_query_result_with_py(py, res)?)?;
                }
                Ok(out.into_any().unbind())
            })
        })
    }

    fn query_raw<'py>(&self, py: Python<'py>, sql: String) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            let res = guard.query_raw(&sql).await.map_err(wire_err_to_py)?;
            hydrate_query_result(res)
        })
    }

    fn savepoint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.savepoint().await.map_err(wire_err_to_py)
        })
    }

    fn release_savepoint<'py>(&self, py: Python<'py>, name: String) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.release_savepoint(&name).await.map_err(wire_err_to_py)
        })
    }

    fn rollback_to_savepoint<'py>(
        &self,
        py: Python<'py>,
        name: String,
    ) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard
                .rollback_to_savepoint(&name)
                .await
                .map_err(wire_err_to_py)
        })
    }

    fn commit<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.commit().await.map_err(wire_err_to_py)
        })
    }

    fn rollback<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let tx = Arc::clone(&self.inner);
        pyo3_async_runtimes::tokio::future_into_py(py, async move {
            let mut guard = tx.lock().await;
            guard.rollback().await.map_err(wire_err_to_py)
        })
    }
}

fn hydrate_query_result(res: pgdorm_wire::QueryResult) -> PyResult<Py<PyAny>> {
    Python::attach(|py| hydrate_query_result_with_py(py, res))
}

fn hydrate_query_result_with_py(
    py: Python<'_>,
    res: pgdorm_wire::QueryResult,
) -> PyResult<Py<PyAny>> {
    let mut py_rows = Vec::with_capacity(res.rows.len());
    let ncols = res.columns.len();
    for row in &res.rows {
        let mut cols = Vec::with_capacity(ncols);
        for i in 0..ncols {
            let val = row.decode_col(i).map_err(wire_err_to_py)?;
            cols.push(value_to_py(py, val)?);
        }
        py_rows.push(PyTuple::new(py, cols)?.into_any().unbind());
    }
    let rows_list = PyList::new(py, py_rows)?;
    Ok(PyTuple::new(
        py,
        [
            rows_list.into_any().unbind(),
            res.rows_affected.into_pyobject(py)?.into_any().unbind(),
        ],
    )?
    .into_any()
    .unbind())
}
