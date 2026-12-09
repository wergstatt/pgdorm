//! PostgreSQL `COPY TO STDOUT (FORMAT BINARY)` and `COPY FROM STDIN (FORMAT BINARY|TEXT)`.

use std::sync::Arc;

use arrow_array::{Array, ArrayRef, Decimal128Array, RecordBatch};
use arrow_schema::{DataType, Field, Schema};
use bytes::{Buf, BufMut, BytesMut};
use pgdorm_ir::{PgType, Value};
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;

use crate::arrow::{
    encode_batch_copy_binary, encode_batch_copy_text, pg_columns_to_arrow_schema,
    rows_to_record_batch,
};
use crate::codec::decode_value;
use crate::conn::{parse_command_tag_rows, parse_pg_error, PgConn};
use crate::error::WireError;

/// Standard 19-byte PostgreSQL `COPY BINARY` signature + 0 flags + 0 header extension length.
pub const PGCOPY_HEADER: &[u8; 19] = b"PGCOPY\n\xff\r\n\0\0\0\0\0\0\0\0\0";

const COPY_CHUNK_TARGET_BYTES: usize = 64 * 1024;

/// Incremental streaming parser for PostgreSQL `COPY BINARY` `CopyData` frames.
///
/// Consumes bytes as each `CopyData` message arrives and flushes Arrow `RecordBatch`es every
/// `batch_size` rows so raw wire bytes are never buffered unboundedly for large exports.
pub struct IncrementalCopyDecoder<'a> {
    columns: &'a [(String, PgType)],
    oids: Vec<u32>,
    batch_size: usize,
    buf: BytesMut,
    header_done: bool,
    eof: bool,
    chunk_rows: Vec<Vec<Value>>,
    batches: Vec<RecordBatch>,
}

impl<'a> IncrementalCopyDecoder<'a> {
    pub fn new(columns: &'a [(String, PgType)], batch_size: usize) -> Self {
        let batch_size = batch_size.max(1);
        let oids = columns.iter().map(|(_, ty)| ty.pg_oid()).collect();
        Self {
            columns,
            oids,
            batch_size,
            buf: BytesMut::with_capacity(COPY_CHUNK_TARGET_BYTES),
            header_done: false,
            eof: false,
            chunk_rows: Vec::with_capacity(batch_size.min(4096)),
            batches: Vec::new(),
        }
    }

    pub fn push(&mut self, data: &[u8]) -> Result<(), WireError> {
        if self.eof {
            return Ok(());
        }
        self.buf.extend_from_slice(data);
        self.drain_available()
    }

    fn drain_available(&mut self) -> Result<(), WireError> {
        let be_i32 = |b: &[u8]| i32::from_be_bytes([b[0], b[1], b[2], b[3]]);
        if !self.header_done {
            if self.buf.len() < 19 {
                return Ok(());
            }
            if self.buf[0..11] != PGCOPY_HEADER[0..11] {
                return Err(WireError::Protocol("invalid PGCOPY binary header".into()));
            }
            let ext_len = usize::try_from(be_i32(&self.buf[15..19]))
                .map_err(|_| WireError::Protocol("negative PGCOPY extension length".into()))?;
            let header_total = 19 + ext_len;
            if self.buf.len() < header_total {
                return Ok(());
            }
            self.buf.advance(header_total);
            self.header_done = true;
        }

        while !self.eof {
            let slice = &self.buf[..];
            if slice.len() < 2 {
                break;
            }
            let ncols_raw = i16::from_be_bytes([slice[0], slice[1]]);
            if ncols_raw == -1 {
                self.buf.advance(2);
                self.eof = true;
                break;
            }
            let ncols = usize::try_from(ncols_raw).map_err(|_| {
                WireError::Protocol(format!("invalid PGCOPY field count: {ncols_raw}"))
            })?;
            if ncols != self.columns.len() {
                return Err(WireError::Protocol(format!(
                    "PGCOPY tuple has {ncols} fields, expected {}",
                    self.columns.len()
                )));
            }

            // Probe tuple bounds first so a partial tuple split across CopyData frames waits cleanly.
            let mut pos = 2usize;
            let mut complete = true;
            for _ in 0..ncols {
                if pos + 4 > slice.len() {
                    complete = false;
                    break;
                }
                let flen = be_i32(&slice[pos..]);
                pos += 4;
                if flen >= 0 {
                    let flen = flen as usize;
                    if pos + flen > slice.len() {
                        complete = false;
                        break;
                    }
                    pos += flen;
                }
            }
            if !complete {
                break;
            }

            let mut row = Vec::with_capacity(ncols);
            let mut read_pos = 2usize;
            for &pg_oid in &self.oids {
                let flen = be_i32(&slice[read_pos..]);
                read_pos += 4;
                if flen < 0 {
                    row.push(Value::Null);
                } else {
                    let flen = flen as usize;
                    row.push(decode_value(&slice[read_pos..read_pos + flen], pg_oid)?);
                    read_pos += flen;
                }
            }
            self.buf.advance(read_pos);
            self.chunk_rows.push(row);
            if self.chunk_rows.len() >= self.batch_size {
                self.batches
                    .push(rows_to_record_batch(self.columns, &self.chunk_rows)?);
                self.chunk_rows.clear();
            }
        }
        Ok(())
    }

