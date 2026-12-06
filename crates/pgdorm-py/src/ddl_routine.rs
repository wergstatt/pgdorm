//! Helper constructors for SQL routine `PyCompiledDdl` statements.

use pgdorm_compiler::ddl_ops::{
    CommentTarget, FunctionArg, FunctionBody, FunctionParallel, FunctionVolatility,
};
use pgdorm_compiler::DdlStmt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::ddl::PyCompiledDdl;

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
