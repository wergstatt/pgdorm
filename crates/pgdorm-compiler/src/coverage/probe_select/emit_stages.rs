//! Stage-specific SQL writers (`FROM`/joins, flat, grouped, window, bounded).

use super::emit_laterals::{
    write_correlated_lateral_plan, write_filter_stage_with_from, write_lateral_guards,
};
use super::emit_plan::StageEmitMode;
use super::strip_locks_in_ast;
use super::CorrelatedLateral;
use crate::ast::{Expr, FromSource, JoinClause, SelectItem, SelectStmt};
use crate::compose::write_query_ast;
use crate::coverage::extract::{write_probe_bool, ProbeBool};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{
    write_from_source, write_group_by_clause, write_join_clause, write_join_condition_only,
    write_limit_offset, write_unnest_table,
};
use crate::writer::SqlWriter;

pub(super) fn write_flat_select_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    layout: (bool, bool, &[bool]),
    mode: StageEmitMode,
) {
    let (qualify, wrap_base, wrapped_joins) = layout;
    let has_from =
        stmt.unnest_from.is_some() || stmt.from_source.is_some() || !stmt.table.is_empty();
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_filter_stage_with_from(w, items, qualify, has_from, mode, |w| {
        write_from_and_joins(w, stmt, wrap_base, wrapped_joins);
    });
    w.default_schema = prev_schema;
}

pub(super) fn write_from_and_joins(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    wrap_base: bool,
    wrapped_joins: &[bool],
) {
    if let Some(unnest) = &stmt.unnest_from {
        w.push_str("\nFROM ");
        if wrap_base {
            w.push_str("(SELECT true AS _cov_base, * FROM ");
            write_unnest_table(w, unnest);
            w.push_str(") AS ");
            w.push_str(&quote_ident(&unnest.alias));
        } else {
            write_unnest_table(w, unnest);
        }
    } else if let Some(src) = &stmt.from_source {
        w.push_str("\nFROM ");
        if wrap_base {
            let FromSource::Function { alias, .. } = src;
            w.push_str("(SELECT true AS _cov_base, * FROM ");
            write_from_source(w, src);
            w.push_str(") AS ");
            w.push_str(&quote_ident(alias));
        } else {
            write_from_source(w, src);
        }
    } else if !stmt.table.is_empty() {
        let is_cte = stmt.is_cte_ref
            || (stmt.schema.is_none() && w.cte_names.iter().any(|c| c == &stmt.table));
        let eff_schema = stmt.schema.as_deref().or(if is_cte {
            None
        } else {
            w.default_schema.as_deref()
        });
        let q = qualify_table(eff_schema, &stmt.table);
        w.push_str("\nFROM ");
        if wrap_base {
            let alias = stmt.table_alias.as_deref().unwrap_or(&stmt.table);
            w.push_str("(SELECT true AS _cov_base, * FROM ");
            w.push_str(&q);
            w.push_str(") AS ");
            w.push_str(&quote_ident(alias));
        } else {
            w.push_str(&q);
            if let Some(alias) = &stmt.table_alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(alias));
            }
        }
    }
    for (idx, j) in stmt.joins.iter().enumerate() {
        if wrapped_joins.get(idx).copied().unwrap_or(false) {
            write_wrapped_join_clause(w, j, idx);
        } else {
            write_join_clause(w, j);
        }
    }
}

fn write_wrapped_join_clause(w: &mut SqlWriter, j: &JoinClause, idx: usize) {
    w.push_str("\n");
    w.push_str(j.kind.as_sql());
    let marker = format!("_cov_j{idx}");
    let alias = j.alias.as_deref().unwrap_or(&j.table);
    if let Some(sub) = &j.lateral_subquery {
        if j.origin == Some(crate::ast::JoinOrigin::IncludeDecorrelated) {
            w.push_str(" (SELECT true AS ");
        } else {
            w.push_str(" LATERAL (SELECT true AS ");
        }
        w.push_str(&marker);
        w.push_str(", * FROM ");
        w.with_indented_parens(|w| {
            w.with_force_qualify(|w| write_query_ast(w, &strip_locks_in_ast(sub)));
        });
        w.push_str(" AS _cov_lat) AS ");
        w.push_str(&quote_ident(alias));
    } else if let Some(unnest) = &j.unnest {
        w.push_str(" (SELECT true AS ");
        w.push_str(&marker);
        w.push_str(", * FROM ");
        write_unnest_table(w, unnest);
        w.push_str(") AS ");
        w.push_str(&quote_ident(alias));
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
        w.push_str(" (SELECT true AS ");
        w.push_str(&marker);
        w.push_str(", * FROM ");
        w.push_str(&q);
        w.push_str(") AS ");
        w.push_str(&quote_ident(alias));
    }
    write_join_condition_only(w, j);
}

