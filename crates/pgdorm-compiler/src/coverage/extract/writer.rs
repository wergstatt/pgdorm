//! SQL emission helpers for 2-valued `ProbeBool` expressions.

use pgdorm_ir::{PgType, Value};

use super::{ArrayCheckKind, ProbeBool};
use crate::ast::Expr;
use crate::compose::write_query_ast;
use crate::ddl::quote_ident;
use crate::writer::SqlWriter;

/// Emit a 2-valued `ProbeBool` into `SqlWriter` with nested short-circuit `CASE WHEN ... ELSE false END`.
pub(crate) fn write_probe_bool(w: &mut SqlWriter, pb: &ProbeBool, qualify: bool) {
    match pb {
        ProbeBool::True => w.push_str("true"),
        ProbeBool::IsTrue(e) => write_is_pred(w, e, " IS TRUE", qualify),
        ProbeBool::IsFalse(e) => write_is_pred(w, e, " IS FALSE", qualify),
        ProbeBool::IsNotTrue(e) => write_is_pred(w, e, " IS NOT TRUE", qualify),
        ProbeBool::IsNotFalse(e) => write_is_pred(w, e, " IS NOT FALSE", qualify),
        ProbeBool::IsNull(e) => write_null_pred(w, e, " IS NULL", qualify),
        ProbeBool::IsNotNull(e) => write_null_pred(w, e, " IS NOT NULL", qualify),
        ProbeBool::ColNotNull(tbl, col) => {
            write_col_null_check(w, tbl.as_deref(), col, " IS NOT NULL")
        }
        ProbeBool::ColNull(tbl, col) => write_col_null_check(w, tbl.as_deref(), col, " IS NULL"),
        ProbeBool::EqIsTrue(a, b) => write_eq_pred(w, a, b, " IS TRUE", qualify),
        ProbeBool::EqIsNotTrue(a, b) => write_eq_pred(w, a, b, " IS NOT TRUE", qualify),
        ProbeBool::And(parts) => write_logic_list(w, parts, " AND ", qualify),
        ProbeBool::Or(parts) => write_logic_list(w, parts, " OR ", qualify),
        ProbeBool::Not(inner) => {
            w.push_str("NOT (");
            write_probe_bool(w, inner, qualify);
            w.push_str(")");
        }
        ProbeBool::Guarded { guards, check } => write_guarded(w, guards, check, qualify),
        ProbeBool::ExistsAst(ast) => {
            w.push_str("EXISTS ");
            w.with_indented_parens(|w| write_query_ast(w, ast));
        }
        ProbeBool::LtInt8Count { ast, limit } => {
            w.push_str("((SELECT count(*) FROM (SELECT 1 FROM ");
            w.with_indented_parens(|w| write_query_ast(w, ast));
            w.push_str(" AS _cov_l LIMIT ");
            w.push_param(Value::Int8(*limit), pgdorm_ir::PgType::Int8);
            w.push_str(") AS _cov_lc) < ");
            w.push_param(Value::Int8(*limit), pgdorm_ir::PgType::Int8);
            w.push_str(")");
        }
        ProbeBool::CountGt { left, right } => {
            w.push_str("((SELECT count(*) FROM ");
            w.with_indented_parens(|w| write_query_ast(w, left));
            w.push_str(" AS _cov_cl) > (SELECT count(*) FROM ");
            w.with_indented_parens(|w| write_query_ast(w, right));
            w.push_str(" AS _cov_cr))");
        }
        ProbeBool::ArrayCheck {
            elem_type,
            values,
            slot_name,
            check,
        } => write_array_check(w, elem_type, values, slot_name.as_deref(), *check),
        ProbeBool::SqRef(idx) => {
            w.push_str("_cov_sq");
            w.sql.push_str(w.itoa_buf.format(*idx));
            w.push_str("._v");
        }
    }
}

