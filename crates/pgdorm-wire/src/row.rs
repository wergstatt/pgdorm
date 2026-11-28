//! Zero-copy `DataRow` storage with compact `Range<u32>` offsets (sqlx-inspired).

use std::ops::Range;
use std::sync::Arc;

use bytes::Bytes;
use fallible_iterator::FallibleIterator;
use pgdorm_ir::Value;
use postgres_protocol::message::backend::DataRowBody;

use crate::codec::decode_value;
use crate::error::WireError;

/// Metadata for a single projected column in a result set.
#[derive(Debug, Clone)]
pub struct ColumnMeta {
    pub name: String,
    pub pg_oid: u32,
    pub format: i16,
}

/// Compact, zero-copy row backed directly by PostgreSQL binary wire `Bytes`.
#[derive(Debug, Clone)]
pub struct PgRow {
    columns: Arc<Vec<ColumnMeta>>,
    storage: Bytes,
    ranges: Vec<Option<Range<u32>>>,
}

impl PgRow {
    pub(crate) fn from_body(
        columns: Arc<Vec<ColumnMeta>>,
        body: &DataRowBody,
    ) -> Result<Self, WireError> {
        let mut ranges = Vec::with_capacity(columns.len());
        let mut iter = body.ranges();
        while let Some(range) = iter
            .next()
            .map_err(|e| WireError::Protocol(format!("invalid DataRow range: {e}")))?
        {
            ranges.push(range.map(|r| (r.start as u32)..(r.end as u32)));
        }
        Ok(Self {
            columns,
            storage: Bytes::copy_from_slice(body.buffer()),
            ranges,
        })
    }

    pub fn columns(&self) -> &[ColumnMeta] {
        &self.columns
    }

    /// Borrow the raw binary wire slice and PostgreSQL OID for column `idx` without allocating.
    pub fn raw_col(&self, idx: usize) -> Result<Option<(&[u8], u32)>, WireError> {
        let meta = self
            .columns
            .get(idx)
            .ok_or_else(|| WireError::Codec(format!("column index {idx} out of bounds")))?;
        match &self.ranges[idx] {
            None => Ok(None),
            Some(r) => Ok(Some((
                &self.storage[r.start as usize..r.end as usize],
                meta.pg_oid,
            ))),
        }
    }

    /// Decode column `idx` directly from its binary or text-fallback wire slice.
    pub fn decode_col(&self, idx: usize) -> Result<Value, WireError> {
        let meta = self
            .columns
            .get(idx)
            .ok_or_else(|| WireError::Codec(format!("column index {idx} out of bounds")))?;
        match &self.ranges[idx] {
            None => Ok(Value::Null),
            Some(r) => {
                let slice = &self.storage[r.start as usize..r.end as usize];
                if meta.format == 0 {
                    let s = std::str::from_utf8(slice)
                        .map_err(|e| WireError::Codec(format!("invalid UTF-8 text col: {e}")))?;
                    Ok(Value::Text(s.to_owned()))
                } else {
                    decode_value(slice, meta.pg_oid)
                }
            }
        }
    }
}

/// Result of executing a compiled statement.
#[derive(Debug, Clone)]
pub struct QueryResult {
    pub columns: Arc<Vec<ColumnMeta>>,
    pub rows: Vec<PgRow>,
    pub rows_affected: u64,
}
