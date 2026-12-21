//! DDL builders for databases, schemas, tables, partitions, columns, and constraints.

use pgdorm_compiler::DdlStmt;
use pyo3::prelude::*;

use crate::ddl::specs::{
    build_attach_partition, build_create_partition, build_create_table, build_detach_partition,
    PyAttachPartitionSpec, PyCreateTableSpec, PyDdlColSpec, PyDetachPartitionSpec,
};
use crate::ddl::PyCompiledDdl;
use crate::schema::{parse_exclude_constraint, PyExcludeIrSpec, PyForeignKeyIrSpec, PyTableIrSpec};

pub(super) fn create_table_from_ir(
    table_spec: PyTableIrSpec,
    default_schema: Option<String>,
) -> PyResult<Vec<PyCompiledDdl>> {
    let table = crate::schema::parse_table_def(table_spec)?;
    Ok(
        pgdorm_compiler::compile_create_table(&table, default_schema.as_deref())
            .into_iter()
            .map(|sql| PyCompiledDdl { sql })
            .collect(),
    )
}

pub(super) fn create_temp_scratch(
    name: String,
    columns: Vec<PyDdlColSpec>,
    checks: Vec<(String, String)>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::CreateTempScratch {
        name,
        columns: columns.into_iter().map(Into::into).collect(),
        checks,
    })
}

pub(super) fn alter_column_expression(
    s: String,
    t: String,
    c: String,
    expr_sql: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AlterColumnExpression {
        schema: s,
        table: t,
        column: c,
        expr_sql,
    })
}

pub(super) fn add_temporal_constraint(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    range_column: String,
    is_primary_key: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddTemporalConstraint {
        schema,
        table,
        name,
        columns,
        range_column,
        is_primary_key,
    })
}

pub(super) fn add_exclude(
    schema: String,
    table: String,
    name: String,
    using: String,
    elements: Vec<(String, String)>,
    where_sql: Option<String>,
) -> PyResult<PyCompiledDdl> {
    let exclude = parse_exclude_constraint(PyExcludeIrSpec {
        name,
        using,
        elements,
        where_sql,
    })?;
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddExclude {
        schema,
        table,
        exclude,
    })
}

pub(super) fn create_database(name: String, template: Option<String>) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::CreateDatabase { name, template })
}

pub(super) fn drop_database(name: String, if_exists: bool, force: bool) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropDatabase {
        name,
        if_exists,
        force,
    })
}

pub(super) fn create_schema(schema: String, if_not_exists: bool) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::CreateSchema {
        schema,
        if_not_exists,
    })
}

pub(super) fn drop_schema(
    schema: String,
    if_exists: bool,
    cascade: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropSchema {
        schema,
        if_exists,
        cascade,
    })
}

pub(super) fn create_table(spec: PyCreateTableSpec) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&build_create_table(spec)?)
}

pub(super) fn create_partition(
    schema: Option<String>,
    parent: String,
    name: String,
    for_values: Option<String>,
    is_default: bool,
    if_not_exists: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&build_create_partition(
        schema,
        parent,
        name,
        for_values,
        is_default,
        if_not_exists,
    )?)
}

pub(super) fn attach_partition(spec: PyAttachPartitionSpec) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&build_attach_partition(spec)?)
}

pub(super) fn detach_partition(spec: PyDetachPartitionSpec) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&build_detach_partition(spec)?)
}

pub(super) fn drop_table(
    schema: Option<String>,
    table: String,
    cascade: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropTable {
        schema,
        table,
        cascade,
    })
}

pub(super) fn rename_table(
    schema: String,
    old_name: String,
    new_name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::RenameTable {
        schema,
        old_name,
        new_name,
    })
}

pub(super) fn add_column(
    schema: String,
    table: String,
    column: PyDdlColSpec,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddColumn {
        schema,
        table,
        column: column.into(),
    })
}

pub(super) fn drop_column(
    schema: String,
    table: String,
    column: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropColumn {
        schema,
        table,
        column,
    })
}

pub(super) fn rename_column(
    schema: String,
    table: String,
    old_name: String,
    new_name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::RenameColumn {
        schema,
        table,
        old_name,
        new_name,
    })
}

pub(super) fn alter_column_type(
    schema: String,
    table: String,
    column: String,
    new_type: String,
    using_sql: Option<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AlterColumnType {
        schema,
        table,
        column,
        new_type,
        using_sql,
    })
}

pub(super) fn set_column_default(
    s: String,
    t: String,
    c: String,
    default_sql: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::SetColumnDefault {
        schema: s,
        table: t,
        column: c,
        default_sql,
    })
}

pub(super) fn drop_column_default(
    schema: String,
    table: String,
    column: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropColumnDefault {
        schema,
        table,
        column,
    })
}

pub(super) fn add_not_null_not_valid(
    s: String,
    t: String,
    c: String,
    constraint_name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddNotNullNotValid {
        schema: s,
        table: t,
        column: c,
        constraint_name,
    })
}

pub(super) fn set_not_null(s: String, t: String, column: String) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::SetNotNull {
        schema: s,
        table: t,
        column,
    })
}

pub(super) fn drop_not_null(s: String, t: String, column: String) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropNotNull {
        schema: s,
        table: t,
        column,
    })
}

pub(super) fn add_foreign_key(
    schema: String,
    table: String,
    fk: PyForeignKeyIrSpec,
    not_valid: bool,
    enforced: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddForeignKey {
        schema,
        table,
        fk: fk.try_into()?,
        not_valid,
        enforced,
    })
}

pub(super) fn add_check(
    s: String,
    t: String,
    n: String,
    expr: String,
    not_valid: bool,
    enforced: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddCheck {
        schema: s,
        table: t,
        name: n,
        expr_sql: expr,
        not_valid,
        enforced,
    })
}

pub(super) fn alter_constraint_enforced(
    schema: String,
    table: String,
    name: String,
    enforced: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AlterConstraintEnforced {
        schema,
        table,
        name,
        enforced,
    })
}

pub(super) fn add_unique(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    nulls_not_distinct: bool,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddUnique {
        schema,
        table,
        name,
        columns,
        nulls_not_distinct,
    })
}

pub(super) fn add_unique_using_index(
    s: String,
    t: String,
    name: String,
    index_name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddUniqueUsingIndex {
        schema: s,
        table: t,
        name,
        index_name,
    })
}

pub(super) fn add_primary_key(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::AddPrimaryKey {
        schema,
        table,
        name,
        columns,
    })
}

pub(super) fn drop_constraint(
    schema: String,
    table: String,
    name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::DropConstraint {
        schema,
        table,
        name,
    })
}

pub(super) fn rename_constraint(
    s: String,
    t: String,
    old_name: String,
    new_name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::RenameConstraint {
        schema: s,
        table: t,
        old_name,
        new_name,
    })
}

pub(super) fn rename_index(
    s: String,
    old_name: String,
    new_name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::RenameIndex {
        schema: s,
        old_name,
        new_name,
    })
}

pub(super) fn validate_constraint(
    schema: String,
    table: String,
    name: String,
) -> PyResult<PyCompiledDdl> {
    PyCompiledDdl::from_checked_stmt(&DdlStmt::ValidateConstraint {
        schema,
        table,
        name,
    })
}
