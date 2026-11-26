//! Pure-Rust PostgreSQL v3 binary wire client with LRU prepared statement caching.

pub mod codec;
pub mod config;
pub mod conn;
pub mod error;
pub mod pool;
pub mod row;

pub use config::PgConfig;
pub use error::WireError;
pub use pool::PgPool;
pub use row::{ColumnMeta, PgRow, QueryResult};
