//! Async connection pool for `PgConn` with lock-free `PoolCounters` & telemetry/trace hooks.

use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Instant;

use arrow_array::RecordBatch;
use arrow_schema::Schema;
use parking_lot::Mutex;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::{PgCapabilities, PgType};
use tokio::sync::{watch, OwnedSemaphorePermit, Semaphore, TryAcquireError};

use crate::codec::is_binary_supported_oid;
use crate::config::{PgConfig, PoolMode};
use crate::conn::pipeline::is_read_only_select_sql;
use crate::conn::probe::{
    standalone_begin_sql, ProbedPipelineError, ProbedQuery, SlotKind, WireProbeOutcome,
};
use crate::conn::{
    apply_pooler_search_path, classify_simple_exec, pooler_search_path_guc,
    requires_pg19_simple_sql, set_local_search_path_query, spawn_cancel_request, spawn_terminate,
    PgConn, SimpleExecMode,
};
use crate::error::WireError;
use crate::listen::PgListener;
use crate::observer::{
    ExecutedStmt, FlushHooks, FlushSummary, PoolCounters, PoolStatsSnapshot, TelemetrySink,
    TraceRecorder,
};
use crate::row::QueryResult;
use crate::tx::{
    control_query, restore_local_statement_timeout_query,
    save_and_set_local_statement_timeout_query, PgTx, TxOptions,
};

pub type AfterConnectHook = Arc<
    dyn Fn(PgConn) -> Pin<Box<dyn Future<Output = Result<PgConn, WireError>> + Send>> + Send + Sync,
>;

struct PoolInner {
    config: PgConfig,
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

struct WaiterGuard<'a>(&'a AtomicUsize);

impl Drop for WaiterGuard<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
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
    reused: bool,
}

