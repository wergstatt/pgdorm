//! Helper constructors for `PyCompiledDdl` constraint, policy, sequence, and admin statements.

use pgdorm_compiler::ddl_ops::{
    CommentTarget, FunctionArg, FunctionBody, FunctionParallel, FunctionVolatility,
};
use pgdorm_compiler::DdlStmt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub(crate) fn ddl_create_schema(schema: String, if_not_exists: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreateSchema {
        schema,
        if_not_exists,
    })
}

pub(crate) fn ddl_drop_table(
    schema: Option<String>,
    table: String,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropTable {
        schema,
        table,
        cascade,
    })
}

pub(crate) fn ddl_set_table_persistence(
    schema: String,
    table: String,
    unlogged: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetTablePersistence {
        schema,
        table,
        unlogged,
    })
}

pub(crate) fn ddl_set_comment(
    kind: &str,
    schema: String,
    table: Option<String>,
    column: Option<String>,
    comment: Option<String>,
) -> PyResult<PyCompiledDdl> {
    let target = match kind {
        "schema" => CommentTarget::Schema { schema },
        "table" => CommentTarget::Table {
            schema,
            table: table.ok_or_else(|| PyValueError::new_err("table name required"))?,
        },
        "column" => CommentTarget::Column {
            schema,
            table: table.ok_or_else(|| PyValueError::new_err("table name required"))?,
            column: column.ok_or_else(|| PyValueError::new_err("column name required"))?,
        },
        "view" => CommentTarget::View {
            schema,
            view: table.ok_or_else(|| PyValueError::new_err("view name required"))?,
        },
        "materialized_view" => CommentTarget::MaterializedView {
            schema,
            view: table.ok_or_else(|| PyValueError::new_err("materialized view name required"))?,
        },
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown comment target: {other}"
            )))
        }
    };
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::SetComment {
        target,
        comment,
    }))
}

use crate::ddl::PyCompiledDdl;
use crate::ddl_helpers::parse_grant_scope;
use crate::schema::PyDdlFkSpec;

pub(crate) fn ddl_add_fk(
    schema: String,
    table: String,
    fk: PyDdlFkSpec,
    not_valid: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddForeignKey {
        schema,
        table,
        fk: fk.into(),
        not_valid,
    })
}

pub(crate) fn ddl_add_check(
    schema: String,
    table: String,
    name: String,
    expr_sql: String,
    not_valid: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddCheck {
        schema,
        table,
        name,
        expr_sql,
        not_valid,
    })
}

pub(crate) fn ddl_add_unique(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
    nulls_not_distinct: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddUnique {
        schema,
        table,
        name,
        columns,
        nulls_not_distinct,
    })
}

pub(crate) fn ddl_add_unique_using_index(
    schema: String,
    table: String,
    name: String,
    index_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddUniqueUsingIndex {
        schema,
        table,
        name,
        index_name,
    })
}

pub(crate) fn ddl_add_primary_key(
    schema: String,
    table: String,
    name: String,
    columns: Vec<String>,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddPrimaryKey {
        schema,
        table,
        name,
        columns,
    })
}

pub(crate) fn ddl_rename_constraint(
    schema: String,
    table: String,
    old_name: String,
    new_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RenameConstraint {
        schema,
        table,
        old_name,
        new_name,
    })
}

pub(crate) fn ddl_rename_index(
    schema: String,
    old_name: String,
    new_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RenameIndex {
        schema,
        old_name,
        new_name,
    })
}

pub(crate) fn ddl_restart_identity(
    schema: String,
    table: String,
    column: String,
    start_with: i64,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::RestartIdentity {
        schema,
        table,
        column,
        start_with,
    })
}

pub(crate) fn ddl_create_policy(
    schema: String,
    table: String,
    name: String,
    using_sql: String,
    with_check_sql: Option<String>,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreatePolicy {
        schema,
        table,
        name,
        using_sql,
        with_check_sql,
    })
}

pub(crate) fn ddl_grant_schema(
    schema: String,
    role: String,
    scope: &str,
) -> PyResult<PyCompiledDdl> {
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::GrantSchema {
        schema,
        role,
        scope: parse_grant_scope(scope)?,
    }))
}

