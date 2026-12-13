//! Helpers for SELECT projection lists and GROUP BY expression parameter deduplication.

use pgdorm_ir::Value;

use crate::ast::{
    Expr, FuncExpr, GroupByItem, JoinClause, JoinCondition, JoinKind, SelectColumn, SelectItem,
    SelectStmt, UnnestTable,
};
use crate::compose::write_query_ast;
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{write_select_body, write_select_tail};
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
    w.push_str("SELECT");
    if let Some(on) = distinct_on {
        w.push_str(" DISTINCT");
        if !on.is_empty() {
            w.push_str(" ON (");
            w.write_sep(on, ", ", |w, e| w.write_expr(e, 0, qualify));
            w.push_str(")");
        }
    }
    w.push_str(" ");
    for (i, item) in proj_items.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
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

pub(crate) fn write_group_by_clause(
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
        GroupByItem::Cube(exprs) => {
            w.push_str("CUBE (");
            w.write_sep(exprs, ", ", |w, e| write_group_expr(w, e, qualify, cache));
            w.push_str(")");
        }
        GroupByItem::GroupingSets(sets) => {
            w.push_str("GROUPING SETS (");
            w.write_sep(sets, ", ", |w, set| {
                w.push_str("(");
                w.write_sep(set, ", ", |w, e| write_group_expr(w, e, qualify, cache));
                w.push_str(")");
            });
            w.push_str(")");
        }
    });
}

pub(crate) fn write_unnest_table(w: &mut SqlWriter, u: &UnnestTable) {
    w.push_str("unnest(");
    for (i, (ty, arr)) in u
        .column_types
        .iter()
        .zip(u.column_arrays.iter())
        .enumerate()
    {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_array_bind(Value::Array(ty.clone(), arr.clone()), ty, None);
    }
    w.push_str(") WITH ORDINALITY AS ");
    w.push_str(&quote_ident(&u.alias));
    w.push_str("(");
    w.write_idents(&u.columns);
    w.push_str(", ord)");
}

