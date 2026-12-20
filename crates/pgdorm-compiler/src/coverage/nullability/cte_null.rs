//! Static NOT NULL propagation through `WITH` and `WITH RECURSIVE` CTE projections.
//!
//! Computes a greatest fixed point across recursive CTE base and recursive arms, registers
//! PostgreSQL's always-non-null `SEARCH ... SET` and `CYCLE ... SET ... USING` synthetic columns,
//! and mirrors `CYCLE` CTEs onto their internal `_cov_nc_<name>` non-cycle probe alias.

use crate::ast::{Expr, SelectItem, SelectStmt};
use crate::compose::{CteDef, QueryAst};
use crate::coverage::nullability::{expr_can_be_null, is_cte_relation, NullabilityEnv};
use crate::coverage::types::SchemaNullability;

/// Register inferred NOT NULL columns for `cte` into `schema` (and `_cov_nc_<name>` for `CYCLE`).
pub(crate) fn register_cte_nullability(
    cte: &CteDef,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &mut SchemaNullability,
    active_ctes: &[String],
) {
    let synthetic = collect_synthetic_not_null(cte);
    let shadows_outer = active_ctes.iter().any(|c| c == &cte.name);
    let mut final_cols =
        match infer_query_projected_not_null(&cte.base, outer_env, schema, active_ctes) {
            Some(base_proj) => {
                let names: Vec<Option<String>> = (0..base_proj.len())
                    .map(|i| {
                        cte.columns
                            .get(i)
                            .cloned()
                            .or_else(|| base_proj[i].0.clone())
                    })
                    .collect();
                let mut nn_flags: Vec<bool> = base_proj.iter().map(|(_, nn)| *nn).collect();
                if cte.recursive {
                    if let Some((_, step)) = &cte.recursive_step {
                        nn_flags = converge_recursive_not_null(
                            cte,
                            (&names, nn_flags, &synthetic),
                            step,
                            (outer_env, schema, active_ctes),
                        );
                    }
                }
                collect_named_not_null(&names, &nn_flags)
            }
            None => infer_wildcard_fallback(cte, schema, active_ctes, shadows_outer),
        };
    extend_unique(&mut final_cols, &synthetic);
    set_cte_not_null(schema, &cte.name, &final_cols);
    if cte.recursive && cte.cycle.is_some() {
        let nc_name = format!("_cov_nc_{}", cte.name);
        set_cte_not_null(schema, &nc_name, &final_cols);
    }
}

fn collect_synthetic_not_null(cte: &CteDef) -> Vec<String> {
    let mut out = Vec::new();
    if let Some(search) = &cte.search {
        out.push(search.set_column.clone());
    }
    if let Some(cycle) = &cte.cycle {
        out.push(cycle.set_column.clone());
        out.push(cycle.using_column.clone());
    }
    out
}

fn converge_recursive_not_null(
    cte: &CteDef,
    state: (&[Option<String>], Vec<bool>, &[String]),
    step: &QueryAst,
    ctx: (
        Option<&NullabilityEnv<'_>>,
        &mut SchemaNullability,
        &[String],
    ),
) -> Vec<bool> {
    let (names, mut nn_flags, synthetic) = state;
    let (outer_env, schema, active_ctes) = ctx;
    let mut active_with_self = active_ctes.to_vec();
    if !active_with_self.iter().any(|c| c == &cte.name) {
        active_with_self.push(cte.name.clone());
    }
    // Greatest fixed point: flags only transition `true -> false`, converging in <= N+1 steps.
    loop {
        let mut cur_cols = collect_named_not_null(names, &nn_flags);
        extend_unique(&mut cur_cols, synthetic);
        set_cte_not_null(schema, &cte.name, &cur_cols);
        let next_flags =
            match infer_query_projected_not_null(step, outer_env, schema, &active_with_self) {
                Some(step_proj) if step_proj.len() == nn_flags.len() => nn_flags
                    .iter()
                    .zip(step_proj.iter())
                    .map(|(&b, (_, s))| b && *s)
                    .collect(),
                _ => vec![false; nn_flags.len()],
            };
        if next_flags == nn_flags {
            return nn_flags;
        }
        nn_flags = next_flags;
    }
}

fn infer_wildcard_fallback(
    cte: &CteDef,
    schema: &SchemaNullability,
    active_ctes: &[String],
    shadows_outer: bool,
) -> Vec<String> {
    if !cte.recursive && cte.columns.is_empty() {
        if let QueryAst::Select(sel) = &cte.base {
            if let Some(cols) = infer_single_star_not_null(sel, schema, active_ctes) {
                return cols;
            }
        }
    }
    if shadows_outer {
        return Vec::new();
    }
    schema
        .not_null_cols
        .get(&format!("cte:{}", cte.name))
        .cloned()
        .unwrap_or_default()
}

