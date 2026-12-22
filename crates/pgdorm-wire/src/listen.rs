//! Dedicated PostgreSQL v3 `LISTEN` / `NOTIFY` async listener connection.

use std::collections::VecDeque;
use std::future::Future;
use std::task::Poll;
use std::time::Duration;

use pgdorm_ir::quote_ident;
use postgres_protocol::message::backend::{Message, NotificationResponseBody};
use postgres_protocol::message::frontend;
use tokio::sync::watch;
use tokio::time::{sleep, timeout};

use crate::config::{PgConfig, PoolMode};
use crate::conn::PgConn;
use crate::error::WireError;

const INITIAL_RECONNECT_BACKOFF_MS: u64 = 25;
const MAX_RECONNECT_BACKOFF_MS: u64 = 2_000;

/// Asynchronous notification received via PostgreSQL `LISTEN` / `NOTIFY`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PgNotification {
    pub pid: i32,
    pub channel: String,
    pub payload: String,
    pub reconnected: bool,
}

fn parse_notification(
    body: &NotificationResponseBody,
    reconnected: bool,
) -> Result<PgNotification, WireError> {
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
        reconnected,
    })
}

async fn wait_for_shutdown(rx: &mut Option<watch::Receiver<bool>>) {
    match rx {
        Some(rx) => {
            if *rx.borrow() {
                return;
            }
            while rx.changed().await.is_ok() {
                if *rx.borrow() {
                    return;
                }
            }
            std::future::pending::<()>().await;
        }
        None => std::future::pending::<()>().await,
    }
}

async fn race_shutdown<F, T>(shutdown: &mut Option<watch::Receiver<bool>>, fut: F) -> Option<T>
where
    F: Future<Output = T>,
{
    let mut fut = std::pin::pin!(fut);
    let mut shut = std::pin::pin!(wait_for_shutdown(shutdown));
    std::future::poll_fn(|cx| {
        if shut.as_mut().poll(cx).is_ready() {
            return Poll::Ready(None);
        }
        match fut.as_mut().poll(cx) {
            Poll::Ready(val) => Poll::Ready(Some(val)),
            Poll::Pending => Poll::Pending,
        }
    })
    .await
}

fn is_reconnectable_error(err: &WireError) -> bool {
    match err {
        WireError::Io(_) | WireError::Protocol(_) => true,
        WireError::Postgres(pg) => {
            matches!(pg.sqlstate.as_str(), "57P01" | "57P02" | "57P03")
                || pg.sqlstate.starts_with("08")
        }
        _ => false,
    }
}

/// Dedicated session connection subscribed to one or more PostgreSQL `LISTEN` channels.
pub struct PgListener {
    config: PgConfig,
    conn: PgConn,
    channels: Vec<String>,
    buffered: VecDeque<PgNotification>,
    auto_reconnect: bool,
    pending_reconnected: bool,
    shutdown: Option<watch::Receiver<bool>>,
}

impl PgListener {
    pub async fn connect(config: &PgConfig, channels: &[String]) -> Result<Self, WireError> {
        Self::connect_with_options(config, channels, false, None).await
    }

    pub async fn connect_with_options(
        config: &PgConfig,
        channels: &[String],
        auto_reconnect: bool,
        shutdown: Option<watch::Receiver<bool>>,
    ) -> Result<Self, WireError> {
        if config.pool_mode == PoolMode::Transaction {
            return Err(WireError::Protocol(
                "LISTEN requires pool_mode='direct' (or 'session' behind a session pooler); \
                 transaction poolers (e.g. PgBouncer) cannot pin session listeners"
                    .into(),
            ));
        }
        let mut conn = PgConn::connect(config).await?;
        if config.pool_mode == PoolMode::Direct {
            if let Some((key_pid, server_pid)) = conn.probe_pooler_pid().await? {
                if key_pid != server_pid {
                    conn.send_terminate().await;
                    return Err(WireError::PoolerDetected(format!(
                        "detected a connection pooler between client and PostgreSQL \
                         (BackendKeyData pid {key_pid} != pg_backend_pid() {server_pid}); \
                         LISTEN/NOTIFY silently drops notifications in transaction pooling. \
                         Use a direct PostgreSQL DSN (e.g. via DualPool) or pass \
                         pool_mode=PoolMode.SESSION if your pooler runs in session mode"
                    )));
                }
            }
        }
        let mut listener = Self {
            config: config.clone(),
            conn,
            channels: Vec::new(),
            buffered: VecDeque::new(),
            auto_reconnect,
            pending_reconnected: false,
            shutdown,
        };
        for ch in channels {
            listener.listen(ch).await?;
        }
        Ok(listener)
    }

    fn is_shutdown(&self) -> bool {
        self.shutdown.as_ref().is_some_and(|rx| *rx.borrow())
    }

