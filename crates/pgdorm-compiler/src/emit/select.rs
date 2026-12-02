//! Helpers for SELECT projection lists and GROUP BY expression parameter deduplication.

use crate::ast::{Expr, GroupByItem, SelectColumn, SelectItem};
use crate::ddl::quote_ident;
use crate::writer::SqlWriter;

fn write_select_col(w: &mut SqlWriter, col: &SelectColumn, qualify: bool) {
    if qualify {
        if let Some(t) = &col.table {
            w.push_str(&quote_ident(t));
            w.push_str(".");
        }
    }
    w.push_str(&quote_ident(&col.name));
}

fn write_select_item<'a>(
    w: &mut SqlWriter,
    item: &'a SelectItem,
    qualify: bool,
    cache: &mut Vec<(&'a Expr, String)>,
    record_exprs: bool,
) {
    match item {
        SelectItem::Column(col) => write_select_col(w, col, qualify),
        SelectItem::Expr { expr, alias } => {
            let start = w.sql.len();
            w.write_expr(expr, 0, qualify);
            if record_exprs {
                cache.push((expr, w.sql[start..].to_owned()));
            }
            if let Some(a) = alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(a));
            }
        }
        SelectItem::Distinct(_) => unreachable!("SelectItem::Distinct handled in projection head"),
    }
}

pub(super) fn write_select_projection<'a>(
    w: &mut SqlWriter,
    items: &'a [SelectItem],
    qualify: bool,
    exists_one: bool,
    record_exprs: bool,
) -> Vec<(&'a Expr, String)> {
    let mut cache = Vec::new();
    if exists_one {
        w.push_str("SELECT 1");
        return cache;
    }
    let (distinct_on, proj_items) = match items.split_first() {
        Some((SelectItem::Distinct(on), rest)) => (Some(on.as_slice()), rest),
        _ => (None, items),
    };
    let multiline = proj_items.len() > 3;
    w.push_str("SELECT");
    if let Some(on) = distinct_on {
        w.push_str(" DISTINCT");
        if !on.is_empty() {
            w.push_str(" ON (");
            w.write_sep(on, ", ", |w, e| w.write_expr(e, 0, qualify));
            w.push_str(")");
        }
    }
    w.push_str(if multiline { "\n" } else { " " });
    for (i, item) in proj_items.iter().enumerate() {
        if i > 0 {
            w.push_str(if multiline { ",\n" } else { ", " });
        }
        if multiline {
            w.push_str("  ");
        }
        write_select_item(w, item, qualify, &mut cache, record_exprs);
    }
    cache
}

fn write_group_expr(w: &mut SqlWriter, expr: &Expr, qualify: bool, cache: &[(&Expr, String)]) {
    if let Some((_, rendered)) = cache.iter().find(|(se, _)| *se == expr) {
        w.push_str(rendered);
    } else {
        w.write_expr(expr, 0, qualify);
    }
}

pub(super) fn write_group_by_clause(
    w: &mut SqlWriter,
    group_by: &[GroupByItem],
    qualify: bool,
    cache: &[(&Expr, String)],
) {
    if group_by.is_empty() {
        return;
    }
    w.push_str("\nGROUP BY ");
    w.write_sep(group_by, ", ", |w, g| match g {
        GroupByItem::Expr(e) => write_group_expr(w, e, qualify, cache),
        GroupByItem::Rollup(exprs) => {
            w.push_str("ROLLUP (");
            w.write_sep(exprs, ", ", |w, e| write_group_expr(w, e, qualify, cache));
            w.push_str(")");
        }
    });
}
