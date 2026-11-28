//! Async connection pool for `PgConn` with lock-free `PoolCounters` & telemetry/trace hooks.

use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Instant;

use arrow_array::RecordBatch;
use arrow_schema::Schema;
use parking_lot::Mutex;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::{PgCapabilities, PgType};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::config::{PgConfig, PoolMode};
use crate::conn::{spawn_cancel_request, PgConn};
use crate::error::WireError;
use crate::listen::PgListener;
use crate::observer::{FlushHooks, PoolCounters, PoolStatsSnapshot, TelemetrySink, TraceRecorder};
use crate::row::QueryResult;
use crate::tx::{control_query, set_local_statement_timeout_query, PgTx, TxOptions};

pub type AfterConnectHook = Arc<
    dyn Fn(PgConn) -> Pin<Box<dyn Future<Output = Result<PgConn, WireError>> + Send>> + Send + Sync,
>;

struct PoolInner {
    config: PgConfig,
    max_size: usize,
    idle: Mutex<Vec<PgConn>>,
    permits: Arc<Semaphore>,
    capabilities: PgCapabilities,
    server_version: String,
    tls_active: bool,
    channel_binding_used: bool,
    observer: Mutex<Option<TraceRecorder>>,
    telemetry: Mutex<Option<TelemetrySink>>,
    counters: Arc<PoolCounters>,
    after_connect: Option<AfterConnectHook>,
}

#[derive(Clone)]
pub struct PgPool {
    inner: Arc<PoolInner>,
}

pub(crate) struct PooledConn {
    conn: Option<PgConn>,
    inner: Arc<PoolInner>,
    _permit: OwnedSemaphorePermit,
    wait_us: u64,
}

impl PooledConn {
    pub(crate) fn conn_mut(&mut self) -> Option<&mut PgConn> {
        self.conn.as_mut()
    }

    pub(crate) fn discard(&mut self) {
        if let Some(conn) = self.conn.take() {
            if conn.is_in_flight() {
                if let Some((addr, pid, key)) = conn.cancel_info() {
                    spawn_cancel_request(addr, pid, key);
                }
            }
            self.inner
                .counters
                .connections_closed
                .fetch_add(1, Ordering::Relaxed);
        }
    }

    pub(crate) fn take_wait_us(&mut self) -> u64 {
        std::mem::take(&mut self.wait_us)
    }
}

