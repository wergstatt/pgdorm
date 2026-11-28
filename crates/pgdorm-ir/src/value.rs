//! Runtime bind parameter and decoded row values.

use uuid::Uuid;

use crate::numeric::PgNumeric;
use crate::types::{PgType, RangeSubType};

/// Seconds between Unix epoch (`1970-01-01`) and PostgreSQL epoch (`2000-01-01`).
pub const PG_EPOCH_UNIX_SECS: i64 = 946_684_800;

/// PostgreSQL range value (`[lower, upper)`, unbounded, or `empty`).
#[derive(Debug, Clone, PartialEq)]
pub struct PgRange {
    pub empty: bool,
    pub lower: Option<Box<Value>>,
    pub upper: Option<Box<Value>>,
    pub lower_inc: bool,
    pub upper_inc: bool,
}

/// Typed runtime value shared between compiler binds, binary wire codecs, and PyO3 hydration.
#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Int2(i16),
    Int4(i32),
    Int8(i64),
    Float8(f64),
    Text(String),
    Bytea(Vec<u8>),
    Uuid(Uuid),
    /// Microseconds since PostgreSQL epoch (`2000-01-01T00:00:00Z`).
    TimestamptzMicros(i64),
    Numeric(PgNumeric),
    Jsonb(String),
    Range(RangeSubType, PgRange),
    Array(PgType, Vec<Value>),
}
