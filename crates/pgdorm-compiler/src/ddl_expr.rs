//! Compile typed `Expr` ASTs to canonical, unqualified PostgreSQL DDL SQL literals.

use std::fmt::Write;
use std::net::{Ipv4Addr, Ipv6Addr};

use pgdorm_ir::{push_quoted_ident, IrError, PgRange, PgType, RangeSubType, Value};

use crate::ast::{BinOp, Expr, SelectStmt};
use crate::ddl::qualify_table;

/// Compile a pure scalar/predicate `Expr` into canonical unqualified SQL for DDL contexts
/// (`CHECK`, `CREATE INDEX ... WHERE`, `GENERATED ALWAYS AS`, `CREATE POLICY`).
pub fn compile_ddl_expr(expr: &Expr) -> Result<String, IrError> {
    let mut out = String::with_capacity(64);
    write_expr_inner(expr, 0, false, &mut out)?;
    Ok(out)
}

/// Compile a typed `Expr` into canonical PL/pgSQL expression SQL (`NEW.<col>`, `OLD.<col>`,
/// `TG_OP`, and correlated `EXISTS (SELECT ...)` subqueries).
pub fn compile_plpgsql_expr(expr: &Expr) -> Result<String, IrError> {
    let mut out = String::with_capacity(64);
    write_expr_inner(expr, 0, true, &mut out)?;
    Ok(out)
}

fn write_ddl_expr(expr: &Expr, parent_prec: u8, out: &mut String) -> Result<(), IrError> {
    write_expr_inner(expr, parent_prec, false, out)
}

fn with_parens(
    cond: bool,
    out: &mut String,
    f: impl FnOnce(&mut String) -> Result<(), IrError>,
) -> Result<(), IrError> {
    if cond {
        out.push('(');
    }
    f(out)?;
    if cond {
        out.push(')');
    }
    Ok(())
}

fn write_column_ref(table: Option<&str>, name: &str, plpgsql: bool, out: &mut String) {
    if plpgsql {
        match table {
            Some(t @ ("NEW" | "OLD")) => {
                out.push_str(t);
                out.push('.');
                push_quoted_ident(out, name);
                return;
            }
            Some("__plpgsql_var__") => {
                out.push_str(name);
                return;
            }
            Some(t) => {
                push_quoted_ident(out, t);
                out.push('.');
                push_quoted_ident(out, name);
                return;
            }
            None => {}
        }
    }
    push_quoted_ident(out, name);
}

fn write_expr_inner(
    expr: &Expr,
    parent_prec: u8,
    plpgsql: bool,
    out: &mut String,
) -> Result<(), IrError> {
    match expr {
        Expr::Column { table, name } => {
            write_column_ref(table.as_deref(), name, plpgsql, out);
            Ok(())
        }
        Expr::Param { value, pg_type } => write_ddl_value(value, Some(pg_type), out),
        Expr::Binary { left, op, right } => {
            write_ddl_binary_inner(left, *op, right, parent_prec, plpgsql, out)
        }
        Expr::EqAny {
            expr: inner,
            elem_type,
            values,
        }
        | Expr::NeAll {
            expr: inner,
            elem_type,
            values,
        } => {
            let op = if matches!(expr, Expr::NeAll { .. }) {
                " <> ALL ("
            } else {
                " = ANY ("
            };
            with_parens(4 < parent_prec, out, |out| {
                write_ddl_expr(inner, 5, out)?;
                out.push_str(op);
                write_ddl_array(elem_type, values, out)?;
                out.push(')');
                Ok(())
            })
        }
        Expr::Case { whens, else_expr } => write_ddl_case(whens, else_expr.as_deref(), out),
        Expr::Tuple(items) => with_parens(true, out, |out| write_sep(items, out)),
        Expr::Func(func) => {
            if func.distinct
                || !func.order_by.is_empty()
                || !func.within_group.is_empty()
                || func.filter.is_some()
                || func.over.is_some()
            {
                return Err(ddl_err(
                    "window and aggregate clauses are not valid in DDL expressions",
                ));
            }
            out.push_str(func.name.as_str());
            with_parens(true, out, |out| write_sep(&func.args, out))
        }
        Expr::ParamSlot { .. } | Expr::EqAnySlot { .. } => Err(ddl_err(
            "parameter slots ($N) are not valid in DDL expressions",
        )),
        Expr::Excluded(_) => Err(ddl_err(
            "EXCLUDED references are not valid in DDL expressions",
        )),
        Expr::TableRow(_) | Expr::Star => Err(ddl_err(
            "whole-row or * references are not valid in DDL expressions",
        )),
        Expr::Exists { subquery, negated } if plpgsql => {
            if *negated {
                out.push_str("NOT ");
            }
            out.push_str("EXISTS (");
            write_plpgsql_subquery(subquery, out)?;
            out.push(')');
            Ok(())
        }
        Expr::Exists { .. } | Expr::InSubquery { .. } | Expr::ScalarSubquery(_) => {
            Err(ddl_err("subqueries are not valid in DDL expressions"))
        }
        _ => write_ddl_predicate(expr, parent_prec, out),
    }
}

