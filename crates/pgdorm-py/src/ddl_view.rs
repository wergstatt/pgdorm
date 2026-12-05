//! Helper constructors for `PyCompiledDdl` view and materialized view statements.

use pgdorm_compiler::DdlStmt;

use crate::ddl::PyCompiledDdl;

pub(crate) fn ddl_create_view(
    schema: String,
    name: String,
    query_sql: String,
    or_replace: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreateView {
        schema,
        name,
        query_sql,
        or_replace,
    })
}

pub(crate) fn ddl_drop_view(
    schema: String,
    name: String,
    if_exists: bool,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropView {
        schema,
        name,
        if_exists,
        cascade,
    })
}

pub(crate) fn ddl_create_matview(
    schema: String,
    name: String,
    query_sql: String,
    with_data: bool,
    if_not_exists: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreateMaterializedView {
        schema,
        name,
        query_sql,
        with_data,
        if_not_exists,
    })
}

pub(crate) fn ddl_refresh_matview(
    schema: String,
    name: String,
    concurrently: bool,
    with_data: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RefreshMaterializedView {
        schema,
        name,
        concurrently,
        with_data,
    })
}

pub(crate) fn ddl_drop_matview(
    schema: String,
    name: String,
    if_exists: bool,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropMaterializedView {
        schema,
        name,
        if_exists,
        cascade,
    })
}
