//! Async connection pool for `PgConn` with optional `TraceRecorder` observer.

use std::sync::Arc;

use parking_lot::Mutex;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::PgCapabilities;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::config::{PgConfig, PoolMode};
use crate::conn::PgConn;
use crate::error::WireError;
use crate::observer::TraceRecorder;
use crate::row::QueryResult;
use crate::tx::{PgTx, TxOptions};

struct PoolInner {
    config: PgConfig,
    idle: Mutex<Vec<PgConn>>,
    permits: Arc<Semaphore>,
    capabilities: PgCapabilities,
    observer: Mutex<Option<TraceRecorder>>,
}

#[derive(Clone)]
pub struct PgPool {
    inner: Arc<PoolInner>,
}

pub(crate) struct PooledConn {
    conn: Option<PgConn>,
    inner: Arc<PoolInner>,
    _permit: OwnedSemaphorePermit,
}

impl PooledConn {
    pub(crate) fn conn_mut(&mut self) -> Option<&mut PgConn> {
        self.conn.as_mut()
    }

    pub(crate) fn discard(&mut self) {
        self.conn.take();
    }
}

impl Drop for PooledConn {
    fn drop(&mut self) {
        if let Some(conn) = self.conn.take() {
            if conn.is_idle() {
                self.inner.idle.lock().push(conn);
            }
            // Non-idle connections (e.g. unclosed manual BEGIN, failed tx 'E', or
            // cancelled async task mid-transaction) are closed instead of poisoning the pool.
        }
    }
}

impl PgPool {
    pub async fn connect(config: PgConfig, max_size: usize) -> Result<Self, WireError> {
        let max_size = max_size.max(1);
        let first = PgConn::connect(&config).await?;
        let capabilities = first.capabilities();
        Ok(Self {
            inner: Arc::new(PoolInner {
                config,
                idle: Mutex::new(vec![first]),
                permits: Arc::new(Semaphore::new(max_size)),
                capabilities,
                observer: Mutex::new(None),
            }),
        })
    }

    pub fn capabilities(&self) -> PgCapabilities {
        self.inner.capabilities
    }

    pub fn pool_mode(&self) -> PoolMode {
        self.inner.config.pool_mode
    }

    pub fn prepared_statements(&self) -> bool {
        self.inner.config.prepared_statements
    }

    pub fn close(&self) {
        self.inner.permits.close();
        self.inner.idle.lock().clear();
    }

    /// Attach or detach a `TraceRecorder` for exact RTT & SQL statement tracing.
    pub fn set_observer(&self, observer: Option<TraceRecorder>) -> Option<TraceRecorder> {
        std::mem::replace(&mut *self.inner.observer.lock(), observer)
    }

    fn current_observer(&self) -> Option<TraceRecorder> {
        self.inner.observer.lock().clone()
    }

    async fn acquire(&self) -> Result<PooledConn, WireError> {
        let permit = Arc::clone(&self.inner.permits)
            .acquire_owned()
            .await
            .map_err(|_| WireError::Protocol("pool closed".into()))?;

        let existing = self.inner.idle.lock().pop();
        let conn = match existing {
            Some(c) => c,
            None => PgConn::connect(&self.inner.config).await?,
        };
        Ok(PooledConn {
            conn: Some(conn),
            inner: Arc::clone(&self.inner),
            _permit: permit,
        })
    }

    pub async fn execute_simple(&self, sql: &str) -> Result<(), WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let res = conn.execute_simple(sql).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.conn.take();
        }
        res
    }

    pub async fn query_compiled(&self, query: &CompiledQuery) -> Result<QueryResult, WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let obs = self.current_observer();
        let res = conn.query_compiled(query, obs.as_ref()).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.conn.take();
        }
        res
    }

    pub async fn query_pipeline(
        &self,
        queries: &[CompiledQuery],
    ) -> Result<Vec<QueryResult>, WireError> {
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let obs = self.current_observer();
        let res = conn.query_pipeline(queries, obs.as_ref()).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.conn.take();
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
            guard.conn.take();
        }
        res
    }

    /// Acquire a pinned connection and start a `PgTx` (lazy `BEGIN` + 0-RTT `local_settings`).
    pub async fn begin(&self, options: TxOptions) -> Result<PgTx, WireError> {
        let guard = self.acquire().await?;
        Ok(PgTx::new(guard, self.current_observer(), options))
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
        };
        let mut guard = self.acquire().await?;
        let conn = guard.conn.as_mut().unwrap();
        let res = conn.query_compiled(&q, None).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.conn.take();
        }
        res
    }
}