pub(crate) fn write_join_clause(w: &mut SqlWriter, j: &JoinClause) {
    w.push_str("\n");
    let cross_filtered = matches!(j.kind, JoinKind::Cross) && j.extra_filter.is_some();
    w.push_str(if cross_filtered {
        "JOIN"
    } else {
        j.kind.as_sql()
    });
    if let Some(sub) = &j.lateral_subquery {
        w.push_str(" LATERAL ");
        w.with_indented_parens(|w| write_query_ast(w, sub));
        w.push_str(" AS ");
        w.push_str(&quote_ident(j.alias.as_deref().unwrap_or(&j.table)));
    } else if let Some(unnest) = &j.unnest {
        w.push_str(" ");
        write_unnest_table(w, unnest);
    } else {
        let is_cte = j.schema.is_none() && w.cte_names.iter().any(|c| c == &j.table);
        let q = qualify_table(
            j.schema.as_deref().or(if is_cte {
                None
            } else {
                w.default_schema.as_deref()
            }),
            &j.table,
        );
        w.push_str(" ");
        w.push_str(&q);
        if let Some(alias) = &j.alias {
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
    }
    match &j.condition {
        JoinCondition::Using(cols) => {
            w.push_str(" USING (");
            w.write_idents(cols);
            w.push_str(")");
        }
        JoinCondition::On(pairs) => {
            w.push_str(" ON ");
            w.write_sep(pairs, " AND ", |w, (lt, lc, rt, rc)| {
                w.push_str(&quote_ident(lt));
                w.push_str(".");
                w.push_str(&quote_ident(lc));
                w.push_str(" = ");
                w.push_str(&quote_ident(rt));
                w.push_str(".");
                w.push_str(&quote_ident(rc));
            });
            if let Some(extra) = &j.extra_filter {
                w.push_str(" AND ");
                w.write_expr(extra, 2, true);
            }
        }
        JoinCondition::OnExpr(expr) => {
            w.push_str(" ON ");
            let prec = if j.extra_filter.is_some() { 2 } else { 0 };
            w.write_expr(expr, prec, true);
            if let Some(extra) = &j.extra_filter {
                w.push_str(" AND ");
                w.write_expr(extra, 2, true);
            }
        }
        JoinCondition::None => {
            if let Some(extra) = &j.extra_filter {
                w.push_str(" ON ");
                w.write_expr(extra, 0, true);
            } else if !matches!(j.kind, JoinKind::Cross) && j.lateral_subquery.is_some() {
                w.push_str(" ON TRUE");
            }
        }
    }
}

pub(crate) fn hoist_windows(expr: &Expr, hoisted: &mut Vec<(String, Expr)>) -> Expr {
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
        | Expr::UnaryMinus(_)
        | Expr::InList { .. }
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
        Expr::UnaryMinus(e) => Expr::UnaryMinus(Box::new(hoist_windows(e, hoisted))),
        Expr::InList {
            expr: e,
            list,
            negated,
        } => Expr::InList {
            expr: Box::new(hoist_windows(e, hoisted)),
            list: list.iter().map(|i| hoist_windows(i, hoisted)).collect(),
            negated: *negated,
        },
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

type OuterQualifyCols = Vec<(String, Option<String>)>;

fn prepare_qualify_items(
    stmt: &SelectStmt,
    inner_stmt: &mut SelectStmt,
) -> (Option<OuterQualifyCols>, SelectStmt) {
    let mut seen: Vec<String> = Vec::new();
    let mut outer_proj: Option<OuterQualifyCols> = Some(Vec::new());
    for (idx, item) in inner_stmt.items.iter_mut().enumerate() {
        let orig_name = match item {
            SelectItem::Distinct(_) => continue,
            SelectItem::Column(col) => col.name.clone(),
            SelectItem::Expr {
                alias: Some(alias), ..
            } => alias.clone(),
            SelectItem::Expr {
                expr: Expr::Column { name, .. },
                alias: None,
            } => name.clone(),
            SelectItem::Expr { alias: None, .. } => {
                outer_proj = None;
                continue;
            }
        };
        if seen.iter().any(|s| s == &orig_name) {
            let internal = format!("_q_c{idx}");
            match item {
                SelectItem::Column(col) => {
                    *item = SelectItem::Expr {
                        expr: Expr::Column {
                            table: col.table.clone(),
                            name: col.name.clone(),
                        },
                        alias: Some(internal.clone()),
                    };
                }
                SelectItem::Expr { alias, .. } => *alias = Some(internal.clone()),
                SelectItem::Distinct(_) => {}
            }
            if let Some(proj) = &mut outer_proj {
                proj.push((internal, Some(orig_name)));
            }
        } else {
            seen.push(orig_name.clone());
            if let Some(proj) = &mut outer_proj {
                proj.push((orig_name, None));
            }
        }
    }
    let mut tail_stmt = stmt.clone();
    for (idx, ob) in tail_stmt.order_by.iter_mut().enumerate() {
        if !(ob.expr.is_none() && !ob.column.is_empty() && seen.contains(&ob.column)) {
            let alias = format!("_q_o{idx}");
            let expr = ob.expr.clone().unwrap_or_else(|| Expr::Column {
                table: ob.table.clone(),
                name: ob.column.clone(),
            });
            inner_stmt.items.push(SelectItem::Expr {
                expr,
                alias: Some(alias.clone()),
            });
            ob.table = None;
            ob.column = alias;
            ob.expr = None;
        }
    }
    (outer_proj.filter(|p| !p.is_empty()), tail_stmt)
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
    let mut inner_stmt = stmt.clone();
    let orig_item_count = inner_stmt.items.len();
    let (outer_proj, tail_stmt) = prepare_qualify_items(stmt, &mut inner_stmt);
    let added_extra = !hoisted.is_empty() || inner_stmt.items.len() > orig_item_count;
    let renamed_dups = outer_proj
        .as_ref()
        .is_some_and(|p| p.iter().any(|(_, a)| a.is_some()));

    if !added_extra && !renamed_dups {
        w.push_str("SELECT *\nFROM ");
        w.with_indented_parens(|w| write_select_body(w, stmt, false, force_qualify, exists_one));
        w.push_str(" AS _q\nWHERE ");
        w.write_expr(qualify_expr, 0, false);
        write_select_tail(w, stmt, false);
        return;
    }

    if let Some(proj) = outer_proj {
        w.push_str("SELECT ");
        w.write_sep(&proj, ", ", |w, (src, alias)| {
            w.push_str(&quote_ident(src));
            if let Some(a) = alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(a));
            }
        });
        w.push_str("\nFROM ");
    } else {
        w.push_str("SELECT *\nFROM ");
    }
    for (alias, win_expr) in hoisted {
        inner_stmt.items.push(SelectItem::Expr {
            expr: win_expr,
            alias: Some(alias),
        });
    }
    w.with_indented_parens(|w| write_select_body(w, &inner_stmt, false, force_qualify, exists_one));
    w.push_str(" AS _q\nWHERE ");
    w.write_expr(&rewritten, 0, false);
    write_select_tail(w, &tail_stmt, false);
}
