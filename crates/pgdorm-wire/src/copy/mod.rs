//! PostgreSQL v3 `COPY ... FROM STDIN` streaming engine (binary `PGCOPY` + text fallback).

mod spec;
mod text;

#[cfg(test)]
mod tests;

use std::time::Instant;

use bytes::{BufMut, BytesMut};
use postgres_protocol::message::backend::Message;
use postgres_protocol::message::frontend;
use postgres_protocol::IsNull;

pub use spec::CopyInSpec;

use crate::codec::encode_value;
use crate::conn::{parse_command_tag_rows, parse_pg_error, pooler_search_path_guc, PgConn};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary, TraceRecorder};
use crate::pool::PgPool;
use crate::tx::PgTx;
use spec::build_copy_in_sql;

/// 19-byte PostgreSQL binary COPY header: `"PGCOPY\n\xff\r\n\0"` + flags(0) + header_ext_len(0).
const PGCOPY_BINARY_HEADER: &[u8; 19] = b"PGCOPY\n\xff\r\n\0\0\0\0\0\0\0\0\0";

/// Flush threshold for streaming `CopyData` frames over TCP.
const COPY_CHUNK_BYTES: usize = 64 * 1024;

pub(super) fn push_copy_data_frame(data: &[u8], out: &mut BytesMut) -> Result<(), WireError> {
    if data.is_empty() {
        return Ok(());
    }
    let frame_len = i32::try_from(data.len() + 4)
        .map_err(|_| WireError::Protocol("CopyData chunk exceeds PostgreSQL frame limit".into()))?;
    out.put_u8(b'd');
    out.put_i32(frame_len);
    out.put_slice(data);
    Ok(())
}

fn push_copy_done_frame(out: &mut BytesMut) {
    out.put_u8(b'c');
    out.put_i32(4);
}

fn push_copy_fail_frame(reason: &str, out: &mut BytesMut) -> Result<(), WireError> {
    let clean = reason.replace('\0', " ");
    let frame_len = i32::try_from(clean.len() + 5)
        .map_err(|_| WireError::Protocol("CopyFail message exceeds frame limit".into()))?;
    out.put_u8(b'f');
    out.put_i32(frame_len);
    out.put_slice(clean.as_bytes());
    out.put_u8(0);
    Ok(())
}

fn attach_sql_if_pg(err: &mut WireError, sql: &str) {
    if let WireError::Postgres(ref mut pg) = err {
        pg.sql = Some(sql.to_owned());
    }
}

struct CopyFlushMeta<'a> {
    sql: &'a str,
    rows_affected: u64,
    bytes_sent: usize,
    bytes_recv: usize,
    started: Instant,
    err: Option<&'a WireError>,
}

fn emit_copy_flush(hooks: &FlushHooks, meta: CopyFlushMeta<'_>) {
    hooks.emit_result(
        FlushSummary {
            stmt_count: 1,
            hits: 0,
            bytes_sent: meta.bytes_sent,
            bytes_recv: meta.bytes_recv,
            wall_us: meta.started.elapsed().as_micros() as u64,
            err: meta.err,
        },
        || {
            vec![ExecutedStmt {
                sql: meta.sql.to_owned(),
                op_tag: None,
                shape_hash: 0,
                prepared_hit: false,
                rows: 0,
                rows_affected: meta.rows_affected,
            }]
        },
    );
}

impl PgConn {
    async fn flush_copy_chunk(
        &mut self,
        chunk: &mut BytesMut,
        finish: bool,
        bytes_sent: &mut usize,
    ) -> Result<(), WireError> {
        self.write_buf.clear();
        push_copy_data_frame(chunk, &mut self.write_buf)?;
        if finish {
            push_copy_done_frame(&mut self.write_buf);
        }
        *bytes_sent += self.write_buf.len();
        self.flush_write().await?;
        if finish {
            self.in_copy_in = false;
        }
        chunk.clear();
        Ok(())
    }

