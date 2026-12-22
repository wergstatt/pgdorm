//! Typed errors returned by `pgdorm-compiler`.

use thiserror::Error;

/// Errors raised while validating or compiling PostgreSQL ASTs and queries.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum CompileError {
    #[error("SQL function name must be non-empty")]
    EmptyFuncName,

    #[error("invalid SQL function name {name:?}: {reason}")]
    InvalidFuncName { name: String, reason: &'static str },

    #[error("invalid EXTRACT field: {raw:?}")]
    InvalidExtractField { raw: String },

    #[error("json(mode='server') requires a SELECT query or DML statement with .returning(...)")]
    ServerJsonRequiresReturning,

    #[error("unknown table lock mode: {raw:?}")]
    InvalidTableLockMode { raw: String },

    #[error("LOCK TABLE requires at least one table")]
    EmptyLockTables,

    #[error("invalid PostgreSQL operator: {raw:?}")]
    InvalidOperator { raw: String },

    #[error("invalid ON CONFLICT clause: {reason}")]
    InvalidOnConflict { reason: &'static str },
}