pub(super) fn write_outer_col_agg(
    w: &mut SqlWriter,
    count: usize,
    laterals: &[CorrelatedLateral],
    gate_count: usize,
    mode: StageEmitMode,
) {
    w.push_str("SELECT ");
    let has_laterals = laterals.iter().any(|l| !l.branch_indices.is_empty());
    if count == 0 && !has_laterals {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[");
        let mut first = true;
        for i in 0..count {
            if !first {
                w.push_str(", ");
            }
            first = false;
            w.push_str("count(*) FILTER (WHERE _c");
            w.sql.push_str(w.itoa_buf.format(i));
            w.push_str(") > 0");
        }
        for (li, lat) in laterals.iter().enumerate() {
            for slot in 1..=lat.branch_indices.len() {
                if !first {
                    w.push_str(", ");
                }
                first = false;
                w.push_str("coalesce(bool_or(_l");
                w.sql.push_str(w.itoa_buf.format(li));
                w.push_str("[");
                w.sql.push_str(w.itoa_buf.format(slot));
                w.push_str("]), false)");
            }
        }
        w.push_str("]");
    }
    if let Some(alias) = mode.col_alias {
        w.push_str(" AS ");
        w.push_str(alias);
    }
    if gate_count > 0 {
        w.push_str(", ARRAY[");
        for i in 0..gate_count {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("count(*) FILTER (WHERE _g");
            w.sql.push_str(w.itoa_buf.format(i));
            w.push_str(") > 0");
        }
        w.push_str("] AS ");
        w.push_str(mode.gate_alias);
    }
    w.push_str(if mode.in_lateral {
        "\nFROM LATERAL "
    } else {
        "\nFROM "
    });
}

pub(super) fn write_inner_probe_cols_aliased(
    w: &mut SqlWriter,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    qualify: bool,
) {
    let (probes, laterals, gates) = items;
    let mut first = true;
    for (idx, (_, pb)) in probes.iter().enumerate() {
        if !first {
            w.push_str(", ");
        }
        first = false;
        w.push_str("(");
        write_probe_bool(w, pb, qualify);
        w.push_str(") AS _c");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
    for (idx, pb) in gates.iter().enumerate() {
        if !first {
            w.push_str(", ");
        }
        first = false;
        w.push_str("(");
        write_probe_bool(w, pb, qualify);
        w.push_str(") AS _g");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
    for (idx, lat) in laterals.iter().enumerate() {
        if !first {
            w.push_str(", ");
        }
        first = false;
        if lat.guards.is_empty() {
            w.with_indented_parens(|w| {
                write_correlated_lateral_plan(w, &lat.plan, StageEmitMode::LATERAL_SCALAR);
            });
        } else {
            w.push_str("CASE WHEN ");
            write_lateral_guards(w, &lat.guards, qualify);
            w.push_str(" THEN ");
            w.with_indented_parens(|w| {
                write_correlated_lateral_plan(w, &lat.plan, StageEmitMode::LATERAL_SCALAR);
            });
            w.push_str(" ELSE NULL END");
        }
        w.push_str(" AS _l");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
}

pub(super) fn write_grouped_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    flags: (bool, bool),
    mode: StageEmitMode,
) {
    let (qualify, ungrouped_agg) = flags;
    let (probes, laterals, gates) = items;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), laterals, gates.len(), mode);
    w.with_indented_parens(|w| {
        w.with_group_by_expr_cache(&stmt.group_by, |w| {
            w.push_str("SELECT ");
            write_inner_probe_cols_aliased(w, items, qualify);
            if ungrouped_agg {
                w.push_str(", count(*) AS _cov_agg_anchor");
            }
            write_from_and_joins(w, stmt, false, &[]);
            if let Some(filter) = &stmt.filter {
                w.push_str("\nWHERE ");
                w.write_expr(filter, 0, qualify);
            }
            write_group_by_clause(w, &stmt.group_by, qualify, &[]);
        });
    });
    w.push_str(" AS _cov_g");
    w.default_schema = prev_schema;
}

pub(super) fn write_window_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    flags: (bool, bool),
    mode: StageEmitMode,
) {
    let (qualify, ungrouped_agg) = flags;
    let (probes, laterals, gates) = items;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), laterals, gates.len(), mode);
    w.with_indented_parens(|w| {
        w.with_group_by_expr_cache(&stmt.group_by, |w| {
            w.push_str("SELECT ");
            write_inner_probe_cols_aliased(w, items, qualify);
            if ungrouped_agg {
                w.push_str(", count(*) AS _cov_agg_anchor");
            }
            write_from_and_joins(w, stmt, false, &[]);
            if let Some(filter) = &stmt.filter {
                w.push_str("\nWHERE ");
                w.write_expr(filter, 0, qualify);
            }
            write_group_by_clause(w, &stmt.group_by, qualify, &[]);
            if let Some(having) = &stmt.having {
                w.push_str("\nHAVING ");
                w.write_expr(having, 0, qualify);
            }
        });
    });
    w.push_str(" AS _cov_w");
    w.default_schema = prev_schema;
}