impl Drop for PooledConn {
    fn drop(&mut self) {
        if let Some(mut conn) = self.conn.take() {
            let expired = self
                .inner
                .config
                .max_lifetime
                .is_some_and(|lt| conn.created_at().elapsed() >= lt);
            if conn.is_idle() && !expired {
                conn.touch_used();
                self.inner.idle.lock().push(conn);
            } else {
                // Non-idle, expired, or in-flight connections (e.g. unclosed manual BEGIN, failed tx 'E',
                // or cancelled async task mid-pipeline) are closed instead of poisoning the pool.
                if conn.is_in_flight() {
                    if let Some((host, pid, key)) = conn.cancel_info() {
                        spawn_cancel_request(host, pid, key);
                    }
                }
                self.inner
                    .counters
                    .connections_closed
                    .fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

impl PgPool {
    pub async fn connect(config: PgConfig, max_size: usize) -> Result<Self, WireError> {
        Self::connect_with_hook(config, max_size, None).await
    }

    pub async fn connect_with_hook(
        config: PgConfig,
        max_size: usize,
        after_connect: Option<AfterConnectHook>,
    ) -> Result<Self, WireError> {
        let max_size = max_size.max(1);
        let mut first = PgConn::connect(&config).await?;
        if let Some(hook) = &after_connect {
            first = hook(first).await?;
        }
        first.touch_used();
        let capabilities = first.capabilities();
        let server_version = first.server_version().to_owned();
        let tls_active = first.tls_active();
        let channel_binding_used = first.channel_binding_used();
        let counters = Arc::new(PoolCounters::default());
        counters.connections_opened.fetch_add(1, Ordering::Relaxed);
        Ok(Self {
            inner: Arc::new(PoolInner {
                config,
                max_size,
                idle: Mutex::new(vec![first]),
                permits: Arc::new(Semaphore::new(max_size)),
                capabilities,
                server_version,
                tls_active,
                channel_binding_used,
                observer: Mutex::new(None),
                telemetry: Mutex::new(None),
                counters,
                after_connect,
            }),
        })
    }

    pub fn capabilities(&self) -> PgCapabilities {
        self.inner.capabilities
    }

    pub fn server_version(&self) -> &str {
        &self.inner.server_version
    }

    pub fn tls_active(&self) -> bool {
        self.inner.tls_active
    }

    pub fn channel_binding_used(&self) -> bool {
        self.inner.channel_binding_used
    }

    pub fn config(&self) -> &PgConfig {
        &self.inner.config
    }

    pub fn pool_mode(&self) -> PoolMode {
        self.inner.config.pool_mode
    }

    pub fn prepared_statements(&self) -> bool {
        self.inner.config.prepared_statements
    }

    pub fn close(&self) {
        self.inner.permits.close();
        let mut idle = self.inner.idle.lock();
        let closed = idle.len() as u64;
        idle.clear();
        if closed > 0 {
            self.inner
                .counters
                .connections_closed
                .fetch_add(closed, Ordering::Relaxed);
        }
    }

    /// Attach or detach a `TraceRecorder` for exact RTT & SQL statement tracing.
    pub fn set_observer(&self, observer: Option<TraceRecorder>) -> Option<TraceRecorder> {
        std::mem::replace(&mut *self.inner.observer.lock(), observer)
    }

    /// Attach or detach a persistent `TelemetrySink` for structured logging / OTel spans.
    pub fn set_telemetry_sink(&self, sink: Option<TelemetrySink>) -> Option<TelemetrySink> {
        std::mem::replace(&mut *self.inner.telemetry.lock(), sink)
    }

    /// Point-in-time snapshot of pool connections and execution counters.
    pub fn stats(&self) -> PoolStatsSnapshot {
        let idle = self.inner.idle.lock().len();
        let available = self.inner.permits.available_permits();
        let in_use = self.inner.max_size.saturating_sub(available);
        let c = &self.inner.counters;
        PoolStatsSnapshot {
            max_size: self.inner.max_size,
            connections_idle: idle,
            connections_in_use: in_use,
            connections_opened: c.connections_opened.load(Ordering::Relaxed),
            connections_closed: c.connections_closed.load(Ordering::Relaxed),
            queries_executed: c.queries_executed.load(Ordering::Relaxed),
            rtts_total: c.rtts_total.load(Ordering::Relaxed),
            prepared_hits: c.prepared_hits.load(Ordering::Relaxed),
            prepared_misses: c.prepared_misses.load(Ordering::Relaxed),
            errors_total: c.errors_total.load(Ordering::Relaxed),
            acquire_wait_us_total: c.acquire_wait_us_total.load(Ordering::Relaxed),
        }
    }

    pub(crate) fn flush_hooks(&self, pool_wait_us: u64) -> FlushHooks {
        FlushHooks {
            trace: self.inner.observer.lock().clone(),
            telemetry: self.inner.telemetry.lock().clone(),
            counters: Some(Arc::clone(&self.inner.counters)),
            pool_wait_us,
        }
    }

    pub(crate) async fn acquire(&self) -> Result<PooledConn, WireError> {
        let started = Instant::now();
        let permit_fut = Arc::clone(&self.inner.permits).acquire_owned();
        let permit = match self.inner.config.acquire_timeout {
            Some(dur) => tokio::time::timeout(dur, permit_fut)
                .await
                .map_err(|_| WireError::AcquireTimeout(dur))?
                .map_err(|_| WireError::Protocol("pool closed".into()))?,
            None => permit_fut
                .await
                .map_err(|_| WireError::Protocol("pool closed".into()))?,
        };

        let mut chosen: Option<PgConn> = None;
        loop {
            let candidate = self.inner.idle.lock().pop();
            let Some(mut c) = candidate else {
                break;
            };
            let lifetime_expired = self
                .inner
                .config
                .max_lifetime
                .is_some_and(|lt| c.created_at().elapsed() >= lt);
            let idle_expired = self
                .inner
                .config
                .idle_timeout
                .is_some_and(|it| c.last_used_at().elapsed() >= it);
            if lifetime_expired || idle_expired {
                self.inner
                    .counters
                    .connections_closed
                    .fetch_add(1, Ordering::Relaxed);
                continue;
            }
            if self.inner.config.test_before_acquire && c.ping().await.is_err() {
                self.inner
                    .counters
                    .connections_closed
                    .fetch_add(1, Ordering::Relaxed);
                continue;
            }
            chosen = Some(c);
            break;
        }
        let conn = match chosen {
            Some(c) => c,
            None => {
                let mut c = PgConn::connect(&self.inner.config).await?;
                if let Some(hook) = &self.inner.after_connect {
                    c = hook(c).await?;
                }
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
        })
    }

    pub async fn execute_simple(&self, sql: &str) -> Result<(), WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let res = conn.execute_simple(sql).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }

    pub async fn query_compiled(&self, query: &CompiledQuery) -> Result<QueryResult, WireError> {
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us());
        let conn = guard.conn.as_mut().unwrap();
        let res = if let Some(ms) = query.statement_timeout_ms {
            let batch = [
                control_query("BEGIN".to_string()),
                set_local_statement_timeout_query(ms),
                query.clone(),
                control_query("COMMIT".to_string()),
            ];
            let pipe_res = conn.query_pipeline(&batch, &hooks).await;
            match pipe_res {
                Ok(mut results) => Ok(results.remove(2)),
                Err(err) => {
                    if conn.tx_status() == b'E' || conn.tx_status() == b'T' {
                        let _ = conn.execute_simple("ROLLBACK").await;
                    }
                    Err(err)
                }
            }
        } else {
            conn.query_compiled(query, &hooks).await
        };
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }

    pub async fn query_pipeline(
        &self,
        queries: &[CompiledQuery],
    ) -> Result<Vec<QueryResult>, WireError> {
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us());
        let conn = guard.conn.as_mut().unwrap();
        let res = conn.query_pipeline(queries, &hooks).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }

    pub async fn explain_compiled(
        &self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
    ) -> Result<String, WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let res = conn
            .explain_compiled(query, disable_seqscan, analyze, buffers)
            .await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }

