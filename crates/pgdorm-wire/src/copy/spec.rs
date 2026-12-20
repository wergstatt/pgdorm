//! Columnar specification, validation, format selection, and SQL builder for `COPY FROM STDIN`.

use pgdorm_ir::{quote_ident, PgType, Value};

use crate::error::WireError;

/// Typed columnar specification for PostgreSQL `COPY <table> (<cols>) FROM STDIN`.
#[derive(Debug, Clone)]
pub struct CopyInSpec {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub column_types: Vec<PgType>,
    pub column_arrays: Vec<Vec<Value>>,
}

impl CopyInSpec {
    /// Validate table/column identifiers and columnar shape; returns the row count.
    pub fn validate(&self) -> Result<usize, WireError> {
        if let Some(s) = &self.schema {
            if s.trim().is_empty() || s.contains('\0') {
                return Err(WireError::Protocol(
                    "COPY schema must be a non-empty identifier without NUL bytes".into(),
                ));
            }
        }
        if self.table.trim().is_empty() || self.table.contains('\0') {
            return Err(WireError::Protocol(
                "COPY table must be a non-empty identifier without NUL bytes".into(),
            ));
        }
        if self.columns.is_empty() {
            return Err(WireError::Protocol(
                "COPY FROM STDIN requires at least one column".into(),
            ));
        }
        if self.columns.len() > i16::MAX as usize {
            return Err(WireError::Protocol(format!(
                "COPY column count {} exceeds PostgreSQL limit",
                self.columns.len()
            )));
        }
        for col in &self.columns {
            if col.trim().is_empty() || col.contains('\0') {
                return Err(WireError::Protocol(
                    "COPY column must be a non-empty identifier without NUL bytes".into(),
                ));
            }
        }
        if self.column_types.len() != self.columns.len()
            || self.column_arrays.len() != self.columns.len()
        {
            return Err(WireError::Protocol(
                "COPY columns, column_types, and column_arrays length mismatch".into(),
            ));
        }
        let row_count = self.column_arrays[0].len();
        if self.column_arrays.iter().any(|col| col.len() != row_count) {
            return Err(WireError::Protocol(
                "COPY column arrays must all have equal row count".into(),
            ));
        }
        Ok(row_count)
    }

    /// True when every column has a native PostgreSQL binary `typreceive` encoder in `codec::encode_value`.
    pub fn uses_binary_format(&self) -> bool {
        self.column_types.iter().all(supports_binary_copy)
    }
}

/// True iff `encode_value` emits PostgreSQL's native binary `typreceive` representation for `ty`.
pub(crate) fn supports_binary_copy(ty: &PgType) -> bool {
    match ty {
        PgType::Bool
        | PgType::Int2
        | PgType::Int4
        | PgType::Int8
        | PgType::Float4
        | PgType::Float8
        | PgType::Text
        | PgType::Varchar(_)
        | PgType::Bytea
        | PgType::Uuid
        | PgType::Date
        | PgType::Time
        | PgType::Timestamp
        | PgType::Timestamptz
        | PgType::Interval
        | PgType::Numeric { .. }
        | PgType::Json
        | PgType::Jsonb
        | PgType::Inet
        | PgType::Cidr
        | PgType::Oid8
        | PgType::Xid8
        | PgType::PgLsn
        | PgType::Tid
        | PgType::Range(_) => true,
        PgType::Array(inner) => supports_binary_copy(inner),
        PgType::Custom(_)
        | PgType::Unknown
        | PgType::Xid
        | PgType::Jsonpath
        | PgType::Tsvector
        | PgType::Tsquery
        | PgType::Regconfig
        | PgType::Record => false,
    }
}

pub(crate) fn build_copy_in_sql(
    schema: Option<&str>,
    table: &str,
    columns: &[String],
    binary: bool,
) -> String {
    let mut sql = String::with_capacity(64 + columns.len() * 16);
    sql.push_str("COPY ");
    if let Some(s) = schema {
        sql.push_str(&quote_ident(s));
        sql.push('.');
    }
    sql.push_str(&quote_ident(table));
    sql.push_str(" (");
    for (idx, col) in columns.iter().enumerate() {
        if idx > 0 {
            sql.push_str(", ");
        }
        sql.push_str(&quote_ident(col));
    }
    sql.push_str(if binary {
        ") FROM STDIN WITH (FORMAT binary)"
    } else {
        ") FROM STDIN WITH (FORMAT text)"
    });
    sql
}