    async fn stream_copy_rows(
        &mut self,
        spec: &CopyInSpec,
        row_count: usize,
        binary: bool,
        bytes_sent: &mut usize,
    ) -> Result<(), WireError> {
        let ncols = spec.columns.len();
        let mut chunk = BytesMut::with_capacity(COPY_CHUNK_BYTES.min(8192));
        let mut cell_buf = BytesMut::with_capacity(64);
        if binary {
            chunk.put_slice(PGCOPY_BINARY_HEADER);
            let ncols_i16 = ncols as i16;
            for row_idx in 0..row_count {
                chunk.put_i16(ncols_i16);
                for col in &spec.column_arrays {
                    cell_buf.clear();
                    match encode_value(&col[row_idx], &mut cell_buf)? {
                        IsNull::Yes => chunk.put_i32(-1),
                        IsNull::No => {
                            let len = i32::try_from(cell_buf.len()).map_err(|_| {
                                WireError::Codec("COPY binary cell exceeds i32 length".into())
                            })?;
                            chunk.put_i32(len);
                            chunk.put_slice(&cell_buf);
                        }
                    }
                }
                if chunk.len() >= COPY_CHUNK_BYTES {
                    self.flush_copy_chunk(&mut chunk, false, bytes_sent).await?;
                    tokio::task::yield_now().await;
                }
            }
            chunk.put_i16(-1);
        } else {
            for row_idx in 0..row_count {
                for (col_idx, col) in spec.column_arrays.iter().enumerate() {
                    if col_idx > 0 {
                        chunk.put_u8(b'\t');
                    }
                    text::encode_copy_text_value(&col[row_idx], &mut chunk)?;
                }
                chunk.put_u8(b'\n');
                if chunk.len() >= COPY_CHUNK_BYTES {
                    self.flush_copy_chunk(&mut chunk, false, bytes_sent).await?;
                    tokio::task::yield_now().await;
                }
            }
        }
        self.flush_copy_chunk(&mut chunk, true, bytes_sent).await
    }

    pub(crate) async fn send_copy_fail(&mut self, reason: &str) -> Result<usize, WireError> {
        self.write_buf.clear();
        push_copy_fail_frame(reason, &mut self.write_buf)?;
        let sent = self.write_buf.len();
        self.flush_write().await?;
        self.in_copy_in = false;
        Ok(sent)
    }

    async fn abort_copy_in(
        &mut self,
        reason: &str,
        bytes_sent: &mut usize,
    ) -> Result<(), WireError> {
        *bytes_sent += self.send_copy_fail(reason).await?;
        loop {
            if let Message::ReadyForQuery(rfq) = self.read_message().await? {
                self.mark_ready(rfq.status());
                return Ok(());
            }
        }
    }

