//! Async connection pool for `PgConn` with lock-free `PoolCounters` & telemetry/trace hooks.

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
use crate::conn::PgConn;
use crate::error::WireError;
use crate::listen::PgListener;
use crate::observer::{FlushHooks, PoolCounters, PoolStatsSnapshot, TelemetrySink, TraceRecorder};
use crate::row::QueryResult;
use crate::tx::{PgTx, TxOptions};

struct PoolInner {
    config: PgConfig,
    max_size: usize,
    idle: Mutex<Vec<PgConn>>,
    permits: Arc<Semaphore>,
    capabilities: PgCapabilities,
    observer: Mutex<Option<TraceRecorder>>,
    telemetry: Mutex<Option<TelemetrySink>>,
    counters: Arc<PoolCounters>,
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
        if self.conn.take().is_some() {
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
        if let Some(conn) = self.conn.take() {
            if conn.is_idle() {
                self.inner.idle.lock().push(conn);
            } else {
                // Non-idle connections (e.g. unclosed manual BEGIN, failed tx 'E', or
                // cancelled async task mid-transaction) are closed instead of poisoning the pool.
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
        let max_size = max_size.max(1);
        let first = PgConn::connect(&config).await?;
        let capabilities = first.capabilities();
        let counters = Arc::new(PoolCounters::default());
        counters.connections_opened.fetch_add(1, Ordering::Relaxed);
        Ok(Self {
            inner: Arc::new(PoolInner {
                config,
                max_size,
                idle: Mutex::new(vec![first]),
                permits: Arc::new(Semaphore::new(max_size)),
                capabilities,
                observer: Mutex::new(None),
                telemetry: Mutex::new(None),
                counters,
            }),
        })
    }

    pub fn capabilities(&self) -> PgCapabilities {
        self.inner.capabilities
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
        let permit = Arc::clone(&self.inner.permits)
            .acquire_owned()
            .await
            .map_err(|_| WireError::Protocol("pool closed".into()))?;

        let existing = self.inner.idle.lock().pop();
        let conn = match existing {
            Some(c) => c,
            None => {
                let c = PgConn::connect(&self.inner.config).await?;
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
        let res = conn.query_compiled(query, &hooks).await;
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

    /// Execute a raw parameterized-free query returning decoded rows (e.g. `pg_stat_statements`).
    pub async fn query_raw(&self, sql: &str) -> Result<QueryResult, WireError> {
        let q = CompiledQuery {
            sql: sql.to_string(),
            shape_hash: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            is_safe_to_cache_prepared: false,
            requires_pg19: false,
            temp_init_key: None,
            op_tag: None,
        };
        let mut guard = self.acquire().await?;
        let no_hooks = FlushHooks::default();
        let conn = guard.conn.as_mut().unwrap();
        let res = conn.query_compiled(&q, &no_hooks).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.discard();
        }
        res
    }
}
