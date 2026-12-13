//! Loopback PostgreSQL v3 wire coverage proxy (`WireCoverageProxy`).

pub(crate) mod catalog;
pub(crate) mod extended;
pub(crate) mod frame;
pub(crate) mod probe_exec;
pub(crate) mod session;
pub(crate) mod simple;
pub(crate) mod store;

use std::net::SocketAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use parking_lot::RwLock;
use pgdorm_compiler::SchemaNullability;
use tokio::net::TcpListener;
use tokio::sync::Mutex as AsyncMutex;
use tokio::task::{AbortHandle, JoinHandle, JoinSet};

use crate::cov_proxy::catalog::load_catalog_via_config;
use crate::cov_proxy::frame::rewrite_proxy_dsn;
use crate::cov_proxy::session::{handle_client, ProxyShared};
use crate::cov_proxy::store::CoverageStore;
pub use crate::cov_proxy::store::{ProxyQuerySnapshot, ProxyStats};
use pgdorm_wire::config::PgConfig;
use pgdorm_wire::error::WireError;

/// Configuration for `WireCoverageProxy::start`.
#[derive(Debug, Clone)]
pub struct ProxyConfig {
    pub upstream: PgConfig,
    pub upstream_dsn: String,
    pub listen_host: String,
    pub listen_port: u16,
    pub include_pg_catalog: bool,
    pub capture_probe_sql: bool,
    pub schema_override: Option<SchemaNullability>,
}

impl ProxyConfig {
    pub fn from_dsn(upstream_dsn: &str) -> Result<Self, WireError> {
        let upstream = PgConfig::from_dsn(upstream_dsn, None)?;
        Ok(Self {
            upstream,
            upstream_dsn: upstream_dsn.to_owned(),
            listen_host: "127.0.0.1".to_owned(),
            listen_port: 0,
            include_pg_catalog: false,
            capture_probe_sql: false,
            schema_override: None,
        })
    }
}

/// Running multi-connection Tokio PG v3 loopback coverage proxy.
pub struct WireCoverageProxy {
    listen_addr: SocketAddr,
    rewritten_dsn: String,
    shared: Arc<ProxyShared>,
    accept_handle: AsyncMutex<Option<JoinHandle<()>>>,
    accept_abort: AbortHandle,
    client_tasks: Arc<AsyncMutex<JoinSet<()>>>,
}

impl WireCoverageProxy {
    /// Start listening on `config.listen_host:config.listen_port` and load initial `pg_catalog` metadata.
    pub async fn start(config: ProxyConfig) -> Result<Self, WireError> {
        let initial_schema = load_catalog_via_config(
            &config.upstream,
            config.schema_override.as_ref(),
            config.include_pg_catalog,
        )
        .await?;
        let bind_addr = format!("{}:{}", config.listen_host, config.listen_port);
        let listener = TcpListener::bind(&bind_addr).await?;
        let listen_addr = listener.local_addr()?;
        let rewritten_dsn = rewrite_proxy_dsn(
            &config.upstream_dsn,
            &config.listen_host,
            listen_addr.port(),
        )?;

        let shared = Arc::new(ProxyShared {
            config,
            store: Arc::new(CoverageStore::new()),
            schema: Arc::new(RwLock::new(Arc::new(initial_schema))),
            schema_epoch: AtomicU64::new(0),
        });

        let client_tasks: Arc<AsyncMutex<JoinSet<()>>> = Arc::new(AsyncMutex::new(JoinSet::new()));
        let loop_shared = Arc::clone(&shared);
        let loop_clients = Arc::clone(&client_tasks);
        let accept_handle = tokio::spawn(async move {
            while let Ok((stream, _peer)) = listener.accept().await {
                let conn_shared = Arc::clone(&loop_shared);
                let mut set = loop_clients.lock().await;
                while set.try_join_next().is_some() {}
                set.spawn(async move {
                    handle_client(stream, conn_shared).await;
                });
            }
        });
        let accept_abort = accept_handle.abort_handle();

        Ok(Self {
            listen_addr,
            rewritten_dsn,
            shared,
            accept_handle: AsyncMutex::new(Some(accept_handle)),
            accept_abort,
            client_tasks,
        })
    }

    pub const fn listen_addr(&self) -> SocketAddr {
        self.listen_addr
    }

    pub fn proxy_dsn(&self) -> &str {
        &self.rewritten_dsn
    }

    pub fn snapshot(&self) -> Vec<ProxyQuerySnapshot> {
        self.shared.store.snapshot()
    }

    pub fn stats(&self) -> ProxyStats {
        self.shared.store.stats()
    }

    pub fn reset(&self) {
        self.shared.store.reset();
    }

    pub async fn refresh_catalog(&self) -> Result<(), WireError> {
        let refreshed = load_catalog_via_config(
            &self.shared.config.upstream,
            self.shared.config.schema_override.as_ref(),
            self.shared.config.include_pg_catalog,
        )
        .await?;
        *self.shared.schema.write() = Arc::new(refreshed);
        self.shared.schema_epoch.fetch_add(1, Ordering::Release);
        self.shared.store.inc_ddl_refresh();
        Ok(())
    }

    /// Idempotently stop accepting new connections and cleanly abort/reap all active client tasks
    /// while keeping `snapshot()` and `stats()` readable.
    pub async fn stop(&self) -> Result<(), WireError> {
        if let Some(handle) = self.accept_handle.lock().await.take() {
            handle.abort();
            let _ = handle.await;
        }
        let mut set = self.client_tasks.lock().await;
        set.abort_all();
        while set.join_next().await.is_some() {}
        Ok(())
    }

    pub async fn shutdown(self) -> Result<(), WireError> {
        self.stop().await
    }
}

impl Drop for WireCoverageProxy {
    fn drop(&mut self) {
        self.accept_abort.abort();
        if let Ok(mut set) = self.client_tasks.try_lock() {
            set.abort_all();
        }
    }
}
