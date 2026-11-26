//! Zero-cost-when-off `WireObserver` for exact RTT & SQL statement tracing.

use std::sync::Arc;

use parking_lot::Mutex;

/// Single executed SQL statement within a wire flush wave.
#[derive(Debug, Clone)]
pub struct ExecutedStmt {
    pub sql: String,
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
