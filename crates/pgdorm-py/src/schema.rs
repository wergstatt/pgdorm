//! Python `TableIrSpec` dataclass -> Rust `TableDef` parser and SVG ERD entrypoint.

use pgdorm_compiler::{DdlColumn, DdlFk};
use pgdorm_ir::{
    to_svg_erd_focus, CheckConstraint, ColumnDef, ForeignKeyDef, GeneratedCol, IndexDef,
    PartitionSpec, PartitionStrategy, ReferentialAction, TableDef, TempMode, TemporalConstraint,
    UniqueConstraint,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::convert::PyPgTypeArg;

#[derive(FromPyObject)]
struct PyGeneratedSpec {
    expr_sql: String,
    stored: bool,
}

#[derive(FromPyObject)]
struct PyColumnIrSpec {
    name: String,
    pg_type: PyPgTypeArg,
    nullable: bool,
    primary_key: bool,
    unique: bool,
    #[pyo3(default)]
    nulls_not_distinct: bool,
    identity: bool,
    is_discriminator: bool,
    default_sql: Option<String>,
    generated: Option<PyGeneratedSpec>,
}

#[derive(FromPyObject)]
struct PyForeignKeyIrSpec {
    name: Option<String>,
    columns: Vec<String>,
    ref_schema: Option<String>,
    ref_table: String,
    ref_columns: Vec<String>,
    on_delete: Option<String>,
    on_delete_columns: Vec<String>,
    auto_index: bool,
    deferrable: bool,
    initially_deferred: bool,
}

#[derive(FromPyObject)]
struct PyUniqueIrSpec {
    name: Option<String>,
    columns: Vec<String>,
    #[pyo3(default)]
    nulls_not_distinct: bool,
}

#[derive(FromPyObject)]
struct PyIndexIrSpec {
    name: String,
    columns: Vec<String>,
    #[pyo3(default)]
    column_orders: Vec<String>,
    unique: bool,
    #[pyo3(default)]
    nulls_not_distinct: bool,
    where_sql: Option<String>,
}

#[derive(FromPyObject)]
struct PyTemporalIrSpec {
    name: Option<String>,
    columns: Vec<String>,
    range_column: String,
    is_primary_key: bool,
}

#[derive(FromPyObject)]
struct PyCheckIrSpec {
    name: Option<String>,
    expr_sql: String,
}

#[derive(FromPyObject)]
struct PyPartitionSpec {
    strategy: String,
    columns: Vec<String>,
}

#[derive(FromPyObject)]
pub struct PyTableIrSpec {
    schema: Option<String>,
    name: String,
    columns: Vec<PyColumnIrSpec>,
    #[pyo3(default)]
    pk_order: Vec<String>,
    foreign_keys: Vec<PyForeignKeyIrSpec>,
    unique_constraints: Vec<PyUniqueIrSpec>,
    indexes: Vec<PyIndexIrSpec>,
    temporal_constraints: Vec<PyTemporalIrSpec>,
    checks: Vec<PyCheckIrSpec>,
    partition_by: Option<PyPartitionSpec>,
    temp_mode: Option<String>,
}

#[pyfunction]
#[pyo3(signature = (table_specs, focus = Vec::new()))]
pub fn render_svg_erd(table_specs: Vec<PyTableIrSpec>, focus: Vec<String>) -> PyResult<String> {
    let defs: Vec<TableDef> = table_specs
        .into_iter()
        .map(parse_table_def)
        .collect::<PyResult<_>>()?;
    Ok(to_svg_erd_focus(&defs, &focus))
}

/// `(name, columns, where_sql)` of one auto-generated FK index.
type AutoFkIndex = (String, Vec<String>, Option<String>);

/// `(name, columns, where_sql)` of every auto-FK index `create_table` emits, in DDL order.
///
/// The single source of auto-FK index naming for Python's schema-set and migrate snapshots.
#[pyfunction]
pub fn auto_fk_indexes(table_spec: PyTableIrSpec) -> PyResult<Vec<AutoFkIndex>> {
    let def = parse_table_def(table_spec)?;
    let explicit = def.indexes.len();
    Ok(def
        .resolved_indexes()
        .split_off(explicit)
        .into_iter()
        .map(|idx| (idx.name, idx.columns, idx.where_sql))
        .collect())
}

fn parse_foreign_key(fk: PyForeignKeyIrSpec) -> PyResult<ForeignKeyDef> {
    let on_delete = match fk.on_delete.as_deref() {
        None => None,
        Some("no_action") => Some(ReferentialAction::NoAction),
        Some("restrict") => Some(ReferentialAction::Restrict),
        Some("cascade") => Some(ReferentialAction::Cascade),
        Some("set_default") => Some(ReferentialAction::SetDefault),
        Some("set_null") => Some(ReferentialAction::SetNull(fk.on_delete_columns)),
        Some(other) => {
            return Err(PyValueError::new_err(format!("unknown on_delete: {other}")));
        }
    };
    Ok(ForeignKeyDef {
        name: fk.name,
        columns: fk.columns,
        ref_schema: fk.ref_schema,
        ref_table: fk.ref_table,
        ref_columns: fk.ref_columns,
        on_delete,
        auto_index: fk.auto_index,
        deferrable: fk.deferrable,
        initially_deferred: fk.initially_deferred,
    })
}

fn parse_partition_by(spec: Option<PyPartitionSpec>) -> PyResult<Option<PartitionSpec>> {
    let Some(p) = spec else {
        return Ok(None);
    };
    let strategy = match p.strategy.as_str() {
        "range" => PartitionStrategy::Range,
        "list" => PartitionStrategy::List,
        "hash" => PartitionStrategy::Hash,
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown partition strategy: {other}"
            )));
        }
    };
    Ok(Some(PartitionSpec {
        strategy,
        columns: p.columns,
    }))
}

