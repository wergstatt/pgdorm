//! `#[derive(FromPyObject)]` DDL FFI specification structs for `PyCompiledDdl`.

use pgdorm_compiler::{DdlColumn, DdlFk};
use pgdorm_ir::ReferentialAction;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[derive(FromPyObject)]
pub(crate) struct PyDdlColSpec {
    pub(crate) name: String,
    pub(crate) pg_type: String,
    pub(crate) nullable: bool,
    pub(crate) identity: bool,
    pub(crate) default_sql: Option<String>,
    pub(crate) generated_expr: Option<String>,
    pub(crate) generated_stored: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlFkSpec {
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    pub(crate) ref_schema: Option<String>,
    pub(crate) ref_table: String,
    pub(crate) ref_columns: Vec<String>,
    pub(crate) on_delete: Option<String>,
    #[pyo3(default)]
    pub(crate) on_delete_columns: Vec<String>,
    pub(crate) deferrable: bool,
    pub(crate) initially_deferred: bool,
    pub(crate) enforced: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlUniqueSpec {
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    pub(crate) nulls_not_distinct: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlTemporalSpec {
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    pub(crate) range_column: String,
    pub(crate) is_primary_key: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlCheckSpec {
    pub(crate) name: String,
    pub(crate) expr_sql: String,
    pub(crate) enforced: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlPartitionSpec {
    pub(crate) strategy: String,
    pub(crate) columns: Vec<String>,
}

#[derive(FromPyObject)]
pub(crate) struct PyIdentitySeqOptions {
    pub(crate) start_with: Option<i64>,
    pub(crate) increment_by: Option<i64>,
    pub(crate) min_value: Option<i64>,
    pub(crate) max_value: Option<i64>,
    pub(crate) cache: Option<i64>,
    pub(crate) cycle: Option<bool>,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateTableSpec {
    pub(crate) schema: String,
    pub(crate) name: String,
    pub(crate) columns: Vec<PyDdlColSpec>,
    pub(crate) pk_columns: Vec<String>,
    pub(crate) uniques: Vec<PyDdlUniqueSpec>,
    pub(crate) temporals: Vec<PyDdlTemporalSpec>,
    pub(crate) fks: Vec<PyDdlFkSpec>,
    pub(crate) checks: Vec<PyDdlCheckSpec>,
    pub(crate) partition_by: Option<PyDdlPartitionSpec>,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateIndexSpec {
    pub(crate) schema: String,
    pub(crate) table: String,
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    #[pyo3(default)]
    pub(crate) unique: bool,
    #[pyo3(default)]
    pub(crate) nulls_not_distinct: bool,
    #[pyo3(default)]
    pub(crate) concurrently: bool,
    #[pyo3(default)]
    pub(crate) where_sql: Option<String>,
    #[pyo3(default)]
    pub(crate) column_orders: Option<Vec<String>>,
    #[pyo3(default)]
    pub(crate) using: Option<String>,
    #[pyo3(default)]
    pub(crate) opclass: Option<String>,
    #[pyo3(default)]
    pub(crate) exprs: Vec<Option<String>>,
}

impl From<PyDdlColSpec> for DdlColumn {
    fn from(s: PyDdlColSpec) -> Self {
        Self {
            name: s.name,
            pg_type: s.pg_type,
            nullable: s.nullable,
            identity: s.identity,
            default_sql: s.default_sql,
            generated_expr: s.generated_expr,
            generated_stored: s.generated_stored,
        }
    }
}

impl TryFrom<PyDdlFkSpec> for DdlFk {
    type Error = PyErr;

    fn try_from(s: PyDdlFkSpec) -> PyResult<Self> {
        let on_delete = s
            .on_delete
            .as_deref()
            .map(|raw| ReferentialAction::parse(raw, s.on_delete_columns))
            .transpose()
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self {
            name: s.name,
            columns: s.columns,
            ref_schema: s.ref_schema,
            ref_table: s.ref_table,
            ref_columns: s.ref_columns,
            on_delete,
            deferrable: s.deferrable,
            initially_deferred: s.initially_deferred,
            enforced: s.enforced,
        })
    }
}
