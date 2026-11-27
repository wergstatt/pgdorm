//! Dedicated PostgreSQL v3 `LISTEN` / `NOTIFY` async listener connection.

use std::time::Duration;

use postgres_protocol::message::backend::Message;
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

/// Dedicated session connection subscribed to one or more PostgreSQL `LISTEN` channels.
pub struct PgListener {
    conn: PgConn,
}

impl PgListener {
    pub async fn connect(config: &PgConfig, channels: &[String]) -> Result<Self, WireError> {
        if config.pool_mode == PoolMode::Transaction {
            return Err(WireError::Protocol(
                "LISTEN requires pool_mode='direct'; transaction poolers (e.g. PgBouncer) cannot pin session listeners".into(),
            ));
        }
        let mut conn = PgConn::connect(config).await?;
        for ch in channels {
            let quoted = quote_channel_ident(ch);
            conn.execute_simple(&format!("LISTEN {quoted}")).await?;
        }
        Ok(Self { conn })
    }

    pub async fn listen(&mut self, channel: &str) -> Result<(), WireError> {
        let quoted = quote_channel_ident(channel);
        self.conn.execute_simple(&format!("LISTEN {quoted}")).await
    }

    pub async fn unlisten(&mut self, channel: &str) -> Result<(), WireError> {
        let quoted = quote_channel_ident(channel);
        self.conn
            .execute_simple(&format!("UNLISTEN {quoted}"))
            .await
    }

    /// Wait for the next `NotificationResponse` (optionally bounded by `timeout_ms`).
    pub async fn recv(
        &mut self,
        timeout_ms: Option<u64>,
    ) -> Result<Option<PgNotification>, WireError> {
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
                Message::NotificationResponse(body) => {
                    let pid = body.process_id();
                    let channel = body
                        .channel()
                        .map_err(|e| WireError::Protocol(format!("invalid notify channel: {e}")))?
                        .to_owned();
                    let payload = body
                        .message()
                        .map_err(|e| WireError::Protocol(format!("invalid notify payload: {e}")))?
                        .to_owned();
                    return Ok(PgNotification {
                        pid,
                        channel,
                        payload,
                    });
                }
                Message::ErrorResponse(err) => return Err(crate::conn::parse_pg_error(&err)),
                _ => {}
            }
        }
    }
}

fn quote_channel_ident(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}