    async fn read_copy_in_handshake(&mut self, sql: &str) -> Result<Option<WireError>, WireError> {
        let mut pg_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::CopyInResponse(_) => {
                    self.in_copy_in = true;
                    return Ok(None);
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    let mut parsed = parse_pg_error(&err);
                    attach_sql_if_pg(&mut parsed, sql);
                    pg_err = Some(parsed);
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    return Ok(Some(pg_err.unwrap_or_else(|| {
                        WireError::Protocol("server ended COPY before CopyInResponse".into())
                    })));
                }
                _ => {}
            }
        }
    }

    /// Stream columnar rows into PostgreSQL via `COPY ... FROM STDIN` (binary or text fallback).
    pub async fn copy_in(
        &mut self,
        spec: &CopyInSpec,
        hooks: &FlushHooks,
    ) -> Result<u64, WireError> {
        let row_count = spec.validate()?;
        if row_count == 0 {
            return Ok(0);
        }
        self.drain_pending_reply().await?;
        let binary = spec.uses_binary_format();
        let sql = build_copy_in_sql(spec.schema.as_deref(), &spec.table, &spec.columns, binary);
        let started = Instant::now();
        let recv_before = self.bytes_read_counter;

        self.write_buf.clear();
        frontend::query(&sql, &mut self.write_buf)?;
        let mut bytes_sent = self.write_buf.len();
        self.flush_write().await?;

        if let Some(early_err) = self.read_copy_in_handshake(&sql).await? {
            emit_copy_flush(
                hooks,
                CopyFlushMeta {
                    sql: &sql,
                    rows_affected: 0,
                    bytes_sent,
                    bytes_recv: self.bytes_read_counter.saturating_sub(recv_before),
                    started,
                    err: Some(&early_err),
                },
            );
            return Err(early_err);
        }

        if let Err(err) = self
            .stream_copy_rows(spec, row_count, binary, &mut bytes_sent)
            .await
        {
            if matches!(err, WireError::Codec(_)) {
                let _ = self.abort_copy_in(&err.to_string(), &mut bytes_sent).await;
            }
            emit_copy_flush(
                hooks,
                CopyFlushMeta {
                    sql: &sql,
                    rows_affected: 0,
                    bytes_sent,
                    bytes_recv: self.bytes_read_counter.saturating_sub(recv_before),
                    started,
                    err: Some(&err),
                },
            );
            return Err(err);
        }

        let mut copied_rows = 0u64;
        let mut pg_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::CommandComplete(body) => {
                    copied_rows = body.tag().ok().map(parse_command_tag_rows).unwrap_or(0);
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    let mut parsed = parse_pg_error(&err);
                    attach_sql_if_pg(&mut parsed, &sql);
                    pg_err = Some(parsed);
                }
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                _ => {}
            }
        }

        self.queries_executed = self.queries_executed.saturating_add(1);
        self.shrink_buffers_if_large();
        emit_copy_flush(
            hooks,
            CopyFlushMeta {
                sql: &sql,
                rows_affected: copied_rows,
                bytes_sent,
                bytes_recv: self.bytes_read_counter.saturating_sub(recv_before),
                started,
                err: pg_err.as_ref(),
            },
        );
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(copied_rows)
    }

    async fn copy_in_with_search_path(
        &mut self,
        spec: &CopyInSpec,
        hooks: &FlushHooks,
        search_path: &str,
    ) -> Result<u64, WireError> {
        let escaped = search_path.replace('\'', "''");
        let setup = format!("BEGIN; SELECT set_config('search_path', '{escaped}', true);");
        if let Err(err) = self.execute_simple(&setup).await {
            if self.tx_status() == b'E' || self.tx_status() == b'T' {
                let _ = self.execute_simple("ROLLBACK").await;
            }
            return Err(err);
        }
        let copy_res = self.copy_in(spec, hooks).await;
        if copy_res.is_ok() {
            self.execute_simple("COMMIT").await?;
            copy_res
        } else {
            if self.tx_status() == b'E' || self.tx_status() == b'T' {
                let _ = self.execute_simple("ROLLBACK").await;
            }
            copy_res
        }
    }
}

impl PgPool {
    /// Bulk-load columnar rows via `COPY ... FROM STDIN` (transaction-pooler `search_path` safe).
    pub async fn copy_in_with_traces(
        &self,
        spec: &CopyInSpec,
        traces: &[TraceRecorder],
    ) -> Result<u64, WireError> {
        if spec.validate()? == 0 {
            return Ok(0);
        }
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us(), traces);
        let sp_opt = pooler_search_path_guc(self.config());
        let res = match guard.conn_or_err() {
            Ok(conn) => {
                if let Some(sp) = sp_opt {
                    conn.copy_in_with_search_path(spec, &hooks, &sp).await
                } else {
                    conn.copy_in(spec, &hooks).await
                }
            }
            Err(err) => Err(err),
        };
        if let Err(ref err) = res {
            guard.discard_if_transport_err(err);
        }
        res
    }
}

impl PgTx {
    /// Bulk-load columnar rows via `COPY ... FROM STDIN` inside this pinned transaction.
    pub async fn copy_in_with_traces(
        &mut self,
        spec: &CopyInSpec,
        traces: &[TraceRecorder],
    ) -> Result<u64, WireError> {
        self.ensure_not_finished()?;
        if spec.validate()? == 0 {
            return Ok(0);
        }
        self.drain_active_stream().await?;
        self.ensure_started(traces).await?;
        let hooks = self.take_hooks(traces);
        self.conn_mut()?.copy_in(spec, &hooks).await
    }
}
