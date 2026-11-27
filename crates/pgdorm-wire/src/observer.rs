//! Zero-cost-when-off `WireObserver`, lock-free `PoolCounters`, and telemetry callback sink.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use parking_lot::Mutex;

/// Single executed SQL statement within a wire flush wave.
#[derive(Debug, Clone)]
pub struct ExecutedStmt {
    pub sql: String,
    pub op_tag: Option<String>,
    pub shape_hash: u64,
    pub prepared_hit: bool,
    pub rows: usize,
    pub rows_affected: u64,
}

/// One network round-trip (a single socket flush ending in PG `Sync` -> `ReadyForQuery`).
#[derive(Debug, Clone)]
pub struct WireFlushEvent {
    pub wave_index: usize,
    pub statements: Vec<ExecutedStmt>,
    pub sync_count: usize,
    pub bytes_sent: usize,
    pub bytes_recv: usize,
    pub wall_us: u64,
    pub pool_wait_us: u64,
    pub error_sqlstate: Option<String>,
    pub error_message: Option<String>,
}

/// Optional callback invoked on every wire flush when telemetry is attached.
pub type TelemetrySink = Arc<dyn Fn(&WireFlushEvent) + Send + Sync>;

/// Lock-free atomic pool counters (zero contention on hot query paths).
#[derive(Default)]
pub struct PoolCounters {
    pub connections_opened: AtomicU64,
    pub connections_closed: AtomicU64,
    pub queries_executed: AtomicU64,
    pub rtts_total: AtomicU64,
    pub prepared_hits: AtomicU64,
    pub prepared_misses: AtomicU64,
    pub errors_total: AtomicU64,
    pub acquire_wait_us_total: AtomicU64,
}

impl PoolCounters {
    pub fn record_flush(&self, stmt_count: u64, hits: u64, misses: u64, is_err: bool) {
        self.rtts_total.fetch_add(1, Ordering::Relaxed);
        self.queries_executed
            .fetch_add(stmt_count, Ordering::Relaxed);
        if hits > 0 {
            self.prepared_hits.fetch_add(hits, Ordering::Relaxed);
        }
        if misses > 0 {
            self.prepared_misses.fetch_add(misses, Ordering::Relaxed);
        }
        if is_err {
            self.errors_total.fetch_add(1, Ordering::Relaxed);
        }
    }
}

/// Point-in-time snapshot of pool health and wire execution metrics.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PoolStatsSnapshot {
    pub max_size: usize,
    pub connections_idle: usize,
    pub connections_in_use: usize,
    pub connections_opened: u64,
    pub connections_closed: u64,
    pub queries_executed: u64,
    pub rtts_total: u64,
    pub prepared_hits: u64,
    pub prepared_misses: u64,
    pub errors_total: u64,
    pub acquire_wait_us_total: u64,
}

/// Shared observer recording exact socket flushes on a pool/connection.
#[derive(Clone, Default)]
pub struct TraceRecorder {
    events: Arc<Mutex<Vec<WireFlushEvent>>>,
}

impl TraceRecorder {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn record(&self, event: WireFlushEvent) {
        self.events.lock().push(event);
    }

    pub fn snapshot(&self) -> Vec<WireFlushEvent> {
        self.events.lock().clone()
    }

    pub fn clear(&self) {
        self.events.lock().clear();
    }
}

/// Bundled per-flush observation hooks (cheap to pass as `&FlushHooks`, zero-cost when both None).
#[derive(Clone, Default)]
pub struct FlushHooks {
    pub trace: Option<TraceRecorder>,
    pub telemetry: Option<TelemetrySink>,
    pub counters: Option<Arc<PoolCounters>>,
    pub pool_wait_us: u64,
}

impl FlushHooks {
    pub fn wants_event(&self) -> bool {
        self.trace.is_some() || self.telemetry.is_some()
    }

    pub fn emit(&self, event: WireFlushEvent) {
        if let Some(sink) = &self.telemetry {
            sink(&event);
        }
        if let Some(trace) = &self.trace {
            trace.record(event);
        }
    }
}
