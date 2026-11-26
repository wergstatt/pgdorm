//! Async connection pool for `PgConn`.

use std::sync::Arc;

use parking_lot::Mutex;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::PgCapabilities;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::config::PgConfig;
use crate::conn::PgConn;
use crate::error::WireError;
use crate::row::QueryResult;

struct PoolInner {
    config: PgConfig,
    idle: Mutex<Vec<PgConn>>,
    permits: Arc<Semaphore>,
    capabilities: PgCapabilities,
}

#[derive(Clone)]
pub struct PgPool {
    inner: Arc<PoolInner>,
}

struct PooledConn {
    conn: Option<PgConn>,
    inner: Arc<PoolInner>,
    _permit: OwnedSemaphorePermit,
}

impl Drop for PooledConn {
    fn drop(&mut self) {
        if let Some(conn) = self.conn.take() {
            self.inner.idle.lock().push(conn);
        }
    }
}

impl PgPool {
    pub async fn connect(config: PgConfig, max_size: usize) -> Result<Self, WireError> {
        let max_size = max_size.max(1);
        // Eagerly establish one connection to validate auth and PG 18+ capabilities
        let first = PgConn::connect(&config).await?;
        let capabilities = first.capabilities();
        Ok(Self {
            inner: Arc::new(PoolInner {
                config,
                idle: Mutex::new(vec![first]),
                permits: Arc::new(Semaphore::new(max_size)),
                capabilities,
            }),
        })
    }

    pub fn capabilities(&self) -> PgCapabilities {
        self.inner.capabilities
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
        let res = conn.query_compiled(query).await;
        if matches!(res, Err(WireError::Io(_) | WireError::Protocol(_))) {
            guard.conn.take();
        }
        res
    }
}
