//! Connection acquisition, RAII `PooledConn` guard, idle eviction, and stale-reused retries.

use std::future::Future;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Instant;

use tokio::sync::{OwnedSemaphorePermit, TryAcquireError};

use crate::conn::{spawn_cancel_request, spawn_terminate, PgConn};
use crate::error::WireError;
use crate::pool::{PgPool, PoolInner};

struct WaiterGuard<'a>(&'a AtomicUsize);

impl Drop for WaiterGuard<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

pub(crate) struct PooledConn {
    conn: Option<PgConn>,
    inner: Arc<PoolInner>,
    _permit: OwnedSemaphorePermit,
    wait_us: u64,
    reused: bool,
}

impl PooledConn {
    pub(crate) fn conn_ref(&self) -> Option<&PgConn> {
        self.conn.as_ref()
    }

    pub(crate) fn conn_mut(&mut self) -> Option<&mut PgConn> {
        self.conn.as_mut()
    }

    pub(crate) fn conn_or_err(&mut self) -> Result<&mut PgConn, WireError> {
        self.conn
            .as_mut()
            .ok_or_else(|| WireError::Protocol("pool connection closed".into()))
    }

    fn bytes_read(&self) -> usize {
        self.conn.as_ref().map_or(0, |c| c.bytes_read_counter)
    }

    fn bytes_written(&self) -> usize {
        self.conn.as_ref().map_or(0, |c| c.bytes_written_counter)
    }

    fn close_conn(&self, conn: PgConn) {
        if conn.is_in_flight() {
            if let Some((addr, pid, key)) = conn.cancel_info() {
                spawn_cancel_request(addr, pid, key);
            }
        } else {
            spawn_terminate(conn);
        }
        self.inner
            .counters
            .connections_closed
            .fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn discard(&mut self) {
        if let Some(conn) = self.conn.take() {
            self.close_conn(conn);
        }
    }

    pub(crate) fn discard_if_transport_err(&mut self, err: &WireError) {
        if matches!(
            err,
            WireError::Io(_)
                | WireError::Protocol(_)
                | WireError::ClientTimeout(_)
                | WireError::OutcomeUnknown(_)
        ) {
            self.discard();
        }
    }

    pub(crate) fn take_wait_us(&mut self) -> u64 {
        std::mem::take(&mut self.wait_us)
    }
}

impl Drop for PooledConn {
    fn drop(&mut self) {
        if let Some(mut conn) = self.conn.take() {
            let current_gen = self.inner.generation.load(Ordering::Acquire);
            if conn.is_idle() && !self.inner.is_conn_stale(&conn, false, current_gen) {
                conn.shrink_buffers_if_large();
                conn.touch_used();
                self.inner.idle.lock().push(conn);
            } else {
                // Non-idle, expired, drained, query-capped, or in-flight connections are closed
                // instead of poisoning or bloating the pool.
                self.close_conn(conn);
            }
        }
    }
}

impl PgPool {
    pub(crate) async fn acquire(&self) -> Result<PooledConn, WireError> {
        self.acquire_inner(true).await
    }

    async fn acquire_fresh(&self) -> Result<PooledConn, WireError> {
        self.acquire_inner(false).await
    }

