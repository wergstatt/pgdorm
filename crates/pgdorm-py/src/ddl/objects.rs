//! Helper constructors for `PyCompiledDdl` constraint, policy, sequence, and admin statements.

use pgdorm_compiler::ddl_ops::{
    CommentTarget, CreateTriggerSpec, FunctionArg, FunctionBody, FunctionParallel,
    FunctionVolatility, PlpgsqlStmt, TriggerEvent, TriggerLevel, TriggerTiming,
};
use pgdorm_compiler::DdlStmt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::ddl::specs::{parse_grant_scope, PyDdlFkSpec};
use crate::ddl::PyCompiledDdl;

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

fn req_name(val: Option<String>, what: &str) -> PyResult<String> {
    val.ok_or_else(|| PyValueError::new_err(format!("{what} name required")))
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
            table: req_name(table, "table")?,
        },
        "column" => CommentTarget::Column {
            schema,
            table: req_name(table, "table")?,
            column: req_name(column, "column")?,
        },
        "view" => CommentTarget::View {
            schema,
            view: req_name(table, "view")?,
        },
        "materialized_view" => CommentTarget::MaterializedView {
            schema,
            view: req_name(table, "materialized view")?,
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

pub(crate) fn ddl_add_fk(
    schema: String,
    table: String,
    fk: PyDdlFkSpec,
    not_valid: bool,
    enforced: bool,
) -> PyResult<PyCompiledDdl> {
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::AddForeignKey {
        schema,
        table,
        fk: fk.try_into()?,
        not_valid,
        enforced,
    }))
}

pub(crate) fn ddl_add_check(
    schema: String,
    table: String,
    name: String,
    expr_sql: String,
    not_valid: bool,
    enforced: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddCheck {
        schema,
        table,
        name,
        expr_sql,
        not_valid,
        enforced,
    })
}

pub(crate) fn ddl_alter_constraint_enforced(
    schema: String,
    table: String,
    name: String,
    enforced: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AlterConstraintEnforced {
        schema,
        table,
        name,
        enforced,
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

pub(crate) fn ddl_alter_column_expr(
    schema: String,
    table: String,
    column: String,
    expr_sql: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AlterColumnExpression {
        schema,
        table,
        column,
        expr_sql,
    })
}

pub(crate) fn ddl_set_col_default(
    schema: String,
    table: String,
    column: String,
    default_sql: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetColumnDefault {
        schema,
        table,
        column,
        default_sql,
    })
}

pub(crate) fn ddl_drop_col_default(schema: String, table: String, column: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropColumnDefault {
        schema,
        table,
        column,
    })
}

pub(crate) fn ddl_add_not_null_nv(
    schema: String,
    table: String,
    column: String,
    constraint_name: String,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::AddNotNullNotValid {
        schema,
        table,
        column,
        constraint_name,
    })
}

pub(crate) fn ddl_set_not_null(schema: String, table: String, column: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::SetNotNull {
        schema,
        table,
        column,
    })
}