impl PooledConn {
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
        if matches!(err, WireError::Io(_) | WireError::Protocol(_)) {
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
        if config.pool_mode == PoolMode::Transaction && after_connect.is_some() {
            return Err(WireError::Protocol(
                "after_connect is incompatible with pool_mode='transaction'".into(),
            ));
        }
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
        let (shutdown_tx, _) = watch::channel(false);
        Ok(Self {
            inner: Arc::new(PoolInner {
                config,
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
                if stale || (self.inner.config.test_before_acquire && c.ping().await.is_err()) {
                    if stale {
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

    pub(crate) async fn with_reused_retry<T, F, Fut>(&self, mut op: F) -> Result<T, WireError>
    where
        F: FnMut(PooledConn) -> Fut,
        Fut: Future<Output = (PooledConn, Result<T, WireError>)>,
    {
        let guard = self.acquire().await?;
        let was_reused = guard.reused;
        let bytes_before = guard.bytes_read();
        let (mut guard, res) = op(guard).await;
        if let Err(ref err) = res {
            let no_reply = guard.bytes_read() == bytes_before;
            guard.discard_if_transport_err(err);
            if was_reused && err.is_transport_closed() && no_reply {
                drop(guard);
                let fresh = self.acquire_fresh().await?;
                let (mut fresh, res2) = op(fresh).await;
                if let Err(ref e2) = res2 {
                    fresh.discard_if_transport_err(e2);
                }
                return res2;
            }
        }
        res
    }
}

impl PgPool {
    pub async fn execute_simple(&self, sql: &str) -> Result<(), WireError> {
        if requires_pg19_simple_sql(sql) && !self.capabilities().is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 DDL feature (REPACK)",
                required_major: 19,
                actual: self.capabilities().server_version_num(),
            });
        }
        let mode = classify_simple_exec(sql);
        let sp = match mode {
            SimpleExecMode::Bare => None,
            SimpleExecMode::Normal => pooler_search_path_guc(self.config()),
        };
        let is_drop_table = sql
            .trim_start()
            .get(..10)
            .is_some_and(|p| p.eq_ignore_ascii_case("DROP TABLE"));
        self.with_reused_retry(|mut guard| {
            let sp = sp.clone();
            async move {
                let hooks = self.flush_hooks(guard.take_wait_us());
                let started = Instant::now();
                let (sent, res) = match guard.conn_or_err() {
                    Ok(conn) => {
                        let (sent, res) = match (mode, sp) {
                            (SimpleExecMode::Normal, Some(sp)) => {
                                let escaped = sp.replace('\'', "''");
                                let sent = format!(
                                    "BEGIN; SELECT set_config('search_path', '{escaped}', true); {sql}; COMMIT;"
                                );
                                let res = conn.execute_simple(&sent).await;
                                (sent, res)
                            }
                            _ => (sql.to_string(), conn.execute_simple(sql).await),
                        };
                        if res.is_err() && (conn.tx_status() == b'E' || conn.tx_status() == b'T') {
                            let _ = conn.execute_simple("ROLLBACK").await;
                        }
                        if res.is_ok() && is_drop_table {
                            conn.clear_temp_initialized();
                            for idle in self.inner.idle.lock().iter_mut() {
                                idle.clear_temp_initialized();
                            }
                        }
                        (sent, res)
                    }
                    Err(e) => (sql.to_string(), Err(e)),
                };
                emit_simple_flush(&hooks, &sent, started, res.as_ref().err());
                (guard, res)
            }
        })
        .await
    }

    async fn exec_batch_on_guard(
        &self,
        guard: &mut PooledConn,
        queries: &[CompiledQuery],
    ) -> Result<Vec<QueryResult>, WireError> {
        let hooks = self.flush_hooks(guard.take_wait_us());
        let sp = pooler_search_path_guc(self.config());
        let any_timeout = queries.iter().any(|q| q.statement_timeout_ms.is_some());
        let conn = guard.conn_or_err()?;
        if sp.is_none() && !any_timeout {
            return conn.query_pipeline(queries, &hooks).await;
        }
        let mut batch = Vec::with_capacity(queries.len() * 3 + 3);
        batch.push(control_query("BEGIN".to_string()));
        if let Some(sp) = sp {
            batch.push(set_local_search_path_query(sp));
        }
        let mut result_indices = Vec::with_capacity(queries.len());
        for q in queries {
            if let Some(ms) = q.statement_timeout_ms {
                batch.push(save_and_set_local_statement_timeout_query(ms));
                result_indices.push(batch.len());
                batch.push(q.clone());
                batch.push(restore_local_statement_timeout_query());
            } else {
                result_indices.push(batch.len());
                batch.push(q.clone());
            }
        }
        batch.push(control_query("COMMIT".to_string()));

        let mut raw = match conn.query_pipeline(&batch, &hooks).await {
            Ok(r) => r,
            Err(err) => {
                if conn.tx_status() == b'E' || conn.tx_status() == b'T' {
                    let _ = conn.execute_simple("ROLLBACK").await;
                }
                if err.is_stale_plan() {
                    conn.query_pipeline(&batch, &hooks).await?
                } else {
                    return Err(err);
                }
            }
        };
        let needs_text_retry = result_indices.iter().enumerate().any(|(qi, &bi)| {
            is_read_only_select_sql(&queries[qi].sql)
                && raw[bi]
                    .columns
                    .iter()
                    .any(|c| c.format == 1 && !is_binary_supported_oid(c.pg_oid))
        });
        if needs_text_retry {
            for (qi, &bi) in result_indices.iter().enumerate() {
                if is_read_only_select_sql(&queries[qi].sql)
                    && raw[bi]
                        .columns
                        .iter()
                        .any(|c| c.format == 1 && !is_binary_supported_oid(c.pg_oid))
                {
                    batch[bi].result_formats = raw[bi]
                        .columns
                        .iter()
                        .map(|c| i16::from(is_binary_supported_oid(c.pg_oid)))
                        .collect();
                }
            }
            raw = conn.query_pipeline(&batch, &hooks).await?;
        }
        Ok(result_indices
            .into_iter()
            .map(|bi| std::mem::take(&mut raw[bi]))
            .collect())
    }

    pub async fn query_compiled(&self, query: &CompiledQuery) -> Result<QueryResult, WireError> {
        self.with_reused_retry(|mut guard| async move {
            let res = self
                .exec_batch_on_guard(&mut guard, std::slice::from_ref(query))
                .await
                .map(|mut v| v.remove(0));
            (guard, res)
        })
        .await
    }

    pub async fn query_pipeline(
        &self,
        queries: &[CompiledQuery],
    ) -> Result<Vec<QueryResult>, WireError> {
        if queries.is_empty() {
            return Ok(Vec::new());
        }
        self.with_reused_retry(|mut guard| async move {
            let res = self.exec_batch_on_guard(&mut guard, queries).await;
            (guard, res)
        })
        .await
    }

    async fn exec_probed_on_guard(
        &self,
        guard: &mut PooledConn,
        items: &[ProbedQuery],
    ) -> Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError> {
        let hooks = self.flush_hooks(guard.take_wait_us());
        let sp = pooler_search_path_guc(self.config());
        let any_timeout = items
            .iter()
            .any(|it| it.query.statement_timeout_ms.is_some());
        let conn = guard.conn_or_err()?;

        let wrapper_kind = if sp.is_some() || any_timeout {
            SlotKind::VisibleControl
        } else {
            SlotKind::WrapperControl
        };
        let mut prefix = vec![(
            control_query(standalone_begin_sql(items).to_owned()),
            wrapper_kind,
        )];
        if let Some(sp_guc) = sp {
            prefix.push((
                set_local_search_path_query(sp_guc),
                SlotKind::VisibleControl,
            ));
        }
        let suffix = vec![(control_query("COMMIT".to_owned()), wrapper_kind)];

        let mut pairs = match conn
            .query_pipeline_with_probes(prefix.clone(), items, suffix.clone(), &hooks, true)
            .await
        {
            Ok(res) => res,
            Err(pe) if pe.error.is_stale_plan() && conn.is_idle() => {
                let (to_close, _, _) = conn.evict_stale_plan_entries(
                    prefix
                        .iter()
                        .map(|(q, _)| q)
                        .chain(items.iter().map(|it| &it.query))
                        .chain(suffix.iter().map(|(q, _)| q)),
                    &pe.error,
                );
                conn.close_evicted_statements(to_close).await;
                conn.query_pipeline_with_probes(prefix, items, suffix, &hooks, true)
                    .await?
            }
            Err(pe) => return Err(pe),
        };
        retry_unknown_oid_selects(conn, items, &mut pairs).await?;
        Ok(pairs)
    }

    /// Execute `items` in a 1-RTT probed pipeline wrapped in a standalone transaction
    /// (`REPEATABLE READ READ ONLY` for unlocked reads, `READ COMMITTED` for DML/locking).
    pub async fn query_pipeline_with_probes(
        &self,
        items: &[ProbedQuery],
    ) -> Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError> {
        if items.is_empty() {
            return Ok(Vec::new());
        }
        let partial = Arc::new(Mutex::new(Vec::new()));
        let partial_ref = Arc::clone(&partial);
        let res = self
            .with_reused_retry(|mut guard| {
                let partial_slot = Arc::clone(&partial_ref);
                async move {
                    let res = match self.exec_probed_on_guard(&mut guard, items).await {
                        Ok(pairs) => Ok(pairs),
                        Err(pe) => {
                            *partial_slot.lock() = pe.completed_probes;
                            Err(pe.error)
                        }
                    };
                    (guard, res)
                }
            })
            .await;
        res.map_err(|error| ProbedPipelineError {
            error,
            completed_probes: std::mem::take(&mut *partial.lock()),
        })
    }

    pub async fn explain_compiled(
        &self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
    ) -> Result<String, WireError> {
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    conn.explain_compiled(
                        query,
                        disable_seqscan,
                        analyze,
                        buffers,
                        generic_plan,
                        sp.as_deref(),
                    )
                    .await
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Open a pull-based `COPY (...) TO STDOUT (FORMAT BINARY)` Arrow stream (`O(batch_size)`).
    pub async fn open_copy_to_arrow(
        &self,
        copy_sql: &str,
        columns: Vec<(String, PgType)>,
        batch_size: usize,
    ) -> Result<crate::copy::PgArrowCopyStream, WireError> {
        let sp = pooler_search_path_guc(self.config());
        let mut guard = self.acquire().await?;
        let in_tx = sp.is_some();
        if let Err(err) = begin_pooler_sp_tx(guard.conn_or_err()?, sp.as_deref()).await {
            guard.discard_if_transport_err(&err);
            return Err(err);
        }
        match guard
            .conn_or_err()?
            .start_copy_to_arrow(copy_sql, columns, batch_size)
            .await
        {
            Ok(state) => Ok(crate::copy::PgArrowCopyStream::new(guard, state, in_tx)),
            Err(err) => {
                if in_tx {
                    if let Ok(conn) = guard.conn_or_err() {
                        let _ = conn.execute_simple("ROLLBACK").await;
                    }
                }
                guard.discard_if_transport_err(&err);
                Err(err)
            }
        }
    }

    /// Stream `COPY (...) TO STDOUT (FORMAT BINARY)` into chunked Arrow `RecordBatch`es.
    pub async fn copy_to_arrow(
        &self,
        copy_sql: &str,
        columns: &[(String, PgType)],
        batch_size: usize,
    ) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    if let Err(err) = begin_pooler_sp_tx(conn, sp.as_deref()).await {
                        return (guard, Err(err));
                    }
                    let res = conn.copy_to_arrow(copy_sql, columns, batch_size).await;
                    finish_pooler_sp_tx(conn, sp.is_some(), res).await
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Stream Arrow `RecordBatch`es lazily batch-by-batch into PostgreSQL via `COPY ... FROM STDIN`.
    pub async fn copy_from_arrow_iter<I, E>(
        &self,
        copy_sql: &str,
        col_types: &[PgType],
        batches: I,
        text_format: bool,
        requires_pg19: bool,
    ) -> Result<u64, WireError>
    where
        I: IntoIterator<Item = Result<RecordBatch, E>>,
        E: std::fmt::Display,
    {
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    if let Err(err) = begin_pooler_sp_tx(conn, sp.as_deref()).await {
                        return (guard, Err(err));
                    }
                    let res = conn
                        .copy_from_arrow_iter(
                            copy_sql,
                            col_types,
                            batches,
                            text_format,
                            requires_pg19,
                        )
                        .await;
                    finish_pooler_sp_tx(conn, sp.is_some(), res).await
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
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
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    if let Err(err) = begin_pooler_sp_tx(conn, sp.as_deref()).await {
                        return (guard, Err(err));
                    }
                    let res = conn
                        .copy_from_arrow(copy_sql, col_types, batches, text_format, requires_pg19)
                        .await;
                    finish_pooler_sp_tx(conn, sp.is_some(), res).await
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Open a dedicated `LISTEN` connection subscribed to `channels` (direct mode only).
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
        let hooks = self.flush_hooks(guard.take_wait_us());
        Ok(PgTx::new(guard, hooks, options))
    }
}

async fn begin_pooler_sp_tx(conn: &mut PgConn, sp: Option<&str>) -> Result<(), WireError> {
    if let Some(sp) = sp {
        let escaped = sp.replace('\'', "''");
        let begin = format!("BEGIN; SELECT set_config('search_path', '{escaped}', true);");
        conn.execute_simple(&begin).await?;
    }
    Ok(())
}

pub(crate) async fn finish_pooler_sp_tx<T>(
    conn: &mut PgConn,
    in_tx: bool,
    res: Result<T, WireError>,
) -> Result<T, WireError> {
    if in_tx {
        let end = if res.is_ok() { "COMMIT" } else { "ROLLBACK" };
        if let Err(err) = conn.execute_simple(end).await {
            return res.and(Err(err));
        }
    }
    res
}

/// Report a simple-protocol statement (`CREATE INDEX CONCURRENTLY`, schema DDL) as one flush, so
/// traces and RTT counters see every round trip, not only extended-protocol pipelines.
pub(crate) async fn retry_unknown_oid_selects(
    conn: &mut PgConn,
    items: &[ProbedQuery],
    pairs: &mut [(QueryResult, WireProbeOutcome)],
) -> Result<(), WireError> {
    let retries: Vec<(usize, CompiledQuery)> = pairs
        .iter()
        .enumerate()
        .filter_map(|(i, (res, _))| {
            let q = &items[i].query;
            if is_read_only_select_sql(&q.sql)
                && res
                    .columns
                    .iter()
                    .any(|c| c.format == 1 && !is_binary_supported_oid(c.pg_oid))
            {
                let mut fixed = q.clone();
                fixed.result_formats = res
                    .columns
                    .iter()
                    .map(|c| i16::from(is_binary_supported_oid(c.pg_oid)))
                    .collect();
                Some((i, fixed))
            } else {
                None
            }
        })
        .collect();
    if retries.is_empty() {
        return Ok(());
    }
    let qs: Vec<CompiledQuery> = retries.iter().map(|(_, q)| q.clone()).collect();
    let fixed_res = conn.query_pipeline(&qs, &FlushHooks::default()).await?;
    for ((orig_idx, _), fixed) in retries.into_iter().zip(fixed_res) {
        pairs[orig_idx].0 = fixed;
    }
    Ok(())
}

fn emit_simple_flush(hooks: &FlushHooks, sql: &str, started: Instant, err: Option<&WireError>) {
    let wall_us = u64::try_from(started.elapsed().as_micros()).unwrap_or(u64::MAX);
    hooks.emit_result(
        FlushSummary {
            stmt_count: 1,
            hits: 0,
            bytes_sent: sql.len(),
            bytes_recv: 0,
            wall_us,
            err,
        },
        || {
            vec![ExecutedStmt {
                sql: sql.to_string(),
                op_tag: None,
                shape_hash: 0,
                prepared_hit: false,
                rows: 0,
                rows_affected: 0,
            }]
        },
    );
}