pub(crate) fn ddl_create_sequence(
    schema: String,
    name: String,
    data_type: &str,
    if_not_exists: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::CreateSequence {
        schema,
        name,
        data_type: data_type.to_owned(),
        if_not_exists,
    })
}

pub(crate) fn ddl_alter_sequence_owned_by(
    schema: String,
    name: String,
    table_schema: String,
    table: String,
    column: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AlterSequenceOwnedBy {
        schema,
        name,
        table_schema,
        table,
        column,
    })
}

pub(crate) fn ddl_drop_sequence(schema: String, name: String, if_exists: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropSequence {
        schema,
        name,
        if_exists,
    })
}

pub(crate) fn ddl_drop_constraint(schema: String, table: String, name: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropConstraint {
        schema,
        table,
        name,
    })
}

pub(crate) fn ddl_validate_constraint(
    schema: String,
    table: String,
    name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::ValidateConstraint {
        schema,
        table,
        name,
    })
}

pub(crate) fn ddl_drop_index(schema: String, name: String, concurrently: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropIndex {
        schema,
        name,
        concurrently,
    })
}

pub(crate) fn ddl_enable_rls(schema: String, table: String, force: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::EnableRls {
        schema,
        table,
        force,
    })
}

pub(crate) fn ddl_drop_schema(schema: String, if_exists: bool, cascade: bool) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropSchema {
        schema,
        if_exists,
        cascade,
    })
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateFunctionSpec {
    pub schema: String,
    pub name: String,
    pub args: Vec<(String, String)>,
    pub returns: String,
    pub volatility: String,
    pub parallel: String,
    pub strict: bool,
    pub body_kind: String,
    pub body_sql: String,
    pub or_replace: bool,
}

fn parse_volatility(raw: &str) -> PyResult<FunctionVolatility> {
    match raw {
        "immutable" => Ok(FunctionVolatility::Immutable),
        "stable" => Ok(FunctionVolatility::Stable),
        "volatile" => Ok(FunctionVolatility::Volatile),
        other => Err(PyValueError::new_err(format!(
            "unknown function volatility: {other}"
        ))),
    }
}

fn parse_parallel(raw: &str) -> PyResult<FunctionParallel> {
    match raw {
        "safe" => Ok(FunctionParallel::Safe),
        "restricted" => Ok(FunctionParallel::Restricted),
        "unsafe" => Ok(FunctionParallel::Unsafe),
        other => Err(PyValueError::new_err(format!(
            "unknown function parallel mode: {other}"
        ))),
    }
}

pub(crate) fn ddl_create_function(spec: PyCreateFunctionSpec) -> PyResult<PyCompiledDdl> {
    let volatility = parse_volatility(&spec.volatility)?;
    let parallel = parse_parallel(&spec.parallel)?;
    let body = match spec.body_kind.as_str() {
        "return" => FunctionBody::ReturnExpr(spec.body_sql),
        "atomic" => FunctionBody::BeginAtomic(spec.body_sql),
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown function body_kind: {other}"
            )))
        }
    };
    let args = spec
        .args
        .into_iter()
        .map(|(name, pg_type)| FunctionArg { name, pg_type })
        .collect();
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::CreateFunction {
        schema: spec.schema,
        name: spec.name,
        args,
        returns: spec.returns,
        volatility,
        parallel,
        strict: spec.strict,
        body,
        or_replace: spec.or_replace,
    }))
}

pub(crate) fn ddl_drop_function(
    schema: String,
    name: String,
    arg_types: Vec<String>,
    if_exists: bool,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropFunction {
        schema,
        name,
        arg_types,
        if_exists,
        cascade,
    })
}

pub(crate) fn ddl_set_function_comment(
    schema: String,
    name: String,
    arg_types: Vec<String>,
    comment: Option<String>,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetComment {
        target: CommentTarget::Function {
            schema,
            name,
            arg_types,
        },
        comment,
    })
}

pub(crate) fn ddl_legacy_routine(sql: String) -> PyResult<PyCompiledDdl> {
    let trimmed = sql.trim();
    if trimmed.is_empty() {
        return Err(PyValueError::new_err(
            "legacy_routine SQL must be non-empty",
        ));
    }
    Ok(PyCompiledDdl {
        sql: trimmed.to_owned(),
    })
}
