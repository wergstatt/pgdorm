//! Async connection pool for `PgConn` with lock-free `PoolCounters` & telemetry/trace hooks.

mod acquire;
mod exec;

use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;

use parking_lot::Mutex;
use pgdorm_ir::PgCapabilities;
use tokio::sync::{watch, Semaphore};

use crate::config::{PgConfig, PoolMode};
use crate::conn::{apply_pooler_search_path, spawn_terminate, PgConn};
use crate::error::WireError;
use crate::listen::PgListener;
use crate::observer::{FlushHooks, PoolCounters, PoolStatsSnapshot, TelemetrySink, TraceRecorder};
use crate::tx::{PgTx, TxOptions};

pub(crate) use acquire::PooledConn;
pub(crate) use exec::retry_unknown_oid_selects;

pub type AfterConnectHook = Arc<
    dyn Fn(PgConn) -> Pin<Box<dyn Future<Output = Result<PgConn, WireError>> + Send>> + Send + Sync,
>;

static NEXT_POOL_ID: AtomicUsize = AtomicUsize::new(1);

struct PoolInner {
    config: PgConfig,
    pool_id: usize,
    max_size: usize,
    idle: Mutex<Vec<PgConn>>,
    permits: Arc<Semaphore>,
    waiters: AtomicUsize,
    generation: AtomicU64,
    capabilities: PgCapabilities,
    server_version: String,
    tls_active: bool,
    channel_binding_used: bool,
    observer: Mutex<Option<TraceRecorder>>,
    telemetry: Mutex<Option<TelemetrySink>>,
    counters: Arc<PoolCounters>,
    after_connect: Option<AfterConnectHook>,
    shutdown_tx: watch::Sender<bool>,
}

impl PoolInner {
    fn is_conn_stale(&self, conn: &PgConn, check_idle_timeout: bool, current_gen: u64) -> bool {
        let lifetime_expired = self
            .config
            .max_lifetime
            .is_some_and(|lt| conn.created_at().elapsed() >= lt);
        let idle_expired = check_idle_timeout
            && self
                .config
                .idle_timeout
                .is_some_and(|it| conn.last_used_at().elapsed() >= it);
        let query_capped = self
            .config
            .max_queries
            .is_some_and(|mq| conn.queries_executed() >= mq);
        let drained = conn.generation() < current_gen;
        lifetime_expired || idle_expired || query_capped || drained
    }

    fn clear_idle(&self) {
        let conns: Vec<PgConn> = {
            let mut idle = self.idle.lock();
            std::mem::take(&mut *idle)
        };
        let closed = conns.len() as u64;
        if closed > 0 {
            self.counters
                .connections_closed
                .fetch_add(closed, Ordering::Relaxed);
            for conn in conns {
                spawn_terminate(conn);
            }
        }
    }
}

#[derive(Clone)]
pub struct PgPool {
    inner: Arc<PoolInner>,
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
        if max_size == 0 {
            return Err(WireError::Protocol("max_size must be >= 1".into()));
        }
        if config.prepare_threshold == 0 {
            return Err(WireError::Protocol("prepare_threshold must be >= 1".into()));
        }
        if config.stmt_cache_capacity == 0
            || config.stmt_cache_capacity > crate::config::MAX_STMT_CACHE_CAPACITY
        {
            return Err(WireError::Protocol(format!(
                "stmt_cache_capacity must be between 1 and {}",
                crate::config::MAX_STMT_CACHE_CAPACITY
            )));
        }
        if config.pool_mode == PoolMode::Transaction && after_connect.is_some() {
            return Err(WireError::Protocol(
                "after_connect is incompatible with pool_mode='transaction'".into(),
            ));
        }
        let pool_id = NEXT_POOL_ID.fetch_add(1, Ordering::Relaxed);
        let mut first = PgConn::connect(&config).await?;
        first.set_pool_id(pool_id);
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
        let (shutdown_tx, _) = watch::channel(false);
        Ok(Self {
            inner: Arc::new(PoolInner {
                config,
                pool_id,
                max_size,
                idle: Mutex::new(vec![first]),
                permits: Arc::new(Semaphore::new(max_size)),
                waiters: AtomicUsize::new(0),
                generation: AtomicU64::new(0),
                capabilities,
                server_version,
                tls_active,
                channel_binding_used,
                observer: Mutex::new(None),
                telemetry: Mutex::new(None),
                counters,
                after_connect,
                shutdown_tx,
            }),
        })
    }

    pub fn pool_id(&self) -> usize {
        self.inner.pool_id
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

    /// Gracefully retire all currently idle and in-use connections (e.g. after migrations or failover).
    pub fn drain(&self) {
        self.inner.generation.fetch_add(1, Ordering::AcqRel);
        self.inner.clear_idle();
    }

    pub fn close(&self) {
        let _ = self.inner.shutdown_tx.send(true);
        self.inner.permits.close();
        self.inner.clear_idle();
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
            wall_us_total: c.wall_us_total.load(Ordering::Relaxed),
        }
    }

    pub(crate) fn flush_hooks(
        &self,
        pool_wait_us: u64,
        extra_traces: &[TraceRecorder],
    ) -> FlushHooks {
        let mut traces = Vec::with_capacity(extra_traces.len() + 1);
        if let Some(obs) = self.inner.observer.lock().clone() {
            traces.push(obs);
        }
        traces.extend(extra_traces.iter().cloned());
        FlushHooks {
            traces,
            telemetry: self.inner.telemetry.lock().clone(),
            counters: Some(Arc::clone(&self.inner.counters)),
            pool_wait_us,
        }
    }

    /// Probe on a single connection whether `BackendKeyData.pid` differs from `pg_backend_pid()`,
    /// indicating a connection pooler (e.g. PgBouncer) sits between the client and PostgreSQL.
    pub async fn probe_pooler_pid(&self) -> Result<Option<(i32, i32)>, WireError> {
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => conn.probe_pooler_pid().await,
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Open a dedicated `LISTEN` connection subscribed to `channels` (direct or session mode).
    pub async fn listen(
        &self,
        channels: &[String],
        auto_reconnect: bool,
    ) -> Result<PgListener, WireError> {
        PgListener::connect_with_options(
            self.config(),
            channels,
            auto_reconnect,
            Some(self.inner.shutdown_tx.subscribe()),
        )
        .await
    }

    pub async fn begin(&self, mut options: TxOptions) -> Result<PgTx, WireError> {
        if options.deferrable
            && (options.isolation != Some(crate::tx::IsolationLevel::Serializable)
                || !options.read_only)
        {
            return Err(WireError::Protocol(
                "deferrable=true requires isolation=SERIALIZABLE and read_only=true".into(),
            ));
        }
        apply_pooler_search_path(self.config(), &mut options);
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us(), &[]);
        Ok(PgTx::new(guard, hooks, options, self.pool_id()))
    }
}
