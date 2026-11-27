//! Pure-Rust PostgreSQL v3 binary wire client with pipelining, LRU cache, and WireObserver.

pub mod codec;
pub mod config;
pub mod conn;
pub mod error;
pub mod observer;
pub mod pool;
pub mod row;
pub mod tx;

pub use config::{PgConfig, PoolMode};
pub use error::WireError;
pub use observer::{
    ExecutedStmt, FlushHooks, PoolCounters, PoolStatsSnapshot, TelemetrySink, TraceRecorder,
    WireFlushEvent,
};
pub use pool::PgPool;
pub use row::{ColumnMeta, PgRow, QueryResult};
pub use tx::{IsolationLevel, PgTx, TxOptions};
