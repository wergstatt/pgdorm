//! PyO3 FFI spec structs and constructors for PL/pgSQL trigger functions and `CREATE/DROP TRIGGER`.

use pgdorm_compiler::ddl_ops::{
    CreateTriggerSpec, PlpgsqlStmt, TriggerEvent, TriggerLevel, TriggerTiming,
};
use pgdorm_compiler::DdlStmt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::ddl::PyCompiledDdl;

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