fn infer_single_star_not_null(
    sel: &SelectStmt,
    schema: &SchemaNullability,
    active_ctes: &[String],
) -> Option<Vec<String>> {
    if !sel.joins.is_empty()
        || !sel.group_by.is_empty()
        || sel.unnest_from.is_some()
        || sel.from_source.is_some()
        || sel.table.is_empty()
    {
        return None;
    }
    let mut non_distinct = sel
        .items
        .iter()
        .filter(|it| !matches!(it, SelectItem::Distinct(_)));
    let first = non_distinct.next()?;
    if non_distinct.next().is_some() {
        return None;
    }
    if !matches!(
        first,
        SelectItem::Expr {
            expr: Expr::Star,
            alias: None
        }
    ) {
        return None;
    }
    if sel.is_cte_ref || is_cte_relation(sel.schema.as_deref(), &sel.table, active_ctes) {
        schema
            .not_null_cols
            .get(&format!("cte:{}", sel.table))
            .cloned()
    } else {
        schema
            .lookup_not_null(sel.schema.as_deref(), &sel.table)
            .map(<[String]>::to_vec)
    }
}

fn infer_query_projected_not_null(
    ast: &QueryAst,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &SchemaNullability,
    active_ctes: &[String],
) -> Option<Vec<(Option<String>, bool)>> {
    match ast {
        QueryAst::Select(sel) => {
            infer_select_projected_not_null(sel, outer_env, schema, active_ctes)
        }
        QueryAst::SetOp(so) => {
            let left = infer_query_projected_not_null(&so.left, outer_env, schema, active_ctes)?;
            let right = infer_query_projected_not_null(&so.right, outer_env, schema, active_ctes)?;
            if left.len() != right.len() {
                return None;
            }
            Some(
                left.into_iter()
                    .zip(right)
                    .map(|((lname, lnn), (_, rnn))| (lname, lnn && rnn))
                    .collect(),
            )
        }
        QueryAst::With(nested) => {
            let mut nested_schema = schema.clone();
            let mut nested_active = active_ctes.to_vec();
            for c in &nested.ctes {
                register_cte_nullability(c, outer_env, &mut nested_schema, &nested_active);
                nested_active.push(c.name.clone());
                if c.recursive && c.cycle.is_some() {
                    nested_active.push(format!("_cov_nc_{}", c.name));
                }
            }
            infer_query_projected_not_null(&nested.main, outer_env, &nested_schema, &nested_active)
        }
        _ => None,
    }
}

fn infer_select_projected_not_null(
    sel: &SelectStmt,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &SchemaNullability,
    active_ctes: &[String],
) -> Option<Vec<(Option<String>, bool)>> {
    let base_env = NullabilityEnv::from_select_with_ctes(sel, schema, active_ctes);
    let env = match outer_env {
        Some(outer) => base_env.with_outer_scope(outer),
        None => base_env,
    };
    let post_env = env.with_grouping_nulls(&sel.group_by);
    let mut out = Vec::with_capacity(sel.items.len());
    for item in &sel.items {
        match item {
            SelectItem::Distinct(_) => {}
            SelectItem::Column(c) => {
                let is_nn = !post_env.is_column_nullable(c.table.as_deref(), &c.name);
                out.push((Some(c.name.clone()), is_nn));
            }
            SelectItem::Expr { expr, alias } => {
                if matches!(expr.peel(), Expr::Star | Expr::QualifiedStar(_)) {
                    return None;
                }
                let is_nn = !expr_can_be_null(expr, &post_env);
                let col_name = alias.clone().or_else(|| inferred_expr_col_name(expr));
                out.push((col_name, is_nn));
            }
        }
    }
    Some(out)
}

fn inferred_expr_col_name(expr: &Expr) -> Option<String> {
    match expr.peel() {
        Expr::Column { name, .. } => Some(name.clone()),
        _ => None,
    }
}

fn collect_named_not_null(names: &[Option<String>], nn_flags: &[bool]) -> Vec<String> {
    let mut out = Vec::new();
    for (name, &is_nn) in names.iter().zip(nn_flags.iter()) {
        if is_nn {
            if let Some(col) = name {
                if !out.iter().any(|existing| existing == col) {
                    out.push(col.clone());
                }
            }
        }
    }
    out
}

fn extend_unique(dst: &mut Vec<String>, extra: &[String]) {
    for col in extra {
        if !dst.iter().any(|existing| existing == col) {
            dst.push(col.clone());
        }
    }
}

fn set_cte_not_null(schema: &mut SchemaNullability, cte_name: &str, cols: &[String]) {
    let key = format!("cte:{cte_name}");
    if cols.is_empty() {
        schema.not_null_cols.remove(&key);
    } else {
        schema.not_null_cols.insert(key, cols.to_vec());
    }
}
