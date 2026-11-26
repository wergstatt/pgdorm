//! Runtime bind parameter and decoded row values.

use rust_decimal::Decimal;
use uuid::Uuid;

use crate::types::PgType;

/// Seconds between Unix epoch (`1970-01-01`) and PostgreSQL epoch (`2000-01-01`).
pub const PG_EPOCH_UNIX_SECS: i64 = 946_684_800;

/// Typed runtime value shared between compiler binds, binary wire codecs, and PyO3 hydration.
#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Int4(i32),
    Int8(i64),
    Float8(f64),
    Text(String),
    Bytea(Vec<u8>),
    Uuid(Uuid),
    /// Microseconds since PostgreSQL epoch (`2000-01-01T00:00:00Z`).
    TimestamptzMicros(i64),
    Numeric(Decimal),
    Array(PgType, Vec<Value>),
}