fn write_array_check(
    w: &mut SqlWriter,
    elem_type: &PgType,
    values: &[Value],
    slot_name: Option<&str>,
    check: ArrayCheckKind,
) {
    let bind_arr = |w: &mut SqlWriter| {
        let val = if slot_name.is_some() {
            Value::Null
        } else {
            Value::Array(elem_type.clone(), values.to_vec())
        };
        w.push_array_bind(val, elem_type, slot_name.map(str::to_owned));
    };
    match check {
        ArrayCheckKind::Empty => {
            w.push_str("(cardinality(");
            bind_arr(w);
            w.push_str(") = 0)");
        }
        ArrayCheckKind::HasNull => {
            w.push_str("EXISTS (SELECT 1 FROM unnest(");
            bind_arr(w);
            w.push_str(") AS _cov_e(_v) WHERE _cov_e._v IS NULL)");
        }
        ArrayCheckKind::NonEmptyNoNull => {
            w.push_str("(cardinality(");
            bind_arr(w);
            w.push_str(") > 0 AND NOT EXISTS (SELECT 1 FROM unnest(");
            bind_arr(w);
            w.push_str(") AS _cov_e(_v) WHERE _cov_e._v IS NULL))");
        }
    }
}

fn write_is_pred(w: &mut SqlWriter, expr: &Expr, suffix: &str, qualify: bool) {
    w.push_str("(");
    w.write_expr(expr, 0, qualify);
    w.push_str(")");
    w.push_str(suffix);
}

fn write_null_pred(w: &mut SqlWriter, expr: &Expr, suffix: &str, qualify: bool) {
    w.push_str("(");
    match expr {
        Expr::Param { value, pg_type } if pg_type.pg_oid() == 0 => {
            w.push_param(value.clone(), PgType::Text);
        }
        Expr::ParamSlot { name, pg_type } if pg_type.pg_oid() == 0 => {
            w.push_param_slot(name.clone(), PgType::Text);
        }
        _ => w.write_expr(expr, 0, qualify),
    }
    w.push_str(")");
    w.push_str(suffix);
}

fn write_col_null_check(w: &mut SqlWriter, tbl: Option<&str>, col: &str, suffix: &str) {
    if let Some(t) = tbl {
        w.push_str(&quote_ident(t));
        w.push_str(".");
    }
    w.push_str(&quote_ident(col));
    w.push_str(suffix);
}

fn write_eq_pred(w: &mut SqlWriter, a: &Expr, b: &Expr, suffix: &str, qualify: bool) {
    w.push_str("((");
    let b_oid0 = matches!(
        b,
        Expr::Param { pg_type, .. } | Expr::ParamSlot { pg_type, .. } if pg_type.pg_oid() == 0
    );
    match a {
        Expr::Param { value, pg_type } if b_oid0 && pg_type.pg_oid() == 0 => {
            if matches!(pg_type, PgType::Unknown) {
                w.push_param(value.clone(), PgType::Text);
            } else {
                w.push_str("cast(");
                w.push_param(value.clone(), PgType::Text);
                w.push_str(" AS ");
                w.push_str(&pg_type.sql_name());
                w.push_str(")");
            }
        }
        Expr::ParamSlot { name, pg_type } if b_oid0 && pg_type.pg_oid() == 0 => {
            if matches!(pg_type, PgType::Unknown) {
                w.push_param_slot(name.clone(), PgType::Text);
            } else {
                w.push_str("cast(");
                w.push_param_slot(name.clone(), PgType::Text);
                w.push_str(" AS ");
                w.push_str(&pg_type.sql_name());
                w.push_str(")");
            }
        }
        _ => w.write_expr(a, 0, qualify),
    }
    w.push_str(") = (");
    w.write_expr(b, 0, qualify);
    w.push_str("))");
    w.push_str(suffix);
}

fn write_logic_list(w: &mut SqlWriter, parts: &[ProbeBool], op: &str, qualify: bool) {
    w.push_str("(");
    w.write_sep(parts, op, |w, p| write_probe_bool(w, p, qualify));
    w.push_str(")");
}

fn write_guarded(w: &mut SqlWriter, guards: &[ProbeBool], check: &ProbeBool, qualify: bool) {
    if let Some((first, rest)) = guards.split_first() {
        w.push_str("CASE WHEN ");
        write_probe_bool(w, first, qualify);
        w.push_str(" THEN ");
        write_guarded(w, rest, check, qualify);
        w.push_str(" ELSE false END");
    } else {
        write_probe_bool(w, check, qualify);
    }
}

/// Render a deterministic, value-invariant SQL fragment (`$1`, `$2`, ...) for branch metadata.
pub(crate) fn render_expr_fragment(expr: &Expr, qualify: bool) -> String {
    let mut w = SqlWriter::new(None);
    w.write_expr(expr, 0, qualify);
    w.sql
}