pub(super) fn write_bounded_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    flags: (bool, bool),
    mode: StageEmitMode,
) {
    let (probes, laterals, gates) = items;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), laterals, gates.len(), mode);
    w.with_indented_parens(|w| {
        write_bounded_select_inner(w, stmt, items, flags);
    });
    w.push_str(" AS _cov_b");
    w.default_schema = prev_schema;
}

fn write_bounded_select_inner(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    flags: (bool, bool),
) {
    let (qualify, ungrouped_agg) = flags;
    let distinct_on = match stmt.items.first() {
        Some(SelectItem::Distinct(on)) => Some(on.as_slice()),
        _ => None,
    };
    let has_distinct_on = distinct_on.is_some_and(|on| !on.is_empty());
    let is_plain_distinct = distinct_on.is_some_and(<[Expr]>::is_empty);
    let has_bounds = stmt.limit.is_some() || stmt.offset.is_some();

    w.with_group_by_expr_cache(&stmt.group_by, |w| {
        w.push_str("SELECT");
        let mut distinct_on_cache = Vec::new();
        if let Some(on) = distinct_on {
            if !on.is_empty() {
                w.push_str(" DISTINCT ON (");
                for (i, e) in on.iter().enumerate() {
                    if i > 0 {
                        w.push_str(", ");
                    }
                    let start = w.sql.len();
                    w.write_expr(e, 0, qualify);
                    distinct_on_cache.push((e, w.sql[start..].to_owned()));
                }
                w.push_str(")");
            } else if has_bounds {
                w.push_str(" DISTINCT");
            }
        }
        w.push_str(" ");
        write_inner_probe_cols_aliased(w, items, qualify);
        if is_plain_distinct && has_bounds {
            write_distinct_order_items(w, &stmt.items, qualify);
        }
        if ungrouped_agg {
            w.push_str(", count(*) AS _cov_agg_anchor");
        }
        write_from_and_joins(w, stmt, false, &[]);
        if let Some(filter) = &stmt.filter {
            w.push_str("\nWHERE ");
            w.write_expr(filter, 0, qualify);
        }
        write_group_by_clause(w, &stmt.group_by, qualify, &[]);
        if let Some(having) = &stmt.having {
            w.push_str("\nHAVING ");
            w.write_expr(having, 0, qualify);
        }
        if (has_distinct_on || has_bounds) && !stmt.order_by.is_empty() {
            w.push_str("\nORDER BY ");
            let q = if qualify {
                crate::writer::OrderQualify::Table
            } else {
                crate::writer::OrderQualify::None
            };
            w.write_order_by_cached(&stmt.order_by, q, &distinct_on_cache);
        }
        write_limit_offset(w, stmt);
    });
}

fn write_distinct_order_items(w: &mut SqlWriter, items: &[SelectItem], qualify: bool) {
    for (idx, item) in items.iter().enumerate() {
        match item {
            SelectItem::Distinct(_) => {}
            SelectItem::Column(c) => {
                w.push_str(", ");
                if qualify {
                    if let Some(t) = &c.table {
                        w.push_str(&quote_ident(t));
                        w.push_str(".");
                    }
                }
                w.push_str(&quote_ident(&c.name));
                w.push_str(" AS _cov_u");
                w.sql.push_str(w.itoa_buf.format(idx));
            }
            SelectItem::Expr { expr, alias } => {
                w.push_str(", ");
                w.write_expr(expr, 0, qualify);
                w.push_str(" AS ");
                match alias {
                    Some(a) if !a.starts_with("_c") && !a.starts_with("_g") => {
                        w.push_str(&quote_ident(a));
                    }
                    _ => {
                        w.push_str("_cov_u");
                        w.sql.push_str(w.itoa_buf.format(idx));
                    }
                }
            }
        }
    }
}
