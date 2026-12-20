//! Pre-mutation shadow probes for `UPDATE`, `DELETE`, `INSERT [ON CONFLICT]`, and `MERGE`.

mod custom_sql;
mod insert;
mod merge;
mod merge_clauses;
mod on_conflict;
mod update_delete;

pub(crate) use custom_sql::{write_custom_cte, write_custom_from};
pub(crate) use insert::{
    collect_insert_from_select_probe, collect_insert_many_probe, collect_insert_probe,
};
pub(crate) use merge::collect_merge_probe;
pub(crate) use update_delete::{collect_delete_probe, collect_update_probe};

use std::collections::HashMap;

use crate::ast::{Expr, ReturningItem, UpdateValue};
use crate::coverage::extract::{
    extract_expr_branches, rewrite_excluded_in_expr, BranchCatalog, CorrelatedSubquery, ExtractCtx,
    ProbeBool, StageProbes,
};
use crate::coverage::nullability::{is_cte_relation, NullabilityEnv};
use crate::coverage::types::{ResultDerivedRule, SqlBranchKind};

fn register_from_tables(
    env: &mut NullabilityEnv<'_>,
    tables: &[crate::ast::FromTable],
    active_ctes: &[String],
) {
    for ft in tables {
        if let Some(u) = &ft.unnest {
            env.shadowed_relations.insert(u.alias.clone());
        } else if ft.is_cte_ref || is_cte_relation(ft.schema.as_deref(), &ft.table, active_ctes) {
            let rel = ft.alias.as_deref().unwrap_or(&ft.table).to_owned();
            env.shadowed_relations.insert(rel.clone());
            env.cte_aliases.insert(rel, ft.table.clone());
        } else {
            let entry = (ft.schema.clone(), ft.table.clone());
            env.alias_to_table.insert(ft.table.clone(), entry.clone());
            if let Some(a) = &ft.alias {
                env.alias_to_table.insert(a.clone(), entry);
            }
        }
    }
}

pub(super) fn push_optimistic_lock_branches(catalog: &mut BranchCatalog, table: &str) {
    let frag = format!("UPDATE {table} (optimistic lock)");
    catalog.with_provenance(Some("optimistic_lock".to_owned()), None, |catalog| {
        let decision_id = catalog.next_decision_id();
        catalog.push_result_derived(
            (decision_id, SqlBranchKind::OptimisticLock),
            "matched",
            frag.clone(),
            format!("optimistic lock UPDATE on `{table}` matched (1 row updated)"),
            |branch_index| ResultDerivedRule::DmlNonZero { branch_index },
        );
        catalog.push_result_derived(
            (decision_id, SqlBranchKind::OptimisticLock),
            "conflict",
            frag,
            format!("optimistic lock UPDATE on `{table}` conflicted (0 rows updated)"),
            |branch_index| ResultDerivedRule::DmlZero { branch_index },
        );
    });
}

pub(super) fn push_dml_match_branches(catalog: &mut BranchCatalog, table: &str, verb: &str) {
    let decision_id = catalog.next_decision_id();
    let frag = format!("{verb} {table}");
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::DmlMatch),
        "non_zero_rows",
        frag.clone(),
        format!("{verb} on `{table}` affected >= 1 row"),
        |branch_index| ResultDerivedRule::DmlNonZero { branch_index },
    );
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::DmlMatch),
        "zero_rows",
        frag,
        format!("{verb} on `{table}` affected 0 rows"),
        |branch_index| ResultDerivedRule::DmlZero { branch_index },
    );
}

pub(super) fn extract_returning_exprs(
    items: &[ReturningItem],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    for item in items {
        if let Some(expr) = item.expr() {
            extract_expr_branches(expr, guards, ctx);
        }
    }
}

pub(super) fn build_update_post_map(
    sets: &[(String, UpdateValue)],
    excluded_alias: Option<&str>,
) -> HashMap<String, Expr> {
    let mut map = HashMap::with_capacity(sets.len());
    for (col, val) in sets {
        let expr = match val {
            UpdateValue::Param(v, ty) => Expr::Param {
                value: v.clone(),
                pg_type: ty.clone(),
            },
            UpdateValue::Expr(e) => match excluded_alias {
                Some(alias) => rewrite_excluded_in_expr(e, alias),
                None => e.clone(),
            },
        };
        map.insert(col.clone(), expr);
    }
    map
}

pub(super) fn append_transformed_stage(
    dst: &mut StageProbes,
    src: StageProbes,
    transform: impl Fn(ProbeBool) -> ProbeBool,
) {
    for (idx, pb) in src.probes {
        dst.probes.push((idx, transform(pb)));
    }
    let gate_offset = dst.gates.len();
    for g in src.gates {
        dst.gates.push(transform(g));
    }
    for (sub, slot) in src.subqueries {
        dst.subqueries.push((sub, slot.map(|s| s + gate_offset)));
    }
    for corr in src.correlated {
        dst.correlated.push(CorrelatedSubquery {
            ast: corr.ast,
            guards: corr.guards.into_iter().map(&transform).collect(),
        });
    }
}

pub(super) fn expr_target_cols_available(
    expr: &Expr,
    target_table: &str,
    has_col: &impl Fn(&str) -> bool,
) -> bool {
    match expr {
        Expr::Column { table, name } => {
            if table.as_deref().is_none_or(|t| t == target_table) {
                has_col(name)
            } else {
                true
            }
        }
        Expr::Binary { left, right, .. } => {
            expr_target_cols_available(left, target_table, has_col)
                && expr_target_cols_available(right, target_table, has_col)
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            expr_target_cols_available(expr, target_table, has_col)
                && expr_target_cols_available(low, target_table, has_col)
                && expr_target_cols_available(high, target_table, has_col)
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            expr_target_cols_available(expr, target_table, has_col)
                && expr_target_cols_available(pattern, target_table, has_col)
                && expr_target_cols_available(escape, target_table, has_col)
        }
        Expr::Case { whens, else_expr } => {
            whens.iter().all(|(c, r)| {
                expr_target_cols_available(c, target_table, has_col)
                    && expr_target_cols_available(r, target_table, has_col)
            }) && else_expr
                .as_deref()
                .is_none_or(|e| expr_target_cols_available(e, target_table, has_col))
        }
        Expr::Func(f) => f
            .args
            .iter()
            .all(|a| expr_target_cols_available(a, target_table, has_col)),
        Expr::AtTimeZone { expr, tz } => {
            expr_target_cols_available(expr, target_table, has_col)
                && expr_target_cols_available(tz, target_table, has_col)
        }
        Expr::InList { expr, list, .. } => {
            expr_target_cols_available(expr, target_table, has_col)
                && list
                    .iter()
                    .all(|e| expr_target_cols_available(e, target_table, has_col))
        }
        Expr::EqAny { expr, .. }
        | Expr::EqAnySlot { expr, .. }
        | Expr::NeAll { expr, .. }
        | Expr::IsBool { expr, .. }
        | Expr::Collate { expr, .. }
        | Expr::IsNull(expr)
        | Expr::IsNotNull(expr)
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. }
        | Expr::Annotated { expr, .. } => expr_target_cols_available(expr, target_table, has_col),
        Expr::Tuple(items) => items
            .iter()
            .all(|e| expr_target_cols_available(e, target_table, has_col)),
        _ => true,
    }
}
