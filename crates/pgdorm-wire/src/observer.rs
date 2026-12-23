//! Zero-cost-when-off `WireObserver`, lock-free `PoolCounters`, and telemetry callback sink.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use parking_lot::Mutex;

use crate::error::WireError;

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
    pub wall_us_total: AtomicU64,
}

impl PoolCounters {
    pub fn record_flush(
        &self,
        stmt_count: u64,
        hits: u64,
        misses: u64,
        wall_us: u64,
        is_err: bool,
    ) {
        self.rtts_total.fetch_add(1, Ordering::Relaxed);
        self.queries_executed
            .fetch_add(stmt_count, Ordering::Relaxed);
        if hits > 0 {
            self.prepared_hits.fetch_add(hits, Ordering::Relaxed);
        }
        if misses > 0 {
            self.prepared_misses.fetch_add(misses, Ordering::Relaxed);
        }
        if wall_us > 0 {
            self.wall_us_total.fetch_add(wall_us, Ordering::Relaxed);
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
    pub wall_us_total: u64,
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

/// Bundled per-flush observation hooks (cheap to pass as `&FlushHooks`, zero-cost when empty).
#[derive(Clone, Default)]
pub struct FlushHooks {
    pub traces: Vec<TraceRecorder>,
    pub telemetry: Option<TelemetrySink>,
    pub counters: Option<Arc<PoolCounters>>,
    pub pool_wait_us: u64,
}

/// Metrics for a completed single-Sync wire flush passed to `FlushHooks::emit_result`.
pub struct FlushSummary<'a> {
    pub stmt_count: u64,
    pub hits: u64,
    pub bytes_sent: usize,
    pub bytes_recv: usize,
    pub wall_us: u64,
    pub err: Option<&'a WireError>,
}

impl FlushHooks {
    pub fn with_traces(traces: Vec<TraceRecorder>) -> Self {
        Self {
            traces,
            ..Self::default()
        }
    }

    pub fn wants_event(&self) -> bool {
        !self.traces.is_empty() || self.telemetry.is_some()
    }

    pub fn emit(&self, event: WireFlushEvent) {
        if let Some(sink) = &self.telemetry {
            sink(&event);
        }
        if let Some((last, rest)) = self.traces.split_last() {
            for trace in rest {
                trace.record(event.clone());
            }
            last.record(event);
        }
    }

    pub fn emit_result(
        &self,
        summary: FlushSummary<'_>,
        build_stmts: impl FnOnce() -> Vec<ExecutedStmt>,
    ) {
        let misses = summary.stmt_count.saturating_sub(summary.hits);
        if let Some(counters) = &self.counters {
            counters.record_flush(
                summary.stmt_count,
                summary.hits,
                misses,
                summary.wall_us,
                summary.err.is_some(),
            );
        }
        if self.wants_event() {
            let (error_sqlstate, error_message) = match summary.err {
                Some(WireError::Postgres(pg)) => {
                    (Some(pg.sqlstate.clone()), Some(pg.message.clone()))
                }
                Some(other) => (None, Some(other.to_string())),
                None => (None, None),
            };
            self.emit(WireFlushEvent {
                wave_index: 0,
                statements: build_stmts(),
                sync_count: 1,
                bytes_sent: summary.bytes_sent,
                bytes_recv: summary.bytes_recv,
                wall_us: summary.wall_us,
                pool_wait_us: self.pool_wait_us,
                error_sqlstate,
                error_message,
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_event(sql: &str) -> WireFlushEvent {
        WireFlushEvent {
            wave_index: 0,
            statements: vec![ExecutedStmt {
                sql: sql.to_owned(),
                op_tag: None,
                shape_hash: 1,
                prepared_hit: true,
                rows: 1,
                rows_affected: 1,
            }],
            sync_count: 1,
            bytes_sent: 16,
            bytes_recv: 32,
            wall_us: 10,
            pool_wait_us: 0,
            error_sqlstate: None,
            error_message: None,
        }
    }

    #[test]
    fn flush_hooks_notifies_all_stacked_traces_and_telemetry() {
        assert!(!FlushHooks::default().wants_event());

        let outer = TraceRecorder::new();
        let inner = TraceRecorder::new();
        let seen = Arc::new(AtomicU64::new(0));
        let seen_ref = Arc::clone(&seen);

        let mut hooks = FlushHooks::with_traces(vec![outer.clone(), inner.clone()]);
        hooks.telemetry = Some(Arc::new(move |_| {
            seen_ref.fetch_add(1, Ordering::Relaxed);
        }));
        assert!(hooks.wants_event());

        hooks.emit(sample_event("SELECT 1"));
        assert_eq!(seen.load(Ordering::Relaxed), 1);
        assert_eq!(outer.snapshot().len(), 1);
        assert_eq!(inner.snapshot().len(), 1);
        assert_eq!(outer.snapshot()[0].statements[0].sql, "SELECT 1");
        assert_eq!(inner.snapshot()[0].statements[0].sql, "SELECT 1");

        let counters = Arc::new(PoolCounters::default());
        let hooks_with_counters = FlushHooks {
            counters: Some(Arc::clone(&counters)),
            ..FlushHooks::default()
        };
        hooks_with_counters.emit_result(
            FlushSummary {
                stmt_count: 2,
                hits: 1,
                bytes_sent: 10,
                bytes_recv: 20,
                wall_us: 375,
                err: None,
            },
            Vec::new,
        );
        assert_eq!(counters.wall_us_total.load(Ordering::Relaxed), 375);
        assert_eq!(counters.queries_executed.load(Ordering::Relaxed), 2);
        assert_eq!(counters.rtts_total.load(Ordering::Relaxed), 1);

        // Zero-duration flush still bumps counters without altering wall_us_total.
        counters.record_flush(1, 0, 0, 0, false);
        assert_eq!(counters.wall_us_total.load(Ordering::Relaxed), 375);
        assert_eq!(counters.rtts_total.load(Ordering::Relaxed), 2);
    }
}
