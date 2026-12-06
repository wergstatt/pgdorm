//! `QUALIFY` clause window-function hoisting so inline `OVER (...)` predicates are evaluated in
//! the inner `SELECT` list without leaking synthetic `"_q_w*"` columns to the outer projection.

use crate::ast::{Expr, FuncExpr, SelectItem, SelectStmt};
use crate::ddl::quote_ident;
use crate::emit::{write_select_body, write_select_tail};
use crate::writer::SqlWriter;

fn hoist_windows(expr: &Expr, hoisted: &mut Vec<(String, Expr)>) -> Expr {
    match expr {
        Expr::Func(f) if f.over.is_some() => {
            let alias = format!("_q_w{}", hoisted.len());
            hoisted.push((alias.clone(), expr.clone()));
            Expr::Column {
                table: None,
                name: alias,
            }
        }
        Expr::Binary { left, op, right } => Expr::Binary {
            left: Box::new(hoist_windows(left, hoisted)),
            op: *op,
            right: Box::new(hoist_windows(right, hoisted)),
        },
        Expr::EqAny {
            expr: e,
            elem_type,
            values,
        } => Expr::EqAny {
            expr: Box::new(hoist_windows(e, hoisted)),
            elem_type: elem_type.clone(),
            values: values.clone(),
        },
        Expr::EqAnySlot {
            expr: e,
            name,
            elem_type,
        } => Expr::EqAnySlot {
            expr: Box::new(hoist_windows(e, hoisted)),
            name: name.clone(),
            elem_type: elem_type.clone(),
        },
        Expr::NeAll {
            expr: e,
            elem_type,
            values,
        } => Expr::NeAll {
            expr: Box::new(hoist_windows(e, hoisted)),
            elem_type: elem_type.clone(),
            values: values.clone(),
        },
        Expr::Between {
            expr: e,
            low,
            high,
            negated,
        } => Expr::Between {
            expr: Box::new(hoist_windows(e, hoisted)),
            low: Box::new(hoist_windows(low, hoisted)),
            high: Box::new(hoist_windows(high, hoisted)),
            negated: *negated,
        },
        Expr::IsBool {
            expr: e,
            expected,
            negated,
        } => Expr::IsBool {
            expr: Box::new(hoist_windows(e, hoisted)),
            expected: *expected,
            negated: *negated,
        },
        Expr::Case { whens, else_expr } => Expr::Case {
            whens: whens
                .iter()
                .map(|(c, r)| (hoist_windows(c, hoisted), hoist_windows(r, hoisted)))
                .collect(),
            else_expr: else_expr
                .as_ref()
                .map(|e| Box::new(hoist_windows(e, hoisted))),
        },
        Expr::Collate { .. }
        | Expr::AtTimeZone { .. }
        | Expr::IsNull(_)
        | Expr::IsNotNull(_)
        | Expr::Not(_)
        | Expr::Tuple(_)
        | Expr::Cast { .. }
        | Expr::Extract { .. }
        | Expr::Func(_) => hoist_windows_misc(expr, hoisted),
        _ => expr.clone(),
    }
}

fn hoist_windows_misc(expr: &Expr, hoisted: &mut Vec<(String, Expr)>) -> Expr {
    match expr {
        Expr::Collate { expr: e, collation } => Expr::Collate {
            expr: Box::new(hoist_windows(e, hoisted)),
            collation: collation.clone(),
        },
        Expr::AtTimeZone { expr: e, tz } => Expr::AtTimeZone {
            expr: Box::new(hoist_windows(e, hoisted)),
            tz: Box::new(hoist_windows(tz, hoisted)),
        },
        Expr::IsNull(e) => Expr::IsNull(Box::new(hoist_windows(e, hoisted))),
        Expr::IsNotNull(e) => Expr::IsNotNull(Box::new(hoist_windows(e, hoisted))),
        Expr::Not(e) => Expr::Not(Box::new(hoist_windows(e, hoisted))),
        Expr::Tuple(items) => {
            Expr::Tuple(items.iter().map(|i| hoist_windows(i, hoisted)).collect())
        }
        Expr::Cast { expr: e, pg_type } => Expr::Cast {
            expr: Box::new(hoist_windows(e, hoisted)),
            pg_type: pg_type.clone(),
        },
        Expr::Extract { field, source } => Expr::Extract {
            field: *field,
            source: Box::new(hoist_windows(source, hoisted)),
        },
        Expr::Func(func) if func.over.is_none() => Expr::Func(Box::new(FuncExpr {
            name: func.name.clone(),
            args: func
                .args
                .iter()
                .map(|a| hoist_windows(a, hoisted))
                .collect(),
            distinct: func.distinct,
            order_by: func.order_by.clone(),
            within_group: func.within_group.clone(),
            filter: func
                .filter
                .as_ref()
                .map(|f| Box::new(hoist_windows(f, hoisted))),
            over: None,
        })),
        _ => expr.clone(),
    }
}

fn outer_projection_names(items: &[SelectItem]) -> Option<Vec<&str>> {
    let mut names = Vec::new();
    for item in items {
        match item {
            SelectItem::Distinct(_) => {}
            SelectItem::Column(col) => names.push(col.name.as_str()),
            SelectItem::Expr {
                alias: Some(alias), ..
            } => names.push(alias.as_str()),
            SelectItem::Expr {
                expr: Expr::Column { name, .. },
                alias: None,
            } => names.push(name.as_str()),
            SelectItem::Expr { alias: None, .. } => return None,
        }
    }
    (!names.is_empty()).then_some(names)
}

pub(super) fn write_select_with_qualify(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    qualify_expr: &Expr,
    force_qualify: bool,
    exists_one: bool,
) {
    let mut hoisted = Vec::new();
    let rewritten = hoist_windows(qualify_expr, &mut hoisted);
    if hoisted.is_empty() {
        w.push_str("SELECT *\nFROM ");
        w.with_indented_parens(|w| write_select_body(w, stmt, false, force_qualify, exists_one));
        w.push_str(" AS _q\nWHERE ");
        w.write_expr(qualify_expr, 0, false);
        write_select_tail(w, stmt, false);
        return;
    }

    if let Some(names) = outer_projection_names(&stmt.items) {
        w.push_str("SELECT ");
        w.write_sep(&names, ", ", |w, n| w.push_str(&quote_ident(n)));
        w.push_str("\nFROM ");
    } else {
        w.push_str("SELECT *\nFROM ");
    }
    let mut inner_stmt = stmt.clone();
    for (alias, win_expr) in hoisted {
        inner_stmt.items.push(SelectItem::Expr {
            expr: win_expr,
            alias: Some(alias),
        });
    }
    w.with_indented_parens(|w| write_select_body(w, &inner_stmt, false, force_qualify, exists_one));
    w.push_str(" AS _q\nWHERE ");
    w.write_expr(&rewritten, 0, false);
    write_select_tail(w, stmt, false);
}
