//! Dedicated PostgreSQL v3 `LISTEN` / `NOTIFY` async listener connection.

use std::collections::VecDeque;
use std::time::Duration;

use pgdorm_ir::quote_ident;
use postgres_protocol::message::backend::{Message, NotificationResponseBody};
use postgres_protocol::message::frontend;
use tokio::time::timeout;

use crate::config::{PgConfig, PoolMode};
use crate::conn::PgConn;
use crate::error::WireError;

/// Asynchronous notification received via PostgreSQL `LISTEN` / `NOTIFY`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PgNotification {
    pub pid: i32,
    pub channel: String,
    pub payload: String,
}

fn parse_notification(body: &NotificationResponseBody) -> Result<PgNotification, WireError> {
    Ok(PgNotification {
        pid: body.process_id(),
        channel: body
            .channel()
            .map_err(|e| WireError::Protocol(format!("invalid notify channel: {e}")))?
            .to_owned(),
        payload: body
            .message()
            .map_err(|e| WireError::Protocol(format!("invalid notify payload: {e}")))?
            .to_owned(),
    })
}

/// Dedicated session connection subscribed to one or more PostgreSQL `LISTEN` channels.
pub struct PgListener {
    conn: PgConn,
    buffered: VecDeque<PgNotification>,
}

impl PgListener {
    pub async fn connect(config: &PgConfig, channels: &[String]) -> Result<Self, WireError> {
        if config.pool_mode == PoolMode::Transaction {
            return Err(WireError::Protocol(
                "LISTEN requires pool_mode='direct'; transaction poolers (e.g. PgBouncer) cannot pin session listeners".into(),
            ));
        }
        let conn = PgConn::connect(config).await?;
        let mut listener = Self {
            conn,
            buffered: VecDeque::new(),
        };
        for ch in channels {
            listener.listen(ch).await?;
        }
        Ok(listener)
    }

    async fn exec_preserving_notifications(&mut self, sql: &str) -> Result<(), WireError> {
        self.conn.write_buf.clear();
        frontend::query(sql, &mut self.conn.write_buf)?;
        self.conn.flush_write().await?;
        let mut pg_err: Option<WireError> = None;
        loop {
            match self.conn.read_message().await? {
                Message::NotificationResponse(body) => {
                    self.buffered.push_back(parse_notification(&body)?);
                }
                Message::ReadyForQuery(rfq) => {
                    self.conn.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(crate::conn::parse_pg_error(&err));
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(())
    }

    pub async fn listen(&mut self, channel: &str) -> Result<(), WireError> {
        self.exec_preserving_notifications(&format!("LISTEN {}", quote_ident(channel)))
            .await
    }

    pub async fn unlisten(&mut self, channel: &str) -> Result<(), WireError> {
        self.exec_preserving_notifications(&format!("UNLISTEN {}", quote_ident(channel)))
            .await
    }

    /// Wait for the next `NotificationResponse` (optionally bounded by `timeout_ms`).
    pub async fn recv(
        &mut self,
        timeout_ms: Option<u64>,
    ) -> Result<Option<PgNotification>, WireError> {
        if let Some(note) = self.buffered.pop_front() {
            return Ok(Some(note));
        }
        let fut = self.recv_forever();
        match timeout_ms {
            None => fut.await.map(Some),
            Some(ms) => match timeout(Duration::from_millis(ms), fut).await {
                Ok(res) => res.map(Some),
                Err(_) => Ok(None),
            },
        }
    }

    async fn recv_forever(&mut self) -> Result<PgNotification, WireError> {
        loop {
            match self.conn.read_message().await? {
                Message::NotificationResponse(body) => return parse_notification(&body),
                Message::ErrorResponse(err) => return Err(crate::conn::parse_pg_error(&err)),
                _ => {}
            }
        }
    }
}
