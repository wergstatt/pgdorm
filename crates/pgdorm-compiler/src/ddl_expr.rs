//! Compile typed `Expr` ASTs to canonical, unqualified PostgreSQL DDL SQL literals.

use pgdorm_ir::{push_quoted_ident, IrError};

use crate::ast::{validate_func_name, BinOp, Expr, SelectStmt};
use crate::ddl::qualify_table;
use crate::ddl_literal::{ddl_err, write_ddl_array, write_ddl_value};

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
        Expr::Func {
            name,
            args,
            distinct,
            order_by,
            within_group,
            filter,
            over,
        } => {
            if *distinct
                || !order_by.is_empty()
                || !within_group.is_empty()
                || filter.is_some()
                || over.is_some()
            {
                return Err(ddl_err(
                    "window and aggregate clauses are not valid in DDL expressions",
                ));
            }
            validate_func_name(name).map_err(ddl_err)?;
            out.push_str(name);
            with_parens(true, out, |out| write_sep(args, out))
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
            out.push_str(field);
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
        Expr::Column { .. } | Expr::Param { .. } | Expr::Func { .. }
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
