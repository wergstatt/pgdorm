//! Pure-Rust PostgreSQL v3 binary wire client with pipelining, LRU cache, Arrow, COPY, and LISTEN.
#![cfg_attr(
    test,
    allow(
        clippy::expect_used,
        clippy::unwrap_used,
        clippy::cognitive_complexity,
        clippy::too_many_lines
    )
)]

pub mod arrow;
pub mod codec;
pub mod config;
pub mod conn;
pub mod copy;
pub mod error;
pub mod json;
pub mod listen;
pub mod observer;
pub mod pool;
pub mod row;
pub mod stream;
pub mod transport;
pub mod tx;

pub use arrow::query_result_to_record_batch;
pub use config::{
    ChannelBindingMode, LoadBalanceHosts, PasswordProvider, PgConfig, PgHost, PoolMode, SslMode,
    SslNegotiation, SslRootCert, TargetSessionAttrs,
};
pub use conn::probe::{
    CompletedProbe, ProbeSpec, ProbedPipelineError, ProbedQuery, WireProbeOutcome,
};
pub use conn::PgConn;
pub use copy::PgArrowCopyStream;
pub use error::WireError;
pub use json::{
    civil_from_pg_micros, nested_query_results_to_json_array, query_result_to_json_array,
    query_result_to_json_object, write_pg_numeric_ascii, write_pg_numeric_buf,
};
pub use listen::{PgListener, PgNotification};
pub use observer::{
    ExecutedStmt, FlushHooks, PoolCounters, PoolStatsSnapshot, TelemetrySink, TraceRecorder,
    WireFlushEvent,
};
pub use pool::{AfterConnectHook, PgPool};
pub use row::{ColumnMeta, PgRow, QueryResult, RawCol};
pub use stream::{PgRowStream, PgStreamState};
pub use tx::{IsolationLevel, PgTx, TxOptions};
