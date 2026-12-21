//! Inline SQL literal formatting for DDL and RLS policy expressions.

use std::fmt::Write;

use pgdorm_ir::{
    civil_from_pg_days, civil_from_pg_micros, format_inet_addr, IrError, PgRange, PgType,
    RangeSubType, Value,
};

const PG_TIME_MAX_MICROS: i64 = 86_400_000_000;

fn contains_unknown_pg_type(ty: &PgType) -> bool {
    match ty {
        PgType::Unknown => true,
        PgType::Array(inner) => contains_unknown_pg_type(inner),
        _ => false,
    }
}

use super::ddl_err;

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
    if contains_unknown_pg_type(elem_type) {
        return Err(ddl_err("UNKNOWN[] arrays are not valid in DDL expressions"));
    }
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

fn push_pg_ymd(year: i32, month: u8, day: u8, out: &mut String) -> bool {
    let is_bc = year <= 0;
    let display_year = if is_bc { 1 - year } else { year };
    if (0..=9999).contains(&display_year) {
        let _ = write!(out, "{display_year:04}-{month:02}-{day:02}");
    } else {
        let _ = write!(out, "{display_year}-{month:02}-{day:02}");
    }
    is_bc
}

fn write_pg_date_body(d: i32, out: &mut String) {
    if d == i32::MAX {
        out.push_str("infinity");
    } else if d == i32::MIN {
        out.push_str("-infinity");
    } else {
        let (y, m, day) = civil_from_pg_days(d);
        if push_pg_ymd(y, m, day, out) {
            out.push_str(" BC");
        }
    }
}

fn write_pg_ts_body(us: i64, tz: bool, out: &mut String) -> Result<(), IrError> {
    if us == i64::MAX {
        out.push_str("infinity");
    } else if us == i64::MIN {
        out.push_str("-infinity");
    } else {
        let (y, m, day, h, min, s, frac) = civil_from_pg_micros(us)
            .ok_or_else(|| ddl_err("PostgreSQL TIMESTAMP/TIMESTAMPTZ out of valid range"))?;
        let is_bc = push_pg_ymd(y, m, day, out);
        let _ = write!(out, " {h:02}:{min:02}:{s:02}");
        if frac != 0 {
            let _ = write!(out, ".{frac:06}");
        }
        if tz {
            out.push_str("+00");
        }
        if is_bc {
            out.push_str(" BC");
        }
    }
    Ok(())
}

fn write_ddl_extended_value(val: &Value, out: &mut String) -> Result<(), IrError> {
    match val {
        Value::DateDays(d) => {
            out.push('\'');
            write_pg_date_body(*d, out);
            out.push_str("'::date");
        }
        Value::TimeMicros(us) => {
            if !(0..=PG_TIME_MAX_MICROS).contains(us) {
                return Err(ddl_err(format!(
                    "PostgreSQL TIME microseconds {us} out of valid range 0..={PG_TIME_MAX_MICROS}"
                )));
            }
            out.push('\'');
            write_time_micros(*us, out)?;
            out.push_str("'::time");
        }
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            let is_tz = matches!(val, Value::TimestamptzMicros(_));
            out.push('\'');
            write_pg_ts_body(*us, is_tz, out)?;
            out.push_str(if is_tz {
                "'::timestamptz"
            } else {
                "'::timestamp"
            });
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            if (*months, *days, *micros) == (i32::MAX, i32::MAX, i64::MAX) {
                out.push_str("'infinity'::interval");
            } else if (*months, *days, *micros) == (i32::MIN, i32::MIN, i64::MIN) {
                out.push_str("'-infinity'::interval");
            } else {
                let _ = write!(out, "'{months} mon {days} day {micros} us'::interval");
            }
        }
        Value::Inet { family, bits, addr } | Value::Cidr { family, bits, addr } => {
            let pg_type = if matches!(val, Value::Cidr { .. }) {
                "cidr"
            } else {
                "inet"
            };
            let formatted = format_inet_addr(*family, *bits, addr, true)
                .ok_or_else(|| ddl_err("invalid INET/CIDR address family or length"))?;
            let _ = write!(out, "'{formatted}'::{pg_type}");
        }
        Value::Range(sub, r) => write_range(*sub, r, out)?,
        Value::Xid(v) => {
            let _ = write!(out, "'{v}'::xid");
        }
        Value::Oid8(v) => {
            if *v > i64::MAX as u64 {
                let _ = write!(out, "'{v}'::oid8");
            } else {
                let _ = write!(out, "{v}::oid8");
            }
        }
        Value::Xid8(v) => {
            let _ = write!(out, "'{v}'::xid8");
        }
        Value::PgLsn(v) => {
            let _ = write!(out, "'{}'::pg_lsn", pgdorm_ir::value::format_pg_lsn(*v));
        }
        Value::Tid(block, offset) => {
            let _ = write!(out, "'({block},{offset})'::tid");
        }
        _ => unreachable!("handled in write_ddl_value"),
    }
    Ok(())
}

fn write_time_micros(us: i64, out: &mut String) -> Result<(), IrError> {
    if !(0..=PG_TIME_MAX_MICROS).contains(&us) {
        return Err(ddl_err(format!(
            "PostgreSQL TIME microseconds {us} out of valid range 0..={PG_TIME_MAX_MICROS}"
        )));
    }
    let total_secs = us / 1_000_000;
    let frac = us % 1_000_000;
    let (h, m, s) = (total_secs / 3600, (total_secs / 60) % 60, total_secs % 60);
    let _ = write!(out, "{h:02}:{m:02}:{s:02}");
    if frac != 0 {
        let _ = write!(out, ".{frac:06}");
    }
    Ok(())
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
        Value::DateDays(d) => write_pg_date_body(*d, out),
        Value::TimestampMicros(us) => write_pg_ts_body(*us, false, out)?,
        Value::TimestamptzMicros(us) => write_pg_ts_body(*us, true, out)?,
        Value::Numeric(n) => {
            let _ = write!(out, "{n}");
        }
        _ => return Err(ddl_err("unsupported range bound value in DDL expression")),
    }
    Ok(())
}
