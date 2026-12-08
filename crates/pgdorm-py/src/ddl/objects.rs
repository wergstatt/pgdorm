//! Non-trivial `PyCompiledDdl` constructors (comments, functions, triggers, legacy routines).

use pgdorm_compiler::ddl_ops::{
    CommentTarget, CreateTriggerSpec, FunctionArg, FunctionBody, FunctionParallel,
    FunctionVolatility, PlpgsqlStmt, TriggerEvent, TriggerLevel, TriggerTiming,
};
use pgdorm_compiler::DdlStmt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::ddl::PyCompiledDdl;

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

pub(crate) fn ddl_create_function(spec: PyCreateFunctionSpec) -> PyResult<PyCompiledDdl> {
    let volatility = FunctionVolatility::from_key(&spec.volatility).ok_or_else(|| {
        PyValueError::new_err(format!("unknown function volatility: {}", spec.volatility))
    })?;
    let parallel = FunctionParallel::from_key(&spec.parallel).ok_or_else(|| {
        PyValueError::new_err(format!("unknown function parallel mode: {}", spec.parallel))
    })?;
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

pub(crate) fn ddl_legacy_routine(sql: String) -> PyResult<PyCompiledDdl> {
    let trimmed = sql.trim();
    if trimmed.is_empty() {
        return Err(PyValueError::new_err(
            "legacy_routine SQL must be non-empty",
        ));
    }
    Ok(PyCompiledDdl {
        sql: trimmed.to_owned(),
        requires_pg19: false,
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
            cond_sql: req_name(spec.cond_sql, "if cond_sql")?,
            then_stmts: spec
                .then_stmts
                .into_iter()
                .map(parse_stmt)
                .collect::<PyResult<_>>()?,
            else_stmts: spec
                .else_stmts
                .into_iter()
                .map(parse_stmt)
                .collect::<PyResult<_>>()?,
        }),
        "raise_exception" => Ok(PlpgsqlStmt::RaiseException {
            message: req_name(spec.message, "raise_exception message")?,
            args_sql: spec.args_sql,
            errcode: spec.errcode,
        }),
        "assign" => Ok(PlpgsqlStmt::Assign {
            target: req_name(spec.target, "assign target")?,
            expr_sql: req_name(spec.expr_sql, "assign expr_sql")?,
        }),
        "return" => Ok(PlpgsqlStmt::Return {
            expr_sql: spec.expr_sql,
        }),
        other => Err(PyValueError::new_err(format!(
            "unknown plpgsql stmt kind: {other}"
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

pub(crate) fn ddl_create_trigger(spec: PyCreateTriggerSpec) -> PyResult<PyCompiledDdl> {
    if spec.events.is_empty() {
        return Err(PyValueError::new_err(
            "trigger must specify at least one event",
        ));
    }
    let timing = TriggerTiming::from_key(&spec.timing)
        .ok_or_else(|| PyValueError::new_err(format!("unknown trigger timing: {}", spec.timing)))?;
    let events = spec
        .events
        .iter()
        .map(|e| {
            TriggerEvent::from_key(e)
                .ok_or_else(|| PyValueError::new_err(format!("unknown trigger event: {e}")))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let for_each = TriggerLevel::from_key(&spec.for_each).ok_or_else(|| {
        PyValueError::new_err(format!("unknown trigger level: {}", spec.for_each))
    })?;
    Ok(PyCompiledDdl::from_stmt(&DdlStmt::CreateTrigger {
        spec: CreateTriggerSpec {
            schema: spec.schema,
            table: spec.table,
            name: spec.name,
            timing,
            events,
            update_of: spec.update_of,
            for_each,
            when_sql: spec.when_sql,
            function_schema: spec.function_schema,
            function_name: spec.function_name,
            or_replace: spec.or_replace,
        },
    }))
}