    /// Stream `COPY (...) TO STDOUT (FORMAT BINARY)` into chunked Arrow `RecordBatch`es.
    pub async fn copy_to_arrow(
        &self,
        copy_sql: &str,
        columns: &[(String, PgType)],
        batch_size: usize,
    ) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let res = conn.copy_to_arrow(copy_sql, columns, batch_size).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }

    /// Stream Arrow `RecordBatch`es into PostgreSQL via `COPY ... FROM STDIN`.
    pub async fn copy_from_arrow(
        &self,
        copy_sql: &str,
        col_types: &[PgType],
        batches: &[RecordBatch],
        text_format: bool,
        requires_pg19: bool,
    ) -> Result<u64, WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let res = conn
            .copy_from_arrow(copy_sql, col_types, batches, text_format, requires_pg19)
            .await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }

    /// Open a dedicated `LISTEN` connection subscribed to `channels` (direct mode only).
    pub async fn listen(&self, channels: &[String]) -> Result<PgListener, WireError> {
        PgListener::connect(&self.inner.config, channels).await
    }

    /// Acquire a pinned connection and start a `PgTx` (lazy `BEGIN` + 0-RTT `local_settings`).
    pub async fn begin(&self, options: TxOptions) -> Result<PgTx, WireError> {
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us());
        Ok(PgTx::new(guard, hooks, options))
    }
}
