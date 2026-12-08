//! Runtime bind parameter and decoded row values.

use uuid::Uuid;

use crate::numeric::PgNumeric;
use crate::types::{PgType, RangeSubType};

/// Seconds between Unix epoch (`1970-01-01`) and PostgreSQL epoch (`2000-01-01`).
pub const PG_EPOCH_UNIX_SECS: i64 = 946_684_800;
/// Microseconds between Unix epoch (`1970-01-01`) and PostgreSQL epoch (`2000-01-01`).
pub const PG_EPOCH_UNIX_US: i64 = PG_EPOCH_UNIX_SECS * 1_000_000;
/// Days between Unix epoch (`1970-01-01`) and PostgreSQL epoch (`2000-01-01`).
pub const PG_EPOCH_UNIX_DAYS: i32 = 10_957;

/// Convert PostgreSQL days since `2000-01-01` directly to proleptic Gregorian `(year, month, day)`.
///
/// Operates in `i64` days so extreme PostgreSQL `DATE` values (up to `5874897-12-31`) never overflow.
pub fn civil_from_pg_days(pg_days: i32) -> (i32, u8, u8) {
    let z = i64::from(pg_days) + i64::from(PG_EPOCH_UNIX_DAYS) + 719_468;
    let era = z.div_euclid(146_097);
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let mut year = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u8;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u8;
    if month <= 2 {
        year += 1;
    }
    (year as i32, month, day)
}

/// Convert PostgreSQL microseconds since `2000-01-01T00:00:00Z` into `(year, month, day, h, m, s, us)`.
/// Returns `None` for PostgreSQL `+/-infinity` (`i64::MAX` / `i64::MIN`).
pub fn civil_from_pg_micros(pg_micros: i64) -> Option<(i32, u8, u8, u8, u8, u8, u32)> {
    if pg_micros == i64::MAX || pg_micros == i64::MIN {
        return None;
    }
    let pg_days = i32::try_from(pg_micros.div_euclid(86_400_000_000)).ok()?;
    let day_us = pg_micros.rem_euclid(86_400_000_000);
    let secs_of_day = (day_us / 1_000_000) as u32;
    let micros = (day_us % 1_000_000) as u32;
    let (year, month, day) = civil_from_pg_days(pg_days);
    Some((
        year,
        month,
        day,
        (secs_of_day / 3_600) as u8,
        ((secs_of_day % 3_600) / 60) as u8,
        (secs_of_day % 60) as u8,
        micros,
    ))
}

/// Format PostgreSQL binary `INET`/`CIDR` components as canonical text (omitting `/32` or `/128` for host `INET`).
pub fn format_inet_addr(family: u8, bits: u8, addr: &[u8], is_cidr: bool) -> Option<String> {
    match (family, addr.len()) {
        (2, 4) => {
            let ip = std::net::Ipv4Addr::new(addr[0], addr[1], addr[2], addr[3]);
            Some(if !is_cidr && bits == 32 {
                ip.to_string()
            } else {
                format!("{ip}/{bits}")
            })
        }
        (3, 16) => {
            let octets: [u8; 16] = addr.try_into().ok()?;
            let ip = std::net::Ipv6Addr::from(octets);
            Some(if !is_cidr && bits == 128 {
                ip.to_string()
            } else {
                format!("{ip}/{bits}")
            })
        }
        _ => None,
    }
}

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
