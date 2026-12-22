//! Error types for PostgreSQL v3 wire transport, auth, codecs, and server errors.

use std::fmt;

use pgdorm_ir::IrError;
use thiserror::Error;

/// Structured PostgreSQL server `ErrorResponse` fields (boxed inside `WireError` to keep
/// `Result<T, WireError>` compact on the happy path).
#[derive(Debug)]
pub struct PgError {
    pub sqlstate: String,
    pub message: String,
    pub detail: Option<String>,
    pub hint: Option<String>,
    pub schema: Option<String>,
    pub table: Option<String>,
    pub column: Option<String>,
    pub constraint: Option<String>,
    pub position: Option<u32>,
    pub context: Option<String>,
    pub routine: Option<String>,
    pub stmt_index: Option<usize>,
    pub op_tag: Option<String>,
    pub sql: Option<String>,
}

impl PgError {
    fn format_caret_snippet(sql: &str, pos_1based: u32) -> Option<String> {
        let target = pos_1based.checked_sub(1)? as usize;
        let mut line_start = 0usize;
        let mut line_no = 1usize;
        for (char_idx, (byte_idx, ch)) in sql.char_indices().enumerate() {
            if char_idx == target {
                let line_end = sql[line_start..]
                    .find('\n')
                    .map_or(sql.len(), |rel| line_start + rel);
                let line = &sql[line_start..line_end];
                let col_chars = sql[line_start..byte_idx].chars().count();
                let spaces = " ".repeat(col_chars);
                return Some(format!(
                    "\n  at line {line_no}, column {}:\n    {line}\n    {spaces}^",
                    col_chars + 1
                ));
            }
            if ch == '\n' {
                line_start = byte_idx + 1;
                line_no += 1;
            }
        }
        None
    }
}

impl fmt::Display for PgError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "PostgreSQL error [{}]: {}", self.sqlstate, self.message)?;
        match (self.stmt_index, self.op_tag.as_deref()) {
            (Some(idx), Some(tag)) => write!(f, " (pipeline step {idx}, op:{tag})")?,
            (Some(idx), None) => write!(f, " (pipeline step {idx})")?,
            (None, Some(tag)) => write!(f, " (op:{tag})")?,
            (None, None) => {}
        }
        if let (Some(pos), Some(sql)) = (self.position, self.sql.as_deref()) {
            if let Some(snippet) = Self::format_caret_snippet(sql, pos) {
                f.write_str(&snippet)?;
            }
        }
        Ok(())
    }
}

#[derive(Debug, Error)]
pub enum WireError {
    #[error(transparent)]
    Ir(#[from] IrError),

    #[error("invalid DSN: {0}")]
    InvalidDsn(String),

    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),

    #[error("{0}")]
    Postgres(Box<PgError>),

    #[error("protocol error: {0}")]
    Protocol(String),

    #[error("binary codec error: {0}")]
    Codec(String),

    #[error(
        "{feature} requires PostgreSQL {required_major}+ (connected to PostgreSQL {ver}, server_version_num={actual})",
        ver = pgdorm_ir::format_pg_version(*actual)
    )]
    UnsupportedFeature {
        feature: &'static str,
        required_major: u32,
        actual: u32,
    },

    #[error("subtransaction limit exceeded ({limit} savepoints in one transaction): PostgreSQL overflows PGPROC->subxids above 64 active subtransactions; use ON CONFLICT / MERGE instead of savepoints in a loop")]
    SubtransactionLimit { limit: usize },

    #[error("timed out waiting for a pool connection after {0:?}")]
    AcquireTimeout(std::time::Duration),

    #[error("pool wait queue full ({0} waiters); shed load or increase max_waiting")]
    TooManyWaiters(usize),

    #[error("timed out connecting to PostgreSQL after {0:?}")]
    ConnectTimeout(std::time::Duration),

    #[error("client query deadline exceeded after {0:?}")]
    ClientTimeout(std::time::Duration),

    #[error("write outcome unknown: {0}")]
    OutcomeUnknown(String),

    #[error("transaction aborted: {0}")]
    TransactionAborted(String),

    #[error("connection pooler detected: {0}")]
    PoolerDetected(String),
}

impl WireError {
    /// Returns true if PostgreSQL reported a stale cached plan (`0A000` from
    /// `RevalidateCachedQuery`), invalidated prepared statement (`26000`), or PG 19 datum
    /// version mismatch (`22P07`).
    pub fn is_stale_plan(&self) -> bool {
        matches!(
            self,
            WireError::Postgres(pg)
                if pg.sqlstate == "26000"
                    || pg.sqlstate == "22P07"
                    || (pg.sqlstate == "0A000"
                        && pg.routine.as_deref() == Some("RevalidateCachedQuery"))
        )
    }

    /// Returns true when the failure is a broken transport before any reply arrived.
    pub(crate) fn is_transport_closed(&self) -> bool {
        match self {
            WireError::Io(_) => true,
            WireError::Protocol(m) => m.contains("closed unexpectedly"),
            _ => false,
        }
    }

    /// Returns true if PostgreSQL rejected startup with `57P03` (`cannot_connect_now`).
    pub fn is_cannot_connect_now(&self) -> bool {
        matches!(self, WireError::Postgres(pg) if pg.sqlstate == "57P03")
    }
}

#[cfg(test)]
mod tests {
    use super::{PgError, WireError};

    #[test]
    fn formats_sql_caret_and_pipeline_context() {
        let err = WireError::Postgres(Box::new(PgError {
            sqlstate: "42703".into(),
            message: "column \"bad\" does not exist".into(),
            detail: None,
            hint: None,
            schema: None,
            table: None,
            column: None,
            constraint: None,
            position: Some(15),
            context: None,
            routine: None,
            stmt_index: Some(2),
            op_tag: Some("orders.load".into()),
            sql: Some("SELECT id,\n  bad FROM orders".into()),
        }));
        let rendered = err.to_string();
        assert!(rendered.contains("PostgreSQL error [42703]"));
        assert!(rendered.contains("(pipeline step 2, op:orders.load)"));
        assert!(rendered.contains("at line 2, column 4:"));
        assert!(rendered.contains("  bad FROM orders"));
        assert!(rendered.contains("   ^"));
    }

    #[test]
    fn stale_plan_only_matches_26000_or_0a000_revalidate_cached_query() {
        let mk = |sqlstate: &str, routine: Option<&str>| {
            WireError::Postgres(Box::new(PgError {
                sqlstate: sqlstate.into(),
                message: "err".into(),
                detail: None,
                hint: None,
                schema: None,
                table: None,
                column: None,
                constraint: None,
                position: None,
                context: None,
                routine: routine.map(str::to_owned),
                stmt_index: None,
                op_tag: None,
                sql: None,
            }))
        };
        assert!(mk("26000", None).is_stale_plan());
        assert!(mk("22P07", None).is_stale_plan());
        assert!(mk("0A000", Some("RevalidateCachedQuery")).is_stale_plan());
        assert!(!mk("0A000", Some("ExecuteTruncateGuts")).is_stale_plan());
        assert!(!mk("0A000", None).is_stale_plan());
        assert!(!mk("23505", Some("RevalidateCachedQuery")).is_stale_plan());
    }
}
