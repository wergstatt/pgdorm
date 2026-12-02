//! Zero-copy `DataRow` storage with inline-first compact `(u32, u32)` cell spans.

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

const INLINE_COLS: usize = 16;
const NULL_SPAN: (u32, u32) = (u32::MAX, 0);

#[derive(Debug, Clone)]
enum CellRanges {
    Inline {
        len: u8,
        spans: [(u32, u32); INLINE_COLS],
    },
    Heap(Vec<(u32, u32)>),
}

impl CellRanges {
    #[inline]
    fn get(&self, idx: usize) -> Option<(u32, u32)> {
        match self {
            Self::Inline { len, spans } => (idx < usize::from(*len)).then(|| spans[idx]),
            Self::Heap(v) => v.get(idx).copied(),
        }
    }
}

/// Borrowed raw wire cell slice along with its PostgreSQL OID and wire format (`0` text, `1` binary).
#[derive(Debug, Clone, Copy)]
pub struct RawCol<'a> {
    pub bytes: &'a [u8],
    pub pg_oid: u32,
    pub format: i16,
}

/// Compact, zero-copy row backed directly by PostgreSQL binary wire `Bytes`.
#[derive(Debug, Clone)]
pub struct PgRow {
    columns: Arc<Vec<ColumnMeta>>,
    storage: Bytes,
    ranges: CellRanges,
}

impl PgRow {
    pub(crate) fn from_body(
        columns: Arc<Vec<ColumnMeta>>,
        body: &DataRowBody,
    ) -> Result<Self, WireError> {
        let ncols = columns.len();
        let mut iter = body.ranges();
        let ranges = if ncols <= INLINE_COLS {
            let mut spans = [NULL_SPAN; INLINE_COLS];
            let mut count = 0usize;
            while let Some(range) = iter
                .next()
                .map_err(|e| WireError::Protocol(format!("invalid DataRow range: {e}")))?
            {
                let span = range.map_or(NULL_SPAN, |r| (r.start as u32, r.end as u32));
                if count < INLINE_COLS {
                    spans[count] = span;
                    count += 1;
                } else {
                    let mut heap = Vec::with_capacity(count + 4);
                    heap.extend_from_slice(&spans[..count]);
                    heap.push(span);
                    while let Some(extra) = iter
                        .next()
                        .map_err(|e| WireError::Protocol(format!("invalid DataRow range: {e}")))?
                    {
                        heap.push(extra.map_or(NULL_SPAN, |r| (r.start as u32, r.end as u32)));
                    }
                    return Ok(Self {
                        columns,
                        storage: body.buffer_bytes().clone(),
                        ranges: CellRanges::Heap(heap),
                    });
                }
            }
            CellRanges::Inline {
                len: count as u8,
                spans,
            }
        } else {
            let mut heap = Vec::with_capacity(ncols);
            while let Some(range) = iter
                .next()
                .map_err(|e| WireError::Protocol(format!("invalid DataRow range: {e}")))?
            {
                heap.push(range.map_or(NULL_SPAN, |r| (r.start as u32, r.end as u32)));
            }
            CellRanges::Heap(heap)
        };
        Ok(Self {
            columns,
            storage: body.buffer_bytes().clone(),
            ranges,
        })
    }

    pub fn columns(&self) -> &[ColumnMeta] {
        &self.columns
    }

    /// Borrow the raw wire slice, PostgreSQL OID, and wire format (`0` text, `1` binary) for column `idx`.
    #[inline]
    pub fn raw_col_with_format(&self, idx: usize) -> Result<Option<RawCol<'_>>, WireError> {
        let meta = self
            .columns
            .get(idx)
            .ok_or_else(|| WireError::Codec(format!("column index {idx} out of bounds")))?;
        let span = self
            .ranges
            .get(idx)
            .ok_or_else(|| WireError::Codec(format!("column index {idx} out of bounds")))?;
        if span.0 == u32::MAX {
            Ok(None)
        } else {
            Ok(Some(RawCol {
                bytes: &self.storage[span.0 as usize..span.1 as usize],
                pg_oid: meta.pg_oid,
                format: meta.format,
            }))
        }
    }

    /// Borrow the raw binary wire slice and PostgreSQL OID for column `idx` without allocating.
    #[inline]
    pub fn raw_col(&self, idx: usize) -> Result<Option<(&[u8], u32)>, WireError> {
        Ok(self.raw_col_with_format(idx)?.map(|c| (c.bytes, c.pg_oid)))
    }

    /// Decode column `idx` directly from its binary or text-fallback wire slice.
    pub fn decode_col(&self, idx: usize) -> Result<Value, WireError> {
        match self.raw_col_with_format(idx)? {
            None => Ok(Value::Null),
            Some(col) => {
                if col.format == 0 {
                    let s = std::str::from_utf8(col.bytes)
                        .map_err(|e| WireError::Codec(format!("invalid UTF-8 text col: {e}")))?;
                    Ok(Value::Text(s.to_owned()))
                } else {
                    decode_value(col.bytes, col.pg_oid)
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

#[cfg(test)]
mod tests {
    use super::*;
    use bytes::{BufMut, BytesMut};
    use pgdorm_ir::types::oid;
    use postgres_protocol::message::backend::Message;

    fn build_data_row(cells: &[Option<&[u8]>]) -> PgRow {
        let mut frame = BytesMut::new();
        frame.put_u8(b'D');
        let len_pos = frame.len();
        frame.put_i32(0);
        frame.put_u16(cells.len() as u16);
        for cell in cells {
            match cell {
                None => frame.put_i32(-1),
                Some(b) => {
                    frame.put_i32(b.len() as i32);
                    frame.put_slice(b);
                }
            }
        }
        let body_len = (frame.len() - len_pos) as i32;
        frame[len_pos..len_pos + 4].copy_from_slice(&body_len.to_be_bytes());
        let cols: Vec<ColumnMeta> = (0..cells.len())
            .map(|i| ColumnMeta {
                name: format!("c{i}"),
                pg_oid: oid::TEXT,
                format: 1,
            })
            .collect();
        let Some(Message::DataRow(body)) = Message::parse(&mut frame).unwrap() else {
            panic!("expected DataRow");
        };
        PgRow::from_body(Arc::new(cols), &body).unwrap()
    }

    #[test]
    fn inline_and_heap_rows_preserve_nulls_and_empty_cells() {
        let small = build_data_row(&[Some(b"hello"), None, Some(b"")]);
        assert_eq!(small.decode_col(0).unwrap(), Value::Text("hello".into()));
        assert_eq!(small.decode_col(1).unwrap(), Value::Null);
        assert_eq!(small.decode_col(2).unwrap(), Value::Text(String::new()));

        let wide_cells: Vec<Option<&[u8]>> = (0..20)
            .map(|i| match i % 3 {
                0 => Some(b"ok".as_slice()),
                1 => None,
                _ => Some(b"".as_slice()),
            })
            .collect();
        let wide = build_data_row(&wide_cells);
        for i in 0..20 {
            let expected = match i % 3 {
                0 => Value::Text("ok".into()),
                1 => Value::Null,
                _ => Value::Text(String::new()),
            };
            assert_eq!(wide.decode_col(i).unwrap(), expected);
        }
    }
}
