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

const INLINE_COLS: usize = 8;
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

fn parse_cell_spans(buf: &[u8], out: &mut [(u32, u32)]) -> Result<(), WireError> {
    let mut pos = 0usize;
    for slot in out.iter_mut() {
        let hdr_end = pos
            .checked_add(4)
            .filter(|&e| e <= buf.len())
            .ok_or_else(|| WireError::Protocol("invalid DataRow range: truncated length".into()))?;
        let len = i32::from_be_bytes([buf[pos], buf[pos + 1], buf[pos + 2], buf[pos + 3]]);
        pos = hdr_end;
        if len < 0 {
            *slot = NULL_SPAN;
            continue;
        }
        let end = pos
            .checked_add(len as usize)
            .filter(|&e| e <= buf.len())
            .ok_or_else(|| WireError::Protocol("invalid DataRow range: truncated cell".into()))?;
        *slot = (pos as u32, end as u32);
        pos = end;
    }
    if pos != buf.len() {
        return Err(WireError::Protocol(
            "invalid DataRow range: trailing bytes after last column".into(),
        ));
    }
    Ok(())
}

impl PgRow {
    pub fn from_body(columns: Arc<Vec<ColumnMeta>>, body: &DataRowBody) -> Result<Self, WireError> {
        let ncols = columns.len();
        let actual = body.ranges().size_hint().0;
        if actual != ncols {
            return Err(WireError::Protocol(format!(
                "DataRow column count ({actual}) does not match RowDescription ({ncols})"
            )));
        }
        let buf = body.buffer();
        let ranges = if ncols <= INLINE_COLS {
            let mut spans = [NULL_SPAN; INLINE_COLS];
            parse_cell_spans(buf, &mut spans[..ncols])?;
            CellRanges::Inline {
                len: ncols as u8,
                spans,
            }
        } else {
            let mut heap = vec![NULL_SPAN; ncols];
            parse_cell_spans(buf, &mut heap)?;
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
#[derive(Debug, Clone, Default)]
pub struct QueryResult {
    pub columns: Arc<Vec<ColumnMeta>>,
    pub rows: Vec<PgRow>,
    pub rows_affected: u64,
    pub rolled_back: bool,
}

#[cfg(test)]
mod tests {
    use super::*;
    use bytes::{BufMut, BytesMut};
    use pgdorm_ir::types::oid;
    use postgres_protocol::message::backend::Message;

    fn parse_data_row(cells: &[Option<&[u8]>], desc_cols: usize) -> Result<PgRow, WireError> {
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
        let cols: Vec<ColumnMeta> = (0..desc_cols)
            .map(|i| ColumnMeta {
                name: format!("c{i}"),
                pg_oid: oid::TEXT,
                format: 1,
            })
            .collect();
        let Some(Message::DataRow(body)) = Message::parse(&mut frame).unwrap() else {
            panic!("expected DataRow");
        };
        PgRow::from_body(Arc::new(cols), &body)
    }

    fn build_data_row(cells: &[Option<&[u8]>]) -> PgRow {
        parse_data_row(cells, cells.len()).unwrap()
    }

    #[test]
    fn rejects_mismatched_data_row_column_counts() {
        let fewer = parse_data_row(&[Some(b"a")], 2).unwrap_err();
        assert!(matches!(fewer, WireError::Protocol(_)));

        let more = parse_data_row(&[Some(b"a"), Some(b"b"), Some(b"c")], 2).unwrap_err();
        assert!(matches!(more, WireError::Protocol(_)));

        let wide_fewer: Vec<Option<&[u8]>> = vec![Some(b"x"); 18];
        let err_wide_fewer = parse_data_row(&wide_fewer, 20).unwrap_err();
        assert!(matches!(err_wide_fewer, WireError::Protocol(_)));

        let wide_more: Vec<Option<&[u8]>> = vec![Some(b"x"); 21];
        let err_wide_more = parse_data_row(&wide_more, 20).unwrap_err();
        assert!(matches!(err_wide_more, WireError::Protocol(_)));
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

        // Inline boundary (8 cols) vs heap boundary (9 cols).
        let exact_inline = build_data_row(&[Some(b"a".as_slice()); 8]);
        assert!(matches!(
            exact_inline.ranges,
            CellRanges::Inline { len: 8, .. }
        ));
        let first_heap = build_data_row(&[Some(b"b".as_slice()); 9]);
        assert!(matches!(first_heap.ranges, CellRanges::Heap(ref v) if v.len() == 9));

        // Direct slice parser rejects truncated length, truncated payload, and trailing bytes.
        let mut spans = [NULL_SPAN; 2];
        assert!(matches!(
            parse_cell_spans(&[0, 0], &mut spans[..1]),
            Err(WireError::Protocol(_))
        ));
        assert!(matches!(
            parse_cell_spans(&[0, 0, 0, 5, b'a', b'b'], &mut spans[..1]),
            Err(WireError::Protocol(_))
        ));
        assert!(matches!(
            parse_cell_spans(&[0, 0, 0, 1, b'a', 0xff], &mut spans[..1]),
            Err(WireError::Protocol(_))
        ));
    }
}
