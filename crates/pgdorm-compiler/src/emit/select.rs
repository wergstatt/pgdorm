//! Helpers for SELECT projection lists and GROUP BY expression parameter deduplication.

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    Expr, FromSource, GroupByItem, JoinClause, JoinCondition, JoinKind, JoinOrigin, SelectColumn,
    SelectItem, UnnestTable,
};
use crate::compose::write_query_ast;
use crate::ddl::{qualify_table, quote_ident};
use crate::writer::SqlWriter;

fn write_select_col(w: &mut SqlWriter, col: &SelectColumn, qualify: bool) {
    if qualify {
        if let Some(t) = &col.table {
            if w.inline_literals {
                crate::ddl_expr::push_table_qualifier(&mut w.sql, t);
            } else {
                w.push_str(&quote_ident(t));
            }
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

pub(super) struct ProjectionCaches<'a> {
    pub(super) select: Vec<(&'a Expr, String)>,
    pub(super) distinct_on: Vec<(&'a Expr, String)>,
}

pub(super) fn write_select_projection<'a>(
    w: &mut SqlWriter,
    items: &'a [SelectItem],
    qualify: bool,
    exists_one: bool,
    record_exprs: bool,
) -> ProjectionCaches<'a> {
    let mut caches = ProjectionCaches {
        select: Vec::new(),
        distinct_on: Vec::new(),
    };
    if exists_one {
        w.push_str("SELECT 1");
        return caches;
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
            for (i, e) in on.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                let start = w.sql.len();
                w.write_expr(e, 0, qualify);
                caches.distinct_on.push((e, w.sql[start..].to_owned()));
            }
            w.push_str(")");
        }
    }
    w.push_str(" ");
    for (i, item) in proj_items.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        write_select_item(w, item, qualify, &mut caches.select, record_exprs);
    }
    caches
}

fn write_group_expr(w: &mut SqlWriter, expr: &Expr, qualify: bool, cache: &[(&Expr, String)]) {
    if let Some((_, rendered)) = cache.iter().find(|(se, _)| se.peel() == expr.peel()) {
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

pub(crate) fn write_from_source(w: &mut SqlWriter, src: &FromSource) {
    match src {
        FromSource::Function { func, alias } => {
            w.write_func_expr(func, true);
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
    }
}

fn leaf_pg_type(mut ty: &PgType) -> &PgType {
    while let PgType::Array(inner) = ty {
        ty = inner;
    }
    ty
}

fn write_unnest_values_param(w: &mut SqlWriter, val: Value, ty: &PgType) {
    let leaf = leaf_pg_type(ty);
    let already_cast = matches!(ty, PgType::Array(_))
        && leaf.uses_text_param_format()
        && !matches!(leaf, PgType::Unknown);
    if already_cast || matches!(leaf, PgType::Unknown) {
        w.push_param(val, ty.clone());
    } else {
        w.push_str("cast(");
        w.push_param(val, ty.clone());
        w.push_str(" AS ");
        w.push_str(&ty.sql_name());
        w.push_str(")");
    }
}

fn write_unnest_values_fallback(w: &mut SqlWriter, u: &UnnestTable) {
    w.mark_uncacheable();
    let row_count = u.column_arrays.first().map_or(0, Vec::len);
    if row_count == 0 {
        w.push_str("(SELECT ");
        for ty in &u.column_types {
            if matches!(leaf_pg_type(ty), PgType::Unknown) {
                w.push_str("NULL, ");
            } else {
                w.push_str("cast(NULL AS ");
                w.push_str(&ty.sql_name());
                w.push_str("), ");
            }
        }
        w.push_str("0::bigint WHERE FALSE) AS ");
    } else {
        w.push_str("(VALUES ");
        let mut ord_buf = itoa::Buffer::new();
        for row_idx in 0..row_count {
            if row_idx > 0 {
                w.push_str(", ");
            }
            w.push_str("(");
            for (ty, arr) in u.column_types.iter().zip(u.column_arrays.iter()) {
                write_unnest_values_param(w, arr[row_idx].clone(), ty);
                w.push_str(", ");
            }
            w.push_str(ord_buf.format(row_idx + 1));
            w.push_str("::bigint)");
        }
        w.push_str(") AS ");
    }
    w.push_str(&quote_ident(&u.alias));
    w.push_str("(");
    w.write_idents(&u.columns);
    w.push_str(", ord)");
}

pub(crate) fn write_unnest_table(w: &mut SqlWriter, u: &UnnestTable) {
    if u.column_types.iter().any(|t| matches!(t, PgType::Array(_))) {
        write_unnest_values_fallback(w, u);
        return;
    }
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
        if j.origin == Some(JoinOrigin::IncludeDecorrelated) {
            w.push_str(" ");
        } else {
            w.push_str(" LATERAL ");
        }
        w.with_indented_parens(|w| w.with_force_qualify(|w| write_query_ast(w, sub)));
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
    write_join_condition_only(w, j);
}

pub(crate) fn write_join_condition_only(w: &mut SqlWriter, j: &JoinClause) {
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
            } else if !matches!(j.kind, JoinKind::Cross)
                && j.lateral_subquery.is_some()
                && j.origin != Some(JoinOrigin::IncludeDecorrelated)
            {
                w.push_str(" ON TRUE");
            }
        }
    }
}
