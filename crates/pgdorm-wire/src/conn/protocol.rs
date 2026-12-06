//! PostgreSQL v3 backend message parsers and out-of-band `CancelRequest` dispatch.

use fallible_iterator::FallibleIterator;
use postgres_protocol::message::backend::{ErrorResponseBody, RowDescriptionBody};

use crate::config::PgHost;
use crate::error::{PgError, WireError};
use crate::row::ColumnMeta;
use crate::transport::send_cancel_request_to_host;

pub(crate) fn parse_row_description(
    desc: &RowDescriptionBody,
) -> Result<Vec<ColumnMeta>, WireError> {
    let mut cols = Vec::new();
    let mut fields = desc.fields();
    while let Some(field) = fields
        .next()
        .map_err(|e| WireError::Protocol(format!("RowDescription error: {e}")))?
    {
        cols.push(ColumnMeta {
            name: field.name().to_owned(),
            pg_oid: field.type_oid(),
            format: field.format(),
        });
    }
    Ok(cols)
}

pub(crate) fn parse_pg_error(err: &ErrorResponseBody) -> WireError {
    let mut pg = PgError {
        sqlstate: String::from("XX000"),
        message: String::from("unknown PostgreSQL error"),
        detail: None,
        hint: None,
        schema: None,
        table: None,
        column: None,
        constraint: None,
        position: None,
        context: None,
        stmt_index: None,
        op_tag: None,
        sql: None,
    };
    let mut fields = err.fields();
    while let Ok(Some(field)) = fields.next() {
        let val = || String::from_utf8_lossy(field.value_bytes()).into_owned();
        match field.type_() {
            b'C' => pg.sqlstate = val(),
            b'M' => pg.message = val(),
            b'D' => pg.detail = Some(val()),
            b'H' => pg.hint = Some(val()),
            b's' => pg.schema = Some(val()),
            b't' => pg.table = Some(val()),
            b'c' => pg.column = Some(val()),
            b'n' => pg.constraint = Some(val()),
            b'P' => pg.position = val().parse::<u32>().ok(),
            b'W' => pg.context = Some(val()),
            _ => {}
        }
    }
    WireError::Postgres(Box::new(pg))
}

pub(crate) fn parse_command_tag_rows(tag: &str) -> u64 {
    tag.rsplit(' ')
        .next()
        .and_then(|n| n.parse::<u64>().ok())
        .unwrap_or(0)
}

/// Fire a best-effort out-of-band PostgreSQL `CancelRequest` on a short-lived socket so a
/// cancelled query does not keep consuming server resources after the client drops its future.
pub(crate) fn spawn_cancel_request(host: PgHost, process_id: i32, secret_key: i32) {
    if let Ok(handle) = tokio::runtime::Handle::try_current() {
        handle.spawn(async move {
            let _ = tokio::time::timeout(
                std::time::Duration::from_secs(2),
                send_cancel_request_to_host(&host, process_id, secret_key),
            )
            .await;
        });
    }
}
