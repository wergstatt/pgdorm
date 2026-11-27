//! PostgreSQL `COPY TO STDOUT (FORMAT BINARY)` and `COPY FROM STDIN (FORMAT BINARY|TEXT)`.

use std::sync::Arc;

use arrow_array::RecordBatch;
use arrow_schema::Schema;
use bytes::{BufMut, BytesMut};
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

impl PgConn {
    /// Stream `COPY (...) TO STDOUT (FORMAT BINARY)` into chunked Arrow `RecordBatch`es.
    pub async fn copy_to_arrow(
        &mut self,
        copy_sql: &str,
        columns: &[(String, PgType)],
        batch_size: usize,
    ) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
        let batch_size = batch_size.max(1);
        self.write_buf.clear();
        frontend::query(copy_sql, &mut self.write_buf)?;
        self.flush_write().await?;

        let mut payload = BytesMut::with_capacity(64 * 1024);
        let mut pg_err: Option<WireError> = None;

        loop {
            match self.read_message().await? {
                Message::CopyOutResponse(_) => {}
                Message::CopyData(body) => {
                    payload.extend_from_slice(body.data());
                }
                Message::CopyDone | Message::CommandComplete(_) => {}
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(rfq) => {
                    self.tx_status = rfq.status();
                    break;
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }

        parse_copy_binary_to_batches(&payload, columns, batch_size)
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
                    self.tx_status = rfq.status();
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
                    self.tx_status = rfq.status();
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
        self.write_buf.clear();
        // PG v3 CopyData message: 'd' + i32(len + 4) + payload
        let msg_len = i32::try_from(data.len() + 4)
            .map_err(|_| WireError::Protocol("CopyData chunk too large".into()))?;
        self.write_buf.put_u8(b'd');
        self.write_buf.put_i32(msg_len);
        self.write_buf.put_slice(data);
        self.flush_write().await
    }

    async fn drain_until_ready(&mut self) -> Result<(), WireError> {
        loop {
            if let Message::ReadyForQuery(rfq) = self.read_message().await? {
                self.tx_status = rfq.status();
                return Ok(());
            }
        }
    }
}

fn parse_copy_binary_to_batches(
    buf: &[u8],
    columns: &[(String, PgType)],
    batch_size: usize,
) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
    if buf.len() < 19 || buf[0..11] != PGCOPY_HEADER[0..11] {
        return Err(WireError::Protocol("invalid PGCOPY binary header".into()));
    }
    let ext_len = i32::from_be_bytes(buf[15..19].try_into().unwrap());
    if ext_len < 0 {
        return Err(WireError::Protocol(
            "negative PGCOPY extension length".into(),
        ));
    }
    let mut pos = 19 + ext_len as usize;
    if pos > buf.len() {
        return Err(WireError::Protocol(
            "truncated PGCOPY header extension".into(),
        ));
    }

    let oids: Vec<u32> = columns.iter().map(|(_, ty)| ty.pg_oid()).collect();
    let mut batches: Vec<RecordBatch> = Vec::new();
    let mut chunk_rows: Vec<Vec<Value>> = Vec::with_capacity(batch_size.min(4096));

    while pos + 2 <= buf.len() {
        let ncols = i16::from_be_bytes([buf[pos], buf[pos + 1]]);
        pos += 2;
        if ncols == -1 {
            break;
        }
        let ncols = usize::try_from(ncols)
            .map_err(|_| WireError::Protocol(format!("invalid PGCOPY field count: {ncols}")))?;
        if ncols != columns.len() {
            return Err(WireError::Protocol(format!(
                "PGCOPY tuple has {ncols} fields, expected {}",
                columns.len()
            )));
        }
        let mut row = Vec::with_capacity(ncols);
        for &pg_oid in &oids {
            if pos + 4 > buf.len() {
                return Err(WireError::Protocol("truncated PGCOPY field length".into()));
            }
            let flen = i32::from_be_bytes(buf[pos..pos + 4].try_into().unwrap());
            pos += 4;
            if flen < 0 {
                row.push(Value::Null);
            } else {
                let flen = flen as usize;
                if pos + flen > buf.len() {
                    return Err(WireError::Protocol("truncated PGCOPY field bytes".into()));
                }
                row.push(decode_value(&buf[pos..pos + flen], pg_oid)?);
                pos += flen;
            }
        }
        chunk_rows.push(row);
        if chunk_rows.len() >= batch_size {
            batches.push(rows_to_record_batch(columns, &chunk_rows)?);
            chunk_rows.clear();
        }
    }

    if !chunk_rows.is_empty() {
        batches.push(rows_to_record_batch(columns, &chunk_rows)?);
    }

    let schema = batches
        .first()
        .map(RecordBatch::schema)
        .unwrap_or_else(|| Arc::new(pg_columns_to_arrow_schema(columns, &[])));
    Ok((schema, batches))
}