    async fn exec_preserving_notifications(&mut self, sql: &str) -> Result<(), WireError> {
        let buffered = &mut self.buffered;
        self.conn
            .run_simple_query(sql, |msg| {
                if let Message::NotificationResponse(body) = msg {
                    buffered.push_back(parse_notification(&body, false)?);
                }
                Ok(())
            })
            .await
    }

    pub async fn listen(&mut self, channel: &str) -> Result<(), WireError> {
        self.exec_preserving_notifications(&format!("LISTEN {}", quote_ident(channel)))
            .await?;
        if !self.channels.iter().any(|c| c == channel) {
            self.channels.push(channel.to_owned());
        }
        Ok(())
    }

    pub async fn unlisten(&mut self, channel: &str) -> Result<(), WireError> {
        self.exec_preserving_notifications(&format!("UNLISTEN {}", quote_ident(channel)))
            .await?;
        self.channels.retain(|c| c != channel);
        Ok(())
    }

    pub async fn unlisten_all(&mut self) -> Result<(), WireError> {
        self.exec_preserving_notifications("UNLISTEN *").await?;
        self.channels.clear();
        Ok(())
    }

    /// Gracefully send PostgreSQL `Terminate ('X')` before dropping the listener socket.
    pub async fn close(mut self) {
        self.conn.write_buf.clear();
        frontend::terminate(&mut self.conn.write_buf);
        let _ = self.conn.flush_write().await;
    }

    fn take_buffered(&mut self) -> Option<PgNotification> {
        let mut note = self.buffered.pop_front()?;
        if std::mem::take(&mut self.pending_reconnected) {
            note.reconnected = true;
        }
        Some(note)
    }

    async fn reconnect(&mut self) -> Result<bool, WireError> {
        let mut backoff_ms = INITIAL_RECONNECT_BACKOFF_MS;
        loop {
            if self.is_shutdown() {
                return Ok(false);
            }
            let mut shutdown = self.shutdown.clone();
            let Some(attempt) = race_shutdown(&mut shutdown, PgConn::connect(&self.config)).await
            else {
                return Ok(false);
            };
            if let Ok(conn) = attempt {
                self.conn = conn;
                let re_ok = if self.channels.is_empty() {
                    true
                } else {
                    let sql = self
                        .channels
                        .iter()
                        .map(|ch| format!("LISTEN {}", quote_ident(ch)))
                        .collect::<Vec<_>>()
                        .join("; ");
                    self.exec_preserving_notifications(&sql).await.is_ok()
                };
                if re_ok {
                    self.pending_reconnected = true;
                    return Ok(true);
                }
            }
            let mut shutdown = self.shutdown.clone();
            if race_shutdown(&mut shutdown, sleep(Duration::from_millis(backoff_ms)))
                .await
                .is_none()
            {
                return Ok(false);
            }
            backoff_ms = (backoff_ms * 2).min(MAX_RECONNECT_BACKOFF_MS);
        }
    }

    /// Wait for the next `NotificationResponse` (wakes cleanly on `pool.close()` or `timeout_ms`).
    pub async fn recv(
        &mut self,
        timeout_ms: Option<u64>,
    ) -> Result<Option<PgNotification>, WireError> {
        if let Some(note) = self.take_buffered() {
            return Ok(Some(note));
        }
        if self.is_shutdown() {
            return Ok(None);
        }
        let fut = self.recv_until_shutdown();
        match timeout_ms {
            None => fut.await,
            Some(ms) => match timeout(Duration::from_millis(ms), fut).await {
                Ok(res) => res,
                Err(_) => Ok(None),
            },
        }
    }

    async fn recv_until_shutdown(&mut self) -> Result<Option<PgNotification>, WireError> {
        loop {
            if let Some(note) = self.take_buffered() {
                return Ok(Some(note));
            }
            let mut shutdown = self.shutdown.clone();
            let Some(step) = race_shutdown(&mut shutdown, self.read_one_notification()).await
            else {
                return Ok(None);
            };
            match step {
                Ok(note) => return Ok(Some(note)),
                Err(err) if self.auto_reconnect && is_reconnectable_error(&err) => {
                    if !self.reconnect().await? {
                        return Ok(None);
                    }
                }
                Err(err) => return Err(err),
            }
        }
    }

    async fn read_one_notification(&mut self) -> Result<PgNotification, WireError> {
        self.conn.drain_pending_reply().await?;
        loop {
            match self.conn.read_message().await? {
                Message::NotificationResponse(body) => {
                    let reconnected = std::mem::take(&mut self.pending_reconnected);
                    return parse_notification(&body, reconnected);
                }
                Message::ErrorResponse(err) => return Err(crate::conn::parse_pg_error(&err)),
                _ => {}
            }
        }
    }
}
