//! Error types for PostgreSQL v3 wire transport, auth, codecs, and server errors.

use pgdorm_ir::IrError;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum WireError {
    #[error(transparent)]
    Ir(#[from] IrError),

    #[error("invalid DSN: {0}")]
    InvalidDsn(String),

    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),

    #[error("PostgreSQL error [{sqlstate}]: {message}")]
    Postgres {
        sqlstate: String,
        message: String,
        detail: Option<String>,
    },

    #[error("protocol error: {0}")]
    Protocol(String),

    #[error("binary codec error: {0}")]
    Codec(String),

    #[error("{feature} requires PostgreSQL {required_major}+ (connected to server_version_num={actual})")]
    UnsupportedFeature {
        feature: &'static str,
        required_major: u32,
        actual: u32,
    },

    #[error("subtransaction limit exceeded ({limit} savepoints in one transaction): PostgreSQL overflows PGPROC->subxids above 64 active subtransactions; use ON CONFLICT / MERGE instead of savepoints in a loop")]
    SubtransactionLimit { limit: usize },
}

impl WireError {
    /// Returns true if PostgreSQL reported a stale cached plan (`0A000`) or
    /// invalidated prepared statement (`26000`).
    pub fn is_stale_plan(&self) -> bool {
        matches!(
            self,
            WireError::Postgres { sqlstate, .. }
                if sqlstate == "0A000" || sqlstate == "26000"
        )
    }

    /// Returns true for PostgreSQL retryable transaction conflicts (`40001` / `40P01`).
    pub fn is_retryable(&self) -> bool {
        matches!(
            self,
            WireError::Postgres { sqlstate, .. }
                if sqlstate == "40001" || sqlstate == "40P01"
        )
    }
}