fn parse_temp_mode(temp_mode: Option<&str>) -> PyResult<Option<TempMode>> {
    match temp_mode {
        None => Ok(None),
        Some("delete_rows") => Ok(Some(TempMode::DeleteRows)),
        Some("drop") => Ok(Some(TempMode::Drop)),
        Some(other) => Err(PyValueError::new_err(format!("unknown temp_mode: {other}"))),
    }
}

pub fn parse_table_def(spec: PyTableIrSpec) -> PyResult<TableDef> {
    let columns = spec
        .columns
        .into_iter()
        .map(|c| ColumnDef {
            name: c.name,
            pg_type: c.pg_type.0,
            nullable: c.nullable,
            primary_key: c.primary_key,
            unique: c.unique,
            nulls_not_distinct: c.nulls_not_distinct,
            identity: c.identity,
            is_discriminator: c.is_discriminator,
            default_sql: c.default_sql,
            generated: c.generated.map(|g| GeneratedCol {
                expr_sql: g.expr_sql,
                stored: g.stored,
            }),
        })
        .collect();
    let foreign_keys = spec
        .foreign_keys
        .into_iter()
        .map(parse_foreign_key)
        .collect::<PyResult<_>>()?;
    let unique_constraints = spec
        .unique_constraints
        .into_iter()
        .map(|uq| UniqueConstraint {
            name: uq.name,
            columns: uq.columns,
            nulls_not_distinct: uq.nulls_not_distinct,
        })
        .collect();
    let indexes = spec
        .indexes
        .into_iter()
        .map(|idx| IndexDef {
            name: idx.name,
            columns: idx.columns,
            column_orders: idx.column_orders,
            unique: idx.unique,
            nulls_not_distinct: idx.nulls_not_distinct,
            where_sql: idx.where_sql,
        })
        .collect();
    let temporal_constraints = spec
        .temporal_constraints
        .into_iter()
        .map(|tc| TemporalConstraint {
            name: tc.name,
            columns: tc.columns,
            range_column: tc.range_column,
            is_primary_key: tc.is_primary_key,
        })
        .collect();
    let checks = spec
        .checks
        .into_iter()
        .map(|chk| CheckConstraint {
            name: chk.name,
            expr_sql: chk.expr_sql,
        })
        .collect();

    Ok(TableDef {
        schema: spec.schema,
        name: spec.name,
        columns,
        pk_order: spec.pk_order,
        foreign_keys,
        unique_constraints,
        indexes,
        temporal_constraints,
        checks,
        partition_by: parse_partition_by(spec.partition_by)?,
        temp_mode: parse_temp_mode(spec.temp_mode.as_deref())?,
    })
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlColSpec(
    String,
    String,
    bool,
    bool,
    Option<String>,
    Option<String>,
    bool,
);

#[derive(FromPyObject)]
pub(crate) struct PyDdlFkSpec(
    String,
    Vec<String>,
    Option<String>,
    String,
    Vec<String>,
    Option<String>,
    bool,
    bool,
);

impl From<PyDdlColSpec> for DdlColumn {
    fn from(s: PyDdlColSpec) -> Self {
        Self {
            name: s.0,
            pg_type: s.1,
            nullable: s.2,
            identity: s.3,
            default_sql: s.4,
            generated_expr: s.5,
            generated_stored: s.6,
        }
    }
}

impl From<PyDdlFkSpec> for DdlFk {
    fn from(s: PyDdlFkSpec) -> Self {
        Self {
            name: s.0,
            columns: s.1,
            ref_schema: s.2,
            ref_table: s.3,
            ref_columns: s.4,
            on_delete: s.5,
            deferrable: s.6,
            initially_deferred: s.7,
        }
    }
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateTableSpec {
    pub(crate) schema: String,
    pub(crate) name: String,
    pub(crate) columns: Vec<PyDdlColSpec>,
    pub(crate) pk_columns: Vec<String>,
    pub(crate) uniques: Vec<(String, Vec<String>, bool)>,
    pub(crate) temporals: Vec<(String, Vec<String>, String, bool)>,
    pub(crate) fks: Vec<PyDdlFkSpec>,
    pub(crate) checks: Vec<(String, String)>,
    pub(crate) partition_by: Option<(String, Vec<String>)>,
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
}
