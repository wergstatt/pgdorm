//! Safe PostgreSQL SQL literal rendering for `pgdorm_ir::Value` in DDL expressions.

use std::fmt::Write as _;
use std::net::{Ipv4Addr, Ipv6Addr};

use pgdorm_ir::{IrError, PgRange, PgType, RangeSubType, Value};

pub(crate) fn ddl_err(reason: impl Into<String>) -> IrError {
    IrError::InvalidDdlExpression {
        reason: reason.into(),
    }
}

pub(crate) fn write_sql_str(s: &str, out: &mut String) -> Result<(), IrError> {
    if s.contains('\0') {
        return Err(ddl_err(
            "NUL bytes are not valid in PostgreSQL SQL string literals",
        ));
    }
    out.push('\'');
    for ch in s.chars() {
        if ch == '\'' {
            out.push_str("''");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
    Ok(())
}

pub(crate) fn write_ddl_array(
    elem_type: &PgType,
    items: &[Value],
    out: &mut String,
) -> Result<(), IrError> {
    out.push_str("ARRAY[");
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push_str(", ");
        }
        write_ddl_value(item, Some(elem_type), out)?;
    }
    out.push_str("]::");
    out.push_str(&elem_type.sql_name());
    out.push_str("[]");
    Ok(())
}

pub(crate) fn write_ddl_value(
    val: &Value,
    pg_type: Option<&PgType>,
    out: &mut String,
) -> Result<(), IrError> {
    let mut ibuf = itoa::Buffer::new();
    match val {
        Value::Null => out.push_str("NULL"),
        Value::Bool(b) => out.push_str(if *b { "TRUE" } else { "FALSE" }),
        Value::Int2(n) => out.push_str(ibuf.format(*n)),
        Value::Int4(n) => out.push_str(ibuf.format(*n)),
        Value::Int8(n) => out.push_str(ibuf.format(*n)),
        Value::Float4(f) => write_float(f64::from(*f), "real", out),
        Value::Float8(f) => write_float(*f, "double precision", out),
        Value::Numeric(n) => write_numeric(&n.to_string(), out),
        Value::Text(s) => {
            write_sql_str(s, out)?;
            if let Some(PgType::Custom(ct)) = pg_type {
                out.push_str("::");
                out.push_str(ct);
            }
        }
        Value::Uuid(u) => {
            let _ = write!(out, "'{u}'::uuid");
        }
        Value::Json(s) => {
            write_sql_str(s, out)?;
            out.push_str("::json");
        }
        Value::Jsonb(s) => {
            write_sql_str(s, out)?;
            out.push_str("::jsonb");
        }
        Value::Bytea(bytes) => {
            out.push_str("'\\x");
            for b in bytes {
                let _ = write!(out, "{b:02x}");
            }
            out.push_str("'::bytea");
        }
        Value::Array(elem_ty, items) => return write_ddl_array(elem_ty, items, out),
        Value::Record(_) => return Err(ddl_err("RECORD values are not valid in DDL expressions")),
        _ => return write_ddl_extended_value(val, out),
    }
    Ok(())
}

fn write_float(f: f64, ty: &str, out: &mut String) {
    if f.is_nan() {
        let _ = write!(out, "'NaN'::{ty}");
    } else if f.is_infinite() {
        let sign = if f.is_sign_negative() { "-" } else { "" };
        let _ = write!(out, "'{sign}Infinity'::{ty}");
    } else {
        let _ = write!(out, "{f}");
    }
}

fn write_numeric(s: &str, out: &mut String) {
    if matches!(s, "NaN" | "Infinity" | "-Infinity") {
        let _ = write!(out, "'{s}'::numeric");
    } else {
        out.push_str(s);
    }
}