fn write_ddl_predicate(expr: &Expr, parent_prec: u8, out: &mut String) -> Result<(), IrError> {
    match expr {
        Expr::Between {
            expr,
            low,
            high,
            negated,
        } => with_parens(5 < parent_prec, out, |out| {
            write_ddl_expr(expr, 6, out)?;
            out.push_str(if *negated {
                " NOT BETWEEN "
            } else {
                " BETWEEN "
            });
            write_ddl_expr(low, 6, out)?;
            out.push_str(" AND ");
            write_ddl_expr(high, 6, out)
        }),
        Expr::IsBool {
            expr,
            expected,
            negated,
        } => with_parens(3 < parent_prec, out, |out| {
            write_ddl_expr(expr, 4, out)?;
            out.push_str(match (expected, negated) {
                (true, false) => " IS TRUE",
                (false, false) => " IS FALSE",
                (true, true) => " IS NOT TRUE",
                (false, true) => " IS NOT FALSE",
            });
            Ok(())
        }),
        Expr::Collate { expr, collation } => with_parens(9 < parent_prec, out, |out| {
            write_ddl_expr(expr, 9, out)?;
            out.push_str(" COLLATE ");
            push_quoted_ident(out, collation);
            Ok(())
        }),
        Expr::AtTimeZone { expr, tz } => with_parens(9 < parent_prec, out, |out| {
            write_ddl_expr(expr, 9, out)?;
            out.push_str(" AT TIME ZONE ");
            write_ddl_expr(tz, 9, out)
        }),
        Expr::IsNull(inner) | Expr::IsNotNull(inner) => {
            write_ddl_expr(inner, 4, out)?;
            out.push_str(if matches!(expr, Expr::IsNull(_)) {
                " IS NULL"
            } else {
                " IS NOT NULL"
            });
            Ok(())
        }
        Expr::Not(inner) => {
            out.push_str("NOT ");
            with_parens(true, out, |out| write_ddl_expr(inner, 0, out))
        }
        Expr::Cast { expr, pg_type } => {
            out.push_str("cast(");
            write_ddl_expr(expr, 0, out)?;
            out.push_str(" AS ");
            out.push_str(&pg_type.sql_name());
            out.push(')');
            Ok(())
        }
        Expr::Extract { field, source } => {
            out.push_str("extract(");
            out.push_str(field.as_sql());
            out.push_str(" FROM ");
            write_ddl_expr(source, 0, out)?;
            out.push(')');
            Ok(())
        }
        _ => unreachable!("handled in write_ddl_expr"),
    }
}

fn needs_bool_operand_parens(expr: &Expr) -> bool {
    !matches!(
        expr,
        Expr::Column { .. } | Expr::Param { .. } | Expr::Func(_)
    )
}