    async fn acquire_inner(&self, allow_idle: bool) -> Result<PooledConn, WireError> {
        let started = Instant::now();
        if self.inner.permits.is_closed() {
            return Err(WireError::Protocol("pool closed".into()));
        }
        let permit = match Arc::clone(&self.inner.permits).try_acquire_owned() {
            Ok(p) => p,
            Err(TryAcquireError::Closed) => {
                return Err(WireError::Protocol("pool closed".into()));
            }
            Err(TryAcquireError::NoPermits) => {
                let _waiter_guard = if let Some(max_w) = self.inner.config.max_waiting {
                    let prev = self.inner.waiters.fetch_add(1, Ordering::AcqRel);
                    let guard = WaiterGuard(&self.inner.waiters);
                    if prev >= max_w {
                        return Err(WireError::TooManyWaiters(max_w));
                    }
                    Some(guard)
                } else {
                    None
                };
                let permit_fut = Arc::clone(&self.inner.permits).acquire_owned();
                match self.inner.config.acquire_timeout {
                    Some(dur) => tokio::time::timeout(dur, permit_fut)
                        .await
                        .map_err(|_| WireError::AcquireTimeout(dur))?
                        .map_err(|_| WireError::Protocol("pool closed".into()))?,
                    None => permit_fut
                        .await
                        .map_err(|_| WireError::Protocol("pool closed".into()))?,
                }
            }
        };

        let current_gen = self.inner.generation.load(Ordering::Acquire);
        let mut chosen: Option<PgConn> = None;
        if allow_idle {
            loop {
                let candidate = self.inner.idle.lock().pop();
                let Some(mut c) = candidate else {
                    break;
                };
                let stale = self.inner.is_conn_stale(&c, true, current_gen);
                let closed = !stale && c.stream_is_closed_or_dirty();
                if stale
                    || closed
                    || (self.inner.config.test_before_acquire && c.ping().await.is_err())
                {
                    if stale && !closed {
                        spawn_terminate(c);
                    }
                    self.inner
                        .counters
                        .connections_closed
                        .fetch_add(1, Ordering::Relaxed);
                    continue;
                }
                chosen = Some(c);
                break;
            }
        }
        let reused = chosen.is_some();
        let conn = match chosen {
            Some(c) => c,
            None => {
                let mut c = PgConn::connect(&self.inner.config).await?;
                c.set_pool_id(self.inner.pool_id);
                if let Some(hook) = &self.inner.after_connect {
                    c = hook(c).await?;
                }
                c.set_generation(current_gen);
                self.inner
                    .counters
                    .connections_opened
                    .fetch_add(1, Ordering::Relaxed);
                c
            }
        };
        let wait_us = started.elapsed().as_micros() as u64;
        self.inner
            .counters
            .acquire_wait_us_total
            .fetch_add(wait_us, Ordering::Relaxed);
        Ok(PooledConn {
            conn: Some(conn),
            inner: Arc::clone(&self.inner),
            _permit: permit,
            wait_us,
            reused,
        })
    }

    pub(crate) async fn with_conn<T, F, Fut>(&self, op: F) -> Result<T, WireError>
    where
        F: FnOnce(PooledConn) -> Fut,
        Fut: Future<Output = (PooledConn, Result<T, WireError>)>,
    {
        let guard = self.acquire().await?;
        let (mut guard, res) = op(guard).await;
        if let Err(ref err) = res {
            guard.discard_if_transport_err(err);
        }
        res
    }

    pub(crate) async fn with_reused_retry<T, F, Fut>(
        &self,
        retry_safe: bool,
        mut op: F,
    ) -> Result<T, WireError>
    where
        F: FnMut(PooledConn) -> Fut,
        Fut: Future<Output = (PooledConn, Result<T, WireError>)>,
    {
        let guard = self.acquire().await?;
        let was_reused = guard.reused;
        let bytes_read_before = guard.bytes_read();
        let bytes_written_before = guard.bytes_written();
        let (mut guard, res) = op(guard).await;
        if let Err(ref err) = res {
            let no_reply = guard.bytes_read() == bytes_read_before;
            let did_write = guard.bytes_written() > bytes_written_before;
            guard.discard_if_transport_err(err);
            if err.is_transport_closed() && no_reply {
                if was_reused && (retry_safe || !did_write) {
                    drop(guard);
                    let fresh = self.acquire_fresh().await?;
                    let (mut fresh, res2) = op(fresh).await;
                    if let Err(ref e2) = res2 {
                        fresh.discard_if_transport_err(e2);
                    }
                    return res2;
                }
                if !retry_safe && did_write {
                    return Err(WireError::OutcomeUnknown(format!(
                        "connection closed after sending write before PostgreSQL replied ({err}); \
                         the statement may have already committed"
                    )));
                }
            }
        }
        res
    }
}