    pub fn finish(mut self) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
        if !self.header_done {
            return Err(WireError::Protocol("invalid PGCOPY binary header".into()));
        }
        if !self.chunk_rows.is_empty() {
            self.batches
                .push(rows_to_record_batch(self.columns, &self.chunk_rows)?);
            self.chunk_rows.clear();
        }
        if self.batches.len() > 1 {
            harmonize_decimal_scales(&mut self.batches)?;
        }
        let schema = self
            .batches
            .first()
            .map(RecordBatch::schema)
            .unwrap_or_else(|| Arc::new(pg_columns_to_arrow_schema(self.columns, &[])));
        Ok((schema, self.batches))
    }
}

fn harmonize_decimal_scales(batches: &mut [RecordBatch]) -> Result<(), WireError> {
    let ncols = batches[0].num_columns();
    let mut target_scales: Vec<Option<i8>> = vec![None; ncols];
    let mut needs_rewrite = false;
    for (col_idx, target_scale) in target_scales.iter_mut().enumerate() {
        let mut min_s = i8::MAX;
        let mut max_s = i8::MIN;
        for b in batches.iter() {
            if let DataType::Decimal128(_, s) = b.schema().field(col_idx).data_type() {
                min_s = min_s.min(*s);
                max_s = max_s.max(*s);
            }
        }
        if min_s < max_s {
            *target_scale = Some(max_s);
            needs_rewrite = true;
        }
    }
    if !needs_rewrite {
        return Ok(());
    }
    let fields: Vec<Field> = batches[0]
        .schema()
        .fields()
        .iter()
        .enumerate()
        .map(|(i, f)| match target_scales[i] {
            Some(max_s) => Field::new(f.name(), DataType::Decimal128(38, max_s), f.is_nullable()),
            None => f.as_ref().clone(),
        })
        .collect();
    let unified = Arc::new(Schema::new(fields));
    for batch in batches.iter_mut() {
        let mut cols: Vec<ArrayRef> = Vec::with_capacity(ncols);
        for (col_idx, col) in batch.columns().iter().enumerate() {
            if let (Some(max_s), DataType::Decimal128(_, cur_s)) =
                (target_scales[col_idx], col.data_type())
            {
                if *cur_s < max_s {
                    let mult = 10_i128.pow((max_s - *cur_s) as u32);
                    let arr = col
                        .as_any()
                        .downcast_ref::<Decimal128Array>()
                        .ok_or_else(|| WireError::Codec("expected Decimal128Array".into()))?;
                    let rescaled: Decimal128Array = arr
                        .try_unary(|v| {
                            v.checked_mul(mult).ok_or_else(|| {
                                arrow_schema::ArrowError::ArithmeticOverflow(
                                    "Decimal128 rescale overflow".into(),
                                )
                            })
                        })
                        .map_err(|e| WireError::Codec(e.to_string()))?
                        .with_precision_and_scale(38, max_s)
                        .map_err(|e| WireError::Codec(e.to_string()))?;
                    cols.push(Arc::new(rescaled));
                    continue;
                }
            }
            cols.push(Arc::clone(col));
        }
        *batch = RecordBatch::try_new(Arc::clone(&unified), cols)
            .map_err(|e| WireError::Codec(format!("failed to harmonize Arrow batch: {e}")))?;
    }
    Ok(())
}

impl PgConn {
    /// Stream `COPY (...) TO STDOUT (FORMAT BINARY)` incrementally into chunked Arrow `RecordBatch`es.
    pub async fn copy_to_arrow(
        &mut self,
        copy_sql: &str,
        columns: &[(String, PgType)],
        batch_size: usize,
    ) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
        self.drain_pending_reply().await?;
        self.write_buf.clear();
        frontend::query(copy_sql, &mut self.write_buf)?;
        self.flush_write().await?;

        let mut decoder = IncrementalCopyDecoder::new(columns, batch_size);
        let mut pg_err: Option<WireError> = None;
        let mut decode_err: Option<WireError> = None;

