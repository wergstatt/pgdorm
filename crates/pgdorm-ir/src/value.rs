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
    Float4(f32),
    Float8(f64),
    Text(String),
    Bytea(Vec<u8>),
    Uuid(Uuid),
    /// Days since PostgreSQL epoch (`2000-01-01`).
    DateDays(i32),
    /// Microseconds since midnight (`00:00:00`).
    TimeMicros(i64),
    /// Microseconds since PostgreSQL epoch (`2000-01-01T00:00:00`, naive).
    TimestampMicros(i64),
    /// Microseconds since PostgreSQL epoch (`2000-01-01T00:00:00Z`).
    TimestamptzMicros(i64),
    /// PostgreSQL `INTERVAL` (`micros`, `days`, `months`).
    Interval {
        micros: i64,
        days: i32,
        months: i32,
    },
    Numeric(PgNumeric),
    Json(String),
    Jsonb(String),
    /// PostgreSQL `INET`: `family` (2=IPv4, 3=IPv6), prefix `bits`, raw address bytes.
    Inet {
        family: u8,
        bits: u8,
        addr: Vec<u8>,
    },
    /// PostgreSQL `CIDR`: `family` (2=IPv4, 3=IPv6), prefix `bits`, raw network address bytes.
    Cidr {
        family: u8,
        bits: u8,
        addr: Vec<u8>,
    },
    Range(RangeSubType, PgRange),
    Array(PgType, Vec<Value>),
    /// PostgreSQL binary composite/anonymous `RECORD` (OID 2249, E10).
    Record(Vec<Value>),
}
