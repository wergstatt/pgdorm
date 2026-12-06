//! Helper builders for `PyCompiledDdl` to keep `ddl.rs` concise.

use pgdorm_compiler::{
    ddl::{format_create_index_sql, CreateIndexSqlSpec},
    DdlColumn, DdlFk, DdlStmt, GrantScope,
};
use pgdorm_ir::{IndexColumnOrder, PartitionSpec, PartitionStrategy, ReferentialAction};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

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

impl TryFrom<PyDdlFkSpec> for DdlFk {
    type Error = PyErr;

    fn try_from(s: PyDdlFkSpec) -> PyResult<Self> {
        let on_delete =
            s.5.as_deref()
                .map(|raw| ReferentialAction::parse(raw, Vec::new()))
                .transpose()
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self {
            name: s.0,
            columns: s.1,
            ref_schema: s.2,
            ref_table: s.3,
            ref_columns: s.4,
            on_delete,
            deferrable: s.6,
            initially_deferred: s.7,
            enforced: s.8,
        })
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
    pub(crate) checks: Vec<(String, String, bool)>,
    pub(crate) partition_by: Option<(String, Vec<String>)>,
}

pub(crate) fn build_create_table(spec: PyCreateTableSpec) -> PyResult<DdlStmt> {
    let fks = spec
        .fks
        .into_iter()
        .map(DdlFk::try_from)
        .collect::<PyResult<Vec<_>>>()?;
    let partition_by = spec
        .partition_by
        .map(|(strategy, columns)| {
            let strategy: PartitionStrategy = strategy
                .parse()
                .map_err(|e: pgdorm_ir::IrError| PyValueError::new_err(e.to_string()))?;
            Ok::<_, PyErr>(PartitionSpec { strategy, columns })
        })
        .transpose()?;
    Ok(DdlStmt::CreateTable {
        schema: spec.schema,
        name: spec.name,
        columns: spec.columns.into_iter().map(Into::into).collect(),
        pk_columns: spec.pk_columns,
        uniques: spec.uniques,
        temporals: spec.temporals,
        fks,
        checks: spec.checks,
        partition_by,
    })
}

pub(crate) fn build_create_partition(
    schema: Option<String>,
    parent: String,
    name: String,
    for_values: Option<String>,
    is_default: bool,
) -> PyResult<DdlStmt> {
    if !is_default && for_values.is_none() {
        return Err(PyValueError::new_err(
            "create_partition requires either `for_values=...` or `default=True`",
        ));
    }
    Ok(DdlStmt::CreatePartition {
        schema,
        parent,
        name,
        for_values,
        is_default,
    })
}

pub(crate) fn parse_grant_scope(scope: &str) -> PyResult<GrantScope> {
    match scope {
        "schema_usage" => Ok(GrantScope::SchemaUsage),
        "all_tables" => Ok(GrantScope::AllTables),
        "all_sequences" => Ok(GrantScope::AllSequences),
        other => Err(PyValueError::new_err(format!(
            "unknown grant scope: {other}"
        ))),
    }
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

pub(crate) fn compile_create_index_sql(spec: PyCreateIndexSpec) -> PyResult<String> {
    let orders = spec
        .column_orders
        .unwrap_or_default()
        .iter()
        .map(|o| {
            o.parse::<IndexColumnOrder>()
                .map_err(|e| PyValueError::new_err(e.to_string()))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let method = spec
        .using
        .as_deref()
        .and_then(pgdorm_ir::IndexMethod::parse)
        .unwrap_or(pgdorm_ir::IndexMethod::Btree);
    Ok(format_create_index_sql(&CreateIndexSqlSpec {
        unique: spec.unique,
        nulls_not_distinct: spec.nulls_not_distinct,
        concurrently: spec.concurrently,
        name: &spec.name,
        schema: Some(&spec.schema),
        table: &spec.table,
        cols: &spec.columns,
        column_orders: &orders,
        where_sql: spec.where_sql.as_deref(),
        method,
        opclass: spec.opclass.as_deref(),
        exprs: &spec.exprs,
    }))
}

pub fn build_temporal_constraint(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    range_column: String,
    is_primary_key: bool,
) -> DdlStmt {
    DdlStmt::AddTemporalConstraint {
        schema,
        table,
        name,
        columns,
        range_column,
        is_primary_key,
    }
}

pub fn build_alter_column_type(
    schema: String,
    table: String,
    column: String,
    new_type: String,
    using_sql: Option<String>,
) -> DdlStmt {
    DdlStmt::AlterColumnType {
        schema,
        table,
        column,
        new_type,
        using_sql,
    }
}

pub fn build_temp_scratch(
    name: String,
    columns: Vec<PyDdlColSpec>,
    checks: Vec<(String, String)>,
) -> DdlStmt {
    DdlStmt::CreateTempScratch {
        name,
        columns: columns.into_iter().map(Into::into).collect(),
        checks,
    }
}

pub type PyIdentitySeqOptionsTuple = (
    Option<i64>,
    Option<i64>,
    Option<i64>,
    Option<i64>,
    Option<i64>,
    Option<bool>,
);

pub fn build_col_identity(
    schema: String,
    table: String,
    column: String,
    add: bool,
    seq_options: Option<PyIdentitySeqOptionsTuple>,
) -> DdlStmt {
    if add {
        let options = seq_options.map(
            |(start_with, increment_by, min_value, max_value, cache, cycle)| {
                pgdorm_compiler::IdentitySeqOptions {
                    start_with,
                    increment_by,
                    min_value,
                    max_value,
                    cache,
                    cycle,
                }
            },
        );
        DdlStmt::AddColumnIdentity {
            schema,
            table,
            column,
            options,
        }
    } else {
        DdlStmt::DropColumnIdentity {
            schema,
            table,
            column,
        }
    }
}

pub(crate) fn build_create_database(name: String, template: Option<String>) -> DdlStmt {
    DdlStmt::CreateDatabase { name, template }
}

pub(crate) fn build_drop_database(name: String, if_exists: bool, force: bool) -> DdlStmt {
    DdlStmt::DropDatabase {
        name,
        if_exists,
        force,
    }
}

pub(crate) fn build_rename_table(schema: String, old_name: String, new_name: String) -> DdlStmt {
    DdlStmt::RenameTable {
        schema,
        old_name,
        new_name,
    }
}

pub(crate) fn build_add_column(schema: String, table: String, column: PyDdlColSpec) -> DdlStmt {
    DdlStmt::AddColumn {
        schema,
        table,
        column: column.into(),
    }
}

pub(crate) fn build_drop_column(schema: String, table: String, column: String) -> DdlStmt {
    DdlStmt::DropColumn {
        schema,
        table,
        column,
    }
}

pub(crate) fn build_rename_column(
    schema: String,
    table: String,
    old_name: String,
    new_name: String,
) -> DdlStmt {
    DdlStmt::RenameColumn {
        schema,
        table,
        old_name,
        new_name,
    }
}
