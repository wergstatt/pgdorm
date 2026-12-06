//! Helper builders for `PyCompiledDdl` to keep `ddl.rs` concise.

use pgdorm_compiler::{
    ddl::{format_create_index_sql, CreateIndexSqlSpec},
    DdlFk, DdlStmt, GrantScope,
};
use pgdorm_ir::{IndexColumnOrder, PartitionSpec, PartitionStrategy};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub(crate) use crate::ddl_specs::{
    PyCreateIndexSpec, PyCreateTableSpec, PyDdlColSpec, PyDdlFkSpec, PyIdentitySeqOptions,
};

pub(crate) fn build_create_table(spec: PyCreateTableSpec) -> PyResult<DdlStmt> {
    let fks = spec
        .fks
        .into_iter()
        .map(DdlFk::try_from)
        .collect::<PyResult<Vec<_>>>()?;
    let partition_by = spec
        .partition_by
        .map(|part| {
            let strategy: PartitionStrategy = part
                .strategy
                .parse()
                .map_err(|e: pgdorm_ir::IrError| PyValueError::new_err(e.to_string()))?;
            Ok::<_, PyErr>(PartitionSpec {
                strategy,
                columns: part.columns,
            })
        })
        .transpose()?;
    Ok(DdlStmt::CreateTable {
        schema: spec.schema,
        name: spec.name,
        columns: spec.columns.into_iter().map(Into::into).collect(),
        pk_columns: spec.pk_columns,
        uniques: spec
            .uniques
            .into_iter()
            .map(|u| (u.name, u.columns, u.nulls_not_distinct))
            .collect(),
        temporals: spec
            .temporals
            .into_iter()
            .map(|t| (t.name, t.columns, t.range_column, t.is_primary_key))
            .collect(),
        fks,
        checks: spec
            .checks
            .into_iter()
            .map(|c| (c.name, c.expr_sql, c.enforced))
            .collect(),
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

pub fn build_col_identity(
    schema: String,
    table: String,
    column: String,
    add: bool,
    seq_options: Option<PyIdentitySeqOptions>,
) -> DdlStmt {
    if add {
        let options = seq_options.map(|o| pgdorm_compiler::IdentitySeqOptions {
            start_with: o.start_with,
            increment_by: o.increment_by,
            min_value: o.min_value,
            max_value: o.max_value,
            cache: o.cache,
            cycle: o.cycle,
        });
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
