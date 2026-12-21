//! Runtime bind parameter and decoded row values.

use uuid::Uuid;

use crate::numeric::PgNumeric;
use crate::types::{PgType, RangeSubType};

/// Seconds between Unix epoch (`1970-01-01`) and PostgreSQL epoch (`2000-01-01`).
pub const PG_EPOCH_UNIX_SECS: i64 = 946_684_800;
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

/// Format PostgreSQL `PG_LSN` (`u64`) as canonical uppercase `HI/LO` hex (`"{hi:X}/{lo:X}"`).
pub fn format_pg_lsn(lsn: u64) -> String {
    format!("{:X}/{:X}", (lsn >> 32) as u32, lsn as u32)
}

/// Parse a PostgreSQL `PG_LSN` string (`"HI/LO"` with 1..=8 hex digits per half) into `u64`.
pub fn parse_pg_lsn(raw: &str) -> Option<u64> {
    let (hi_s, lo_s) = raw.trim().split_once('/')?;
    if hi_s.is_empty()
        || hi_s.len() > 8
        || lo_s.is_empty()
        || lo_s.len() > 8
        || !hi_s.bytes().all(|b| b.is_ascii_hexdigit())
        || !lo_s.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return None;
    }
    let hi = u32::from_str_radix(hi_s, 16).ok()?;
    let lo = u32::from_str_radix(lo_s, 16).ok()?;
    Some((u64::from(hi) << 32) | u64::from(lo))
}

/// Parse a PostgreSQL `TID` literal `"(block,offset)"` into `(u32, u16)`.
pub fn parse_tid(raw: &str) -> Option<(u32, u16)> {
    let inner = raw.trim().strip_prefix('(')?.strip_suffix(')')?;
    let (b_s, o_s) = inner.split_once(',')?;
    let b_s = b_s.trim();
    let o_s = o_s.trim();
    if b_s.is_empty()
        || o_s.is_empty()
        || !b_s.bytes().all(|b| b.is_ascii_digit())
        || !o_s.bytes().all(|b| b.is_ascii_digit())
    {
        return None;
    }
    Some((b_s.parse::<u32>().ok()?, o_s.parse::<u16>().ok()?))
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
    /// PostgreSQL 32-bit unsigned transaction identifier (`XID`, OID 28).
    Xid(u32),
    /// PostgreSQL 19 64-bit unsigned object identifier (`OID8`, OID 6437).
    Oid8(u64),
    /// PostgreSQL 64-bit unsigned full transaction identifier (`XID8`, OID 5069).
    Xid8(u64),
    /// PostgreSQL write-ahead log location (`PG_LSN`, OID 3220).
    PgLsn(u64),
    /// PostgreSQL physical tuple identifier `(block_number, offset_number)` (`TID`, OID 27).
    Tid(u32, u16),
    /// PostgreSQL binary composite/anonymous `RECORD` (OID 2249, E10).
    Record(Vec<Value>),
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{oid, PgType};

    #[test]
    fn pg_lsn_and_tid_format_parse_and_oid_mappings() {
        assert_eq!(format_pg_lsn(0), "0/0");
        assert_eq!(format_pg_lsn(0x16B3748), "0/16B3748");
        assert_eq!(format_pg_lsn(u64::MAX), "FFFFFFFF/FFFFFFFF");
        assert_eq!(parse_pg_lsn("0/0"), Some(0));
        assert_eq!(parse_pg_lsn("0/16b3748"), Some(0x16B3748));
        assert_eq!(parse_pg_lsn("FFFFFFFF/FFFFFFFF"), Some(u64::MAX));
        for bad in [
            "",
            "0",
            "0/",
            "/0",
            "123456789/0",
            "000000001/0",
            "0/123456789",
            "0/000000001",
            "+1/0",
            "0/+1",
            "GG/0",
            "0/GG",
            "0/1/2",
        ] {
            assert_eq!(parse_pg_lsn(bad), None, "should reject {bad:?}");
        }

        assert_eq!(parse_tid("(0,1)"), Some((0, 1)));
        assert_eq!(
            parse_tid(" ( 4294967295 , 65535 ) "),
            Some((u32::MAX, u16::MAX))
        );
        for bad in [
            "",
            "0,1",
            "(0)",
            "(1,)",
            "(,1)",
            "(-1,1)",
            "(+1,1)",
            "(1,+1)",
            "(0,65536)",
            "(4294967296,0)",
            "(a,1)",
            "(1,a)",
        ] {
            assert_eq!(parse_tid(bad), None, "should reject {bad:?}");
        }

        for (pg_oid, arr_oid, ty, sql) in [
            (oid::XID, oid::XID_ARRAY, PgType::Xid, "XID"),
            (oid::OID8, oid::OID8_ARRAY, PgType::Oid8, "OID8"),
            (oid::XID8, oid::XID8_ARRAY, PgType::Xid8, "XID8"),
            (oid::PG_LSN, oid::PG_LSN_ARRAY, PgType::PgLsn, "PG_LSN"),
            (oid::TID, oid::TID_ARRAY, PgType::Tid, "TID"),
        ] {
            assert_eq!(ty.pg_oid(), pg_oid);
            assert_eq!(ty.array_oid(), arr_oid);
            assert_eq!(ty.sql_name(), sql);
            assert_eq!(PgType::from_oid(pg_oid), Some(ty.clone()));
            assert_eq!(PgType::from_oid(arr_oid), Some(PgType::Array(Box::new(ty))));
        }
    }

    #[test]
    fn civil_calendar_and_ipv6_inet_boundaries() {
        // Civil calendar boundaries: leap era end (doe=146096), century boundary (2100),
        // February (mp=11), Unix epoch, BC date, and full H:M:S.us decomposition.
        for (pg_days, expected) in [
            (0, (2000, 1, 1)),
            (45, (2000, 2, 15)),
            (59, (2000, 2, 29)),
            (36_584, (2100, 3, 1)),
            (146_096, (2399, 12, 31)),
            (-10_957, (1970, 1, 1)),
            (-730_485, (0, 1, 1)),
        ] {
            assert_eq!(civil_from_pg_days(pg_days), expected, "pg_days={pg_days}");
        }
        assert_eq!(
            civil_from_pg_micros((13 * 3_600 + 47 * 60 + 53) * 1_000_000 + 654_321),
            Some((2000, 1, 1, 13, 47, 53, 654_321))
        );
        assert_eq!(
            civil_from_pg_micros(-1),
            Some((1999, 12, 31, 23, 59, 59, 999_999))
        );
        assert_eq!(civil_from_pg_micros(i64::MAX), None);
        assert_eq!(civil_from_pg_micros(i64::MIN), None);

        // IPv6 INET vs CIDR host-mask boundary
        let v6_lo = std::net::Ipv6Addr::LOCALHOST.octets();
        assert_eq!(
            format_inet_addr(3, 128, &v6_lo, false).as_deref(),
            Some("::1")
        );
        assert_eq!(
            format_inet_addr(3, 64, &v6_lo, false).as_deref(),
            Some("::1/64")
        );
        assert_eq!(
            format_inet_addr(3, 128, &v6_lo, true).as_deref(),
            Some("::1/128")
        );
    }
}
