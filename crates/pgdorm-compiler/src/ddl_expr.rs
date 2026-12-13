//! Compile typed `Expr` ASTs to canonical, unqualified PostgreSQL DDL SQL literals.

use std::fmt::Write;

use pgdorm_ir::{
    civil_from_pg_days, format_inet_addr, push_quoted_ident, IrError, PgRange, PgType,
    RangeSubType, Value,
};

use crate::ast::{BinOp, Expr, JoinCondition, JoinKind, SelectStmt};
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
        Expr::Null => {
            out.push_str("NULL");
            Ok(())
        }
        Expr::UnaryMinus(inner) => with_parens(9 < parent_prec, out, |out| {
            out.push('-');
            write_expr_inner(inner, 10, plpgsql, out)
        }),
        Expr::InList {
            expr: inner,
            list,
            negated,
        } => with_parens(4 < parent_prec, out, |out| {
            write_expr_inner(inner, 5, plpgsql, out)?;
            out.push_str(if *negated { " NOT IN (" } else { " IN (" });
            write_sep(list, plpgsql, out)?;
            out.push(')');
            Ok(())
        }),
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
                write_expr_inner(inner, 5, plpgsql, out)?;
                out.push_str(op);
                write_ddl_array(elem_type, values, out)?;
                out.push(')');
                Ok(())
            })
        }
        Expr::Case { whens, else_expr } => {
            write_ddl_case(whens, else_expr.as_deref(), plpgsql, out)
        }
        Expr::Tuple(items) => with_parens(true, out, |out| write_sep(items, plpgsql, out)),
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
            with_parens(true, out, |out| write_sep(&func.args, plpgsql, out))
        }
        Expr::ParamSlot { .. } | Expr::EqAnySlot { .. } => Err(ddl_err(
            "parameter slots ($N) are not valid in DDL expressions",
        )),
        Expr::Excluded(_) => Err(ddl_err(
            "EXCLUDED references are not valid in DDL expressions",
        )),
        Expr::TableRow(_) | Expr::Star | Expr::QualifiedStar(_) => Err(ddl_err(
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
        _ => write_ddl_predicate(expr, parent_prec, plpgsql, out),
    }
}

