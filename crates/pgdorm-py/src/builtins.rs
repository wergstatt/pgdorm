//! PyO3 FFI exposure for PostgreSQL 18/19 built-in function metadata (`RustBuiltinFunc`).

use pgdorm_compiler::coverage::builtins::{
    lookup_builtin, BuiltinFuncMeta, BUILTIN_FUNC_TABLE, DECEPTIVE_STABLE_BUILTINS,
    SESSION_MUTATING_BUILTINS,
};
use pyo3::prelude::*;

#[pyclass(name = "RustBuiltinFunc", frozen, get_all)]
#[derive(Clone)]
pub struct PyBuiltinFunc {
    pub name: &'static str,
    pub kind: &'static str,
    pub volatility: &'static str,
    pub nullability: &'static str,
}

impl From<&'static BuiltinFuncMeta> for PyBuiltinFunc {
    fn from(m: &'static BuiltinFuncMeta) -> Self {
        Self {
            name: m.name,
            kind: m.kind.as_str(),
            volatility: m.volatility.as_str(),
            nullability: m.nullability.as_str(),
        }
    }
}

#[pyfunction]
pub fn builtin_functions() -> Vec<PyBuiltinFunc> {
    BUILTIN_FUNC_TABLE.iter().map(PyBuiltinFunc::from).collect()
}

#[pyfunction]
pub fn lookup_builtin_func(name: &str) -> Option<PyBuiltinFunc> {
    lookup_builtin(name).map(PyBuiltinFunc::from)
}

#[pyfunction]
pub fn is_session_mutating_builtin(name: &str) -> bool {
    pgdorm_compiler::coverage::builtins::is_session_mutating_builtin(name)
}

#[pyfunction]
pub fn deceptive_stable_builtins() -> Vec<&'static str> {
    DECEPTIVE_STABLE_BUILTINS.to_vec()
}

#[pyfunction]
pub fn session_mutating_builtins() -> Vec<&'static str> {
    SESSION_MUTATING_BUILTINS.to_vec()
}