fn write_ddl_binary_inner(
    left: &Expr,
    op: BinOp,
    right: &Expr,
    parent_prec: u8,
    plpgsql: bool,
    out: &mut String,
) -> Result<(), IrError> {
    let prec = op.precedence();
    let left_prec = if op.is_non_associative() {
        prec + 1
    } else {
        prec
    };
    let bool_op = matches!(op, BinOp::And | BinOp::Or);
    with_parens(prec < parent_prec, out, |out| {
        if bool_op {
            with_parens(needs_bool_operand_parens(left), out, |out| {
                write_expr_inner(left, 0, plpgsql, out)
            })?;
        } else {
            write_expr_inner(left, left_prec, plpgsql, out)?;
        }
        out.push(' ');
        out.push_str(op.as_sql());
        out.push(' ');
        if matches!(op, BinOp::JsonPathExists) {
            out.push_str("cast(");
            write_expr_inner(right, 0, plpgsql, out)?;
            out.push_str(" AS JSONPATH)");
            Ok(())
        } else if bool_op {
            with_parens(needs_bool_operand_parens(right), out, |out| {
                write_expr_inner(right, 0, plpgsql, out)
            })
        } else {
            write_expr_inner(right, prec + 1, plpgsql, out)
        }
    })
}

fn write_plpgsql_subquery(subquery: &SelectStmt, out: &mut String) -> Result<(), IrError> {
    out.push_str("SELECT 1 FROM ");
    out.push_str(&qualify_table(subquery.schema.as_deref(), &subquery.table));
    if let Some(alias) = &subquery.table_alias {
        out.push_str(" AS ");
        push_quoted_ident(out, alias);
    }
    if let Some(pred) = &subquery.filter {
        out.push_str(" WHERE ");
        write_expr_inner(pred, 0, true, out)?;
    }
    Ok(())
}

fn write_ddl_case(
    whens: &[(Expr, Expr)],
    else_expr: Option<&Expr>,
    out: &mut String,
) -> Result<(), IrError> {
    out.push_str("CASE");
    for (cond, res) in whens {
        out.push_str(" WHEN ");
        write_ddl_expr(cond, 0, out)?;
        out.push_str(" THEN ");
        write_ddl_expr(res, 0, out)?;
    }
    if let Some(el) = else_expr {
        out.push_str(" ELSE ");
        write_ddl_expr(el, 0, out)?;
    }
    out.push_str(" END");
    Ok(())
}

fn write_sep(items: &[Expr], out: &mut String) -> Result<(), IrError> {
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push_str(", ");
        }
        write_ddl_expr(item, 0, out)?;
    }
    Ok(())
}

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
            if *d == i32::MAX {
                out.push_str("'infinity'::date");
            } else if *d == i32::MIN {
                out.push_str("'-infinity'::date");
            } else {
                let (y, m, day) = civil_from_pg_days(*d);
                let _ = write!(out, "'{y:04}-{m:02}-{day:02}'::date");
            }
        }
        Value::TimeMicros(us) => {
            out.push('\'');
            write_time_micros(*us, out);
            out.push_str("'::time");
        }
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            let suffix = if matches!(val, Value::TimestamptzMicros(_)) {
                "timestamptz"
            } else {
                "timestamp"
            };
            if *us == i64::MAX {
                let _ = write!(out, "'infinity'::{suffix}");
            } else if *us == i64::MIN {
                let _ = write!(out, "'-infinity'::{suffix}");
            } else {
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
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            let _ = write!(out, "'{months} mon {days} day {micros} us'::interval");
        }
        Value::Inet { family, bits, addr } => write_inet(*family, *bits, addr, "inet", out)?,
        Value::Cidr { family, bits, addr } => write_inet(*family, *bits, addr, "cidr", out)?,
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

fn write_inet(
    family: u8,
    bits: u8,
    addr: &[u8],
    pg_type: &str,
    out: &mut String,
) -> Result<(), IrError> {
    match (family, addr.len()) {
        (2, 4) => {
            let ip = Ipv4Addr::new(addr[0], addr[1], addr[2], addr[3]);
            let _ = write!(out, "'{ip}/{bits}'::{pg_type}");
            Ok(())
        }
        (3, 16) => {
            let mut octets = [0u8; 16];
            octets.copy_from_slice(addr);
            let ip = Ipv6Addr::from(octets);
            let _ = write!(out, "'{ip}/{bits}'::{pg_type}");
            Ok(())
        }
        _ => Err(ddl_err("invalid INET/CIDR address family or length")),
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