pub(crate) fn ddl_drop_not_null(schema: String, table: String, column: String) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropNotNull {
        schema,
        table,
        column,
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

#[derive(FromPyObject)]
pub(crate) struct PyPlpgsqlStmtSpec {
    pub kind: String,
    pub cond_sql: Option<String>,
    pub then_stmts: Vec<PyPlpgsqlStmtSpec>,
    pub else_stmts: Vec<PyPlpgsqlStmtSpec>,
    pub message: Option<String>,
    pub args_sql: Vec<String>,
    pub errcode: Option<String>,
    pub target: Option<String>,
    pub expr_sql: Option<String>,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateTriggerFunctionSpec {
    pub schema: String,
    pub name: String,
    pub stmts: Vec<PyPlpgsqlStmtSpec>,
    pub or_replace: bool,
    pub security_definer: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateTriggerSpec {
    pub schema: String,
    pub table: String,
    pub name: String,
    pub timing: String,
    pub events: Vec<String>,
    pub update_of: Vec<String>,
    pub for_each: String,
    pub when_sql: Option<String>,
    pub function_schema: String,
    pub function_name: String,
    pub or_replace: bool,
}

fn parse_stmt(spec: PyPlpgsqlStmtSpec) -> PyResult<PlpgsqlStmt> {
    match spec.kind.as_str() {
        "if" => Ok(PlpgsqlStmt::If {
            cond_sql: spec
                .cond_sql
                .ok_or_else(|| PyValueError::new_err("if stmt requires cond_sql"))?,
            then_stmts: spec
                .then_stmts
                .into_iter()
                .map(parse_stmt)
                .collect::<PyResult<Vec<_>>>()?,
            else_stmts: spec
                .else_stmts
                .into_iter()
                .map(parse_stmt)
                .collect::<PyResult<Vec<_>>>()?,
        }),
        "raise_exception" => Ok(PlpgsqlStmt::RaiseException {
            message: spec
                .message
                .ok_or_else(|| PyValueError::new_err("raise_exception stmt requires message"))?,
            args_sql: spec.args_sql,
            errcode: spec.errcode,
        }),
        "assign" => Ok(PlpgsqlStmt::Assign {
            target: spec
                .target
                .ok_or_else(|| PyValueError::new_err("assign stmt requires target"))?,
            expr_sql: spec
                .expr_sql
                .ok_or_else(|| PyValueError::new_err("assign stmt requires expr_sql"))?,
        }),
        "return" => Ok(PlpgsqlStmt::Return {
            expr_sql: spec.expr_sql,
        }),
        other => Err(PyValueError::new_err(format!(
            "unknown plpgsql stmt kind: {other}"
        ))),
    }
}

fn parse_timing(raw: &str) -> PyResult<TriggerTiming> {
    match raw {
        "before" => Ok(TriggerTiming::Before),
        "after" => Ok(TriggerTiming::After),
        "instead_of" => Ok(TriggerTiming::InsteadOf),
        other => Err(PyValueError::new_err(format!(
            "unknown trigger timing: {other}"
        ))),
    }
}

fn parse_event(raw: &str) -> PyResult<TriggerEvent> {
    match raw {
        "insert" => Ok(TriggerEvent::Insert),
        "update" => Ok(TriggerEvent::Update),
        "delete" => Ok(TriggerEvent::Delete),
        "truncate" => Ok(TriggerEvent::Truncate),
        other => Err(PyValueError::new_err(format!(
            "unknown trigger event: {other}"
        ))),
    }
}

fn parse_level(raw: &str) -> PyResult<TriggerLevel> {
    match raw {
        "row" => Ok(TriggerLevel::Row),
        "statement" => Ok(TriggerLevel::Statement),
        other => Err(PyValueError::new_err(format!(
            "unknown trigger level: {other}"
        ))),
    }
}

pub(crate) fn ddl_create_trigger_function(
    spec: PyCreateTriggerFunctionSpec,
) -> PyResult<PyCompiledDdl> {
    let stmts = spec
        .stmts
        .into_iter()
        .map(parse_stmt)
        .collect::<PyResult<Vec<_>>>()?;
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::CreateTriggerFunction {
        schema: spec.schema,
        name: spec.name,
        stmts,
        or_replace: spec.or_replace,
        security_definer: spec.security_definer,
    }))
}

pub(crate) fn ddl_drop_trigger_function(
    schema: String,
    name: String,
    if_exists: bool,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropTriggerFunction {
        schema,
        name,
        if_exists,
        cascade,
    })
}

pub(crate) fn ddl_create_trigger(spec: PyCreateTriggerSpec) -> PyResult<PyCompiledDdl> {
    if spec.events.is_empty() {
        return Err(PyValueError::new_err(
            "trigger must specify at least one event",
        ));
    }
    let events = spec
        .events
        .iter()
        .map(|e| parse_event(e))
        .collect::<PyResult<Vec<_>>>()?;
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::CreateTrigger {
        spec: CreateTriggerSpec {
            schema: spec.schema,
            table: spec.table,
            name: spec.name,
            timing: parse_timing(&spec.timing)?,
            events,
            update_of: spec.update_of,
            for_each: parse_level(&spec.for_each)?,
            when_sql: spec.when_sql,
            function_schema: spec.function_schema,
            function_name: spec.function_name,
            or_replace: spec.or_replace,
        },
    }))
}

pub(crate) fn ddl_drop_trigger(
    schema: String,
    table: String,
    name: String,
    if_exists: bool,
    cascade: bool,
) -> PyCompiledDdl {
    PyCompiledDdl::from_stmt(&DdlStmt::DropTrigger {
        schema,
        table,
        name,
        if_exists,
        cascade,
    })
}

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