fn write_ddl_predicate(
    expr: &Expr,
    parent_prec: u8,
    plpgsql: bool,
    out: &mut String,
) -> Result<(), IrError> {
    match expr {
        Expr::Between {
            expr,
            low,
            high,
            negated,
        } => with_parens(5 < parent_prec, out, |out| {
            write_expr_inner(expr, 6, plpgsql, out)?;
            out.push_str(if *negated {
                " NOT BETWEEN "
            } else {
                " BETWEEN "
            });
            write_expr_inner(low, 6, plpgsql, out)?;
            out.push_str(" AND ");
            write_expr_inner(high, 6, plpgsql, out)
        }),
        Expr::IsBool {
            expr,
            expected,
            negated,
        } => with_parens(3 < parent_prec, out, |out| {
            write_expr_inner(expr, 4, plpgsql, out)?;
            out.push_str(match (expected, negated) {
                (true, false) => " IS TRUE",
                (false, false) => " IS FALSE",
                (true, true) => " IS NOT TRUE",
                (false, true) => " IS NOT FALSE",
            });
            Ok(())
        }),
        Expr::Collate { expr, collation } => with_parens(9 < parent_prec, out, |out| {
            write_expr_inner(expr, 9, plpgsql, out)?;
            out.push_str(" COLLATE ");
            push_quoted_ident(out, collation);
            Ok(())
        }),
        Expr::AtTimeZone { expr, tz } => with_parens(9 < parent_prec, out, |out| {
            write_expr_inner(expr, 9, plpgsql, out)?;
            out.push_str(" AT TIME ZONE ");
            write_expr_inner(tz, 9, plpgsql, out)
        }),
        Expr::IsNull(inner) | Expr::IsNotNull(inner) => {
            write_expr_inner(inner, 4, plpgsql, out)?;
            out.push_str(if matches!(expr, Expr::IsNull(_)) {
                " IS NULL"
            } else {
                " IS NOT NULL"
            });
            Ok(())
        }
        Expr::Not(inner) => {
            out.push_str("NOT ");
            with_parens(true, out, |out| write_expr_inner(inner, 0, plpgsql, out))
        }
        Expr::Cast { expr, pg_type } => {
            out.push_str("cast(");
            write_expr_inner(expr, 0, plpgsql, out)?;
            out.push_str(" AS ");
            out.push_str(&pg_type.sql_name());
            out.push(')');
            Ok(())
        }
        Expr::Extract { field, source } => {
            out.push_str("extract(");
            out.push_str(field.as_sql());
            out.push_str(" FROM ");
            write_expr_inner(source, 0, plpgsql, out)?;
            out.push(')');
            Ok(())
        }
        _ => unreachable!("handled in write_expr_inner"),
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
    for j in &subquery.joins {
        out.push(' ');
        out.push_str(
            if matches!(j.kind, JoinKind::Cross) && j.extra_filter.is_some() {
                "JOIN"
            } else {
                j.kind.as_sql()
            },
        );
        out.push(' ');
        out.push_str(&qualify_table(
            j.schema.as_deref().or(subquery.schema.as_deref()),
            &j.table,
        ));
        if let Some(alias) = &j.alias {
            out.push_str(" AS ");
            push_quoted_ident(out, alias);
        }
        match &j.condition {
            JoinCondition::Using(cols) => {
                out.push_str(" USING (");
                for (i, c) in cols.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    push_quoted_ident(out, c);
                }
                out.push(')');
            }
            JoinCondition::On(pairs) => {
                out.push_str(" ON ");
                for (i, (lt, lc, rt, rc)) in pairs.iter().enumerate() {
                    if i > 0 {
                        out.push_str(" AND ");
                    }
                    push_quoted_ident(out, lt);
                    out.push('.');
                    push_quoted_ident(out, lc);
                    out.push_str(" = ");
                    push_quoted_ident(out, rt);
                    out.push('.');
                    push_quoted_ident(out, rc);
                }
                if let Some(extra) = &j.extra_filter {
                    out.push_str(" AND ");
                    write_expr_inner(extra, 2, true, out)?;
                }
            }
            JoinCondition::OnExpr(expr) => {
                out.push_str(" ON ");
                let prec = if j.extra_filter.is_some() { 2 } else { 0 };
                write_expr_inner(expr, prec, true, out)?;
                if let Some(extra) = &j.extra_filter {
                    out.push_str(" AND ");
                    write_expr_inner(extra, 2, true, out)?;
                }
            }
            JoinCondition::None => {
                if let Some(extra) = &j.extra_filter {
                    out.push_str(" ON ");
                    write_expr_inner(extra, 0, true, out)?;
                }
            }
        }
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
    plpgsql: bool,
    out: &mut String,
) -> Result<(), IrError> {
    out.push_str("CASE");
    for (cond, res) in whens {
        out.push_str(" WHEN ");
        write_expr_inner(cond, 0, plpgsql, out)?;
        out.push_str(" THEN ");
        write_expr_inner(res, 0, plpgsql, out)?;
    }
    if let Some(el) = else_expr {
        out.push_str(" ELSE ");
        write_expr_inner(el, 0, plpgsql, out)?;
    }
    out.push_str(" END");
    Ok(())
}

fn write_sep(items: &[Expr], plpgsql: bool, out: &mut String) -> Result<(), IrError> {
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push_str(", ");
        }
        write_expr_inner(item, 0, plpgsql, out)?;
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

fn write_pg_date_body(d: i32, out: &mut String) {
    if d == i32::MAX {
        out.push_str("infinity");
    } else if d == i32::MIN {
        out.push_str("-infinity");
    } else {
        let (y, m, day) = civil_from_pg_days(d);
        let _ = write!(out, "{y:04}-{m:02}-{day:02}");
    }
}

fn write_pg_ts_body(us: i64, tz: bool, out: &mut String) {
    if us == i64::MAX {
        out.push_str("infinity");
    } else if us == i64::MIN {
        out.push_str("-infinity");
    } else {
        let days = us.div_euclid(86_400_000_000) as i32;
        let rem = us.rem_euclid(86_400_000_000);
        let (y, m, day) = civil_from_pg_days(days);
        let _ = write!(out, "{y:04}-{m:02}-{day:02} ");
        write_time_micros(rem, out);
        if tz {
            out.push_str("+00");
        }
    }
}

fn write_ddl_extended_value(val: &Value, out: &mut String) -> Result<(), IrError> {
    match val {
        Value::DateDays(d) => {
            out.push('\'');
            write_pg_date_body(*d, out);
            out.push_str("'::date");
        }
        Value::TimeMicros(us) => {
            out.push('\'');
            write_time_micros(*us, out);
            out.push_str("'::time");
        }
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            let is_tz = matches!(val, Value::TimestamptzMicros(_));
            out.push('\'');
            write_pg_ts_body(*us, is_tz, out);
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
        _ => unreachable!("handled in write_ddl_value"),
    }
    Ok(())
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
        Value::TimestampMicros(us) => write_pg_ts_body(*us, false, out),
        Value::TimestamptzMicros(us) => write_pg_ts_body(*us, true, out),
        Value::Numeric(n) => {
            let _ = write!(out, "{n}");
        }
        _ => return Err(ddl_err("unsupported range bound value in DDL expression")),
    }
    Ok(())
}