fn write_ddl_extended_value(val: &Value, out: &mut String) -> Result<(), IrError> {
    match val {
        Value::DateDays(d) => {
            let (y, m, day) = civil_from_pg_days(*d);
            let _ = write!(out, "'{y:04}-{m:02}-{day:02}'::date");
        }
        Value::TimeMicros(us) => {
            out.push('\'');
            write_time_micros(*us, out);
            out.push_str("'::time");
        }
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            let days = us.div_euclid(86_400_000_000) as i32;
            let rem = us.rem_euclid(86_400_000_000);
            let (y, m, day) = civil_from_pg_days(days);
            let _ = write!(out, "'{y:04}-{m:02}-{day:02} ");
            write_time_micros(rem, out);
            if matches!(val, Value::TimestamptzMicros(_)) {
                out.push_str("+00'::timestamptz");
            } else {
                out.push_str("'::timestamp");
            }
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            let _ = write!(out, "'{months} mon {days} day {micros} us'::interval");
        }
        Value::Inet { family, bits, addr } => write_inet(*family, *bits, addr, out)?,
        Value::Range(sub, r) => write_range(*sub, r, out)?,
        _ => unreachable!("handled in write_ddl_value"),
    }
    Ok(())
}

fn civil_from_pg_days(pg_days: i32) -> (i32, u32, u32) {
    // PG epoch 2000-01-01 is 10_957 days after 1970-01-01; shift to civil era (0000-03-01).
    let z = i64::from(pg_days) + 10_957 + 719_468;
    let era = z.div_euclid(146_097);
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    ((y + i64::from(m <= 2)) as i32, m as u32, d as u32)
}

fn write_time_micros(us: i64, out: &mut String) {
    let total_secs = us / 1_000_000;
    let frac = us % 1_000_000;
    let (h, m, s) = (total_secs / 3600, (total_secs / 60) % 60, total_secs % 60);
    let _ = write!(out, "{h:02}:{m:02}:{s:02}");
    if frac != 0 {
        let _ = write!(out, ".{frac:06}");
    }
}

fn write_inet(family: u8, bits: u8, addr: &[u8], out: &mut String) -> Result<(), IrError> {
    match (family, addr.len()) {
        (2, 4) => {
            let ip = Ipv4Addr::new(addr[0], addr[1], addr[2], addr[3]);
            let _ = write!(out, "'{ip}/{bits}'::inet");
            Ok(())
        }
        (3, 16) => {
            let mut octets = [0u8; 16];
            octets.copy_from_slice(addr);
            let ip = Ipv6Addr::from(octets);
            let _ = write!(out, "'{ip}/{bits}'::inet");
            Ok(())
        }
        _ => Err(ddl_err("invalid INET address family or length")),
    }
}

fn write_range(sub: RangeSubType, r: &PgRange, out: &mut String) -> Result<(), IrError> {
    let ty = sub.sql_name().to_lowercase();
    if r.empty {
        let _ = write!(out, "'empty'::{ty}");
        return Ok(());
    }
    let mut inner = String::new();
    inner.push(if r.lower_inc { '[' } else { '(' });
    if let Some(lo) = &r.lower {
        write_range_bound(lo, &mut inner)?;
    }
    inner.push(',');
    if let Some(hi) = &r.upper {
        write_range_bound(hi, &mut inner)?;
    }
    inner.push(if r.upper_inc { ']' } else { ')' });
    write_sql_str(&inner, out)?;
    out.push_str("::");
    out.push_str(&ty);
    Ok(())
}

fn write_range_bound(val: &Value, out: &mut String) -> Result<(), IrError> {
    match val {
        Value::Int4(n) => {
            let _ = write!(out, "{n}");
        }
        Value::Int8(n) => {
            let _ = write!(out, "{n}");
        }
        Value::DateDays(d) => {
            let (y, m, day) = civil_from_pg_days(*d);
            let _ = write!(out, "{y:04}-{m:02}-{day:02}");
        }
        Value::TimestamptzMicros(us) => {
            let days = us.div_euclid(86_400_000_000) as i32;
            let rem = us.rem_euclid(86_400_000_000);
            let (y, m, day) = civil_from_pg_days(days);
            let _ = write!(out, "{y:04}-{m:02}-{day:02} ");
            write_time_micros(rem, out);
            out.push_str("+00");
        }
        _ => return Err(ddl_err("unsupported range bound value in DDL expression")),
    }
    Ok(())
}