        loop {
            match self.read_message().await? {
                Message::CopyOutResponse(_) => {}
                Message::CopyData(body) => {
                    if pg_err.is_none() && decode_err.is_none() {
                        if let Err(err) = decoder.push(body.data()) {
                            decode_err = Some(err);
                        }
                    }
                }
                Message::CopyDone | Message::CommandComplete(_) => {}
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        if let Some(err) = decode_err {
            return Err(err);
        }

        decoder.finish()
    }

    /// Stream Arrow `RecordBatch`es into PostgreSQL via `COPY ... FROM STDIN (FORMAT BINARY|TEXT)`.
    pub async fn copy_from_arrow(
        &mut self,
        copy_sql: &str,
        col_types: &[PgType],
        batches: &[RecordBatch],
        text_format: bool,
        requires_pg19: bool,
    ) -> Result<u64, WireError> {
        if requires_pg19 && !self.capabilities().is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 COPY ON_ERROR SET_NULL",
                required_major: 19,
                actual: self.capabilities().server_version_num(),
            });
        }

        self.drain_pending_reply().await?;
        self.write_buf.clear();
        frontend::query(copy_sql, &mut self.write_buf)?;
        self.flush_write().await?;

        // Wait for CopyInResponse (or ErrorResponse if the COPY statement itself failed).
        let mut pg_err: Option<WireError> = None;
        let mut in_copy = false;
        loop {
            match self.read_message().await? {
                Message::CopyInResponse(_) => {
                    in_copy = true;
                    break;
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        if !in_copy {
            return Err(WireError::Protocol(
                "server did not enter COPY IN mode".into(),
            ));
        }

        let mut chunk = BytesMut::with_capacity(COPY_CHUNK_TARGET_BYTES + 1024);
        if !text_format {
            chunk.put_slice(PGCOPY_HEADER);
        }

        for batch in batches {
            let encode_res = if text_format {
                encode_batch_copy_text(batch, col_types, &mut chunk)
            } else {
                encode_batch_copy_binary(batch, col_types, &mut chunk)
            };
            if let Err(err) = encode_res {
                // Abort COPY cleanly so the connection stays usable.
                self.write_buf.clear();
                frontend::copy_fail(&err.to_string(), &mut self.write_buf)?;
                self.flush_write().await?;
                self.drain_until_ready().await?;
                return Err(err);
            }
            if chunk.len() >= COPY_CHUNK_TARGET_BYTES {
                self.send_copy_data(&chunk).await?;
                chunk.clear();
            }
        }

        if !text_format {
            chunk.put_i16(-1); // PGCOPY EOF trailer
        }
        if !chunk.is_empty() {
            self.send_copy_data(&chunk).await?;
            chunk.clear();
        }

        self.write_buf.clear();
        frontend::copy_done(&mut self.write_buf);
        self.flush_write().await?;

        let mut rows_copied = 0u64;
        let mut finish_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::CommandComplete(body) => {
                    rows_copied = body.tag().ok().map(parse_command_tag_rows).unwrap_or(0);
                }
                Message::ErrorResponse(err) if finish_err.is_none() => {
                    finish_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                _ => {}
            }
        }
        if let Some(err) = finish_err {
            return Err(err);
        }
        Ok(rows_copied)
    }

    async fn send_copy_data(&mut self, data: &[u8]) -> Result<(), WireError> {
        // Sub-chunk into <= 64 KiB CopyData frames so a single large Arrow RecordBatch never
        // exceeds PostgreSQL's 1 GiB MaxAllocSize (0x3fffffff) or bloats `write_buf`.
        for piece in data.chunks(COPY_CHUNK_TARGET_BYTES) {
            self.write_buf.clear();
            // PG v3 CopyData message: 'd' + i32(len + 4) + payload
            let msg_len = (piece.len() + 4) as i32;
            self.write_buf.put_u8(b'd');
            self.write_buf.put_i32(msg_len);
            self.write_buf.put_slice(piece);
            self.flush_write().await?;
        }
        Ok(())
    }

    async fn drain_until_ready(&mut self) -> Result<(), WireError> {
        loop {
            if let Message::ReadyForQuery(rfq) = self.read_message().await? {
                self.mark_ready(rfq.status());
                return Ok(());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use bytes::{BufMut, BytesMut};
    use pgdorm_ir::PgType;

    use super::{IncrementalCopyDecoder, PGCOPY_HEADER};

    #[test]
    fn incremental_decoder_handles_byte_by_byte_splits() {
        let mut raw = BytesMut::new();
        raw.put_slice(PGCOPY_HEADER);
        for i in 1i64..=5 {
            raw.put_i16(2);
            raw.put_i32(8);
            raw.put_i64(i);
            let label = format!("row-{i}");
            raw.put_i32(label.len() as i32);
            raw.put_slice(label.as_bytes());
        }
        raw.put_i16(-1);

        let cols = vec![("id".into(), PgType::Int8), ("label".into(), PgType::Text)];
        let mut dec = IncrementalCopyDecoder::new(&cols, 2);
        for chunk in raw.chunks(3) {
            dec.push(chunk).expect("valid chunk");
        }
        let (_schema, batches) = dec.finish().expect("finish");
        assert_eq!(batches.len(), 3);
        assert_eq!(batches[0].num_rows(), 2);
        assert_eq!(batches[1].num_rows(), 2);
        assert_eq!(batches[2].num_rows(), 1);
    }
}
