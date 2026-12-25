//! Expression, subquery, `CASE`, and aggregate-argument branch extractors.

use super::correlation::is_subquery_correlated;
use super::func_branches::{
    extract_func_branches, extract_strict_array_pred_branches, extract_strict_not_in_branches,
    is_aggregate_func_in_schema,
};
use super::predicates::{extract_pred_tree, is_compound_logic};
use super::writer::render_expr_fragment;
use super::{CorrelatedSubquery, ExtractCtx, ProbeBool, StageProbes};
use crate::ast::{BinOp, Expr, ExprOrigin, SelectStmt};
use crate::compose::QueryAst;
use crate::coverage::types::SqlBranchKind;

/// Extract `CASE`, `COALESCE`, `NULLIF`, `FILTER (WHERE ...)`, and uncorrelated subquery branches.
pub(crate) fn extract_expr_branches(
    expr: &Expr,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    if ctx.env.is_group_by_expr(expr) {
        return;
    }
    match expr {
        Expr::Case { whens, else_expr } => {
            extract_case_branches(whens, else_expr.as_deref(), guards, ctx);
        }
        Expr::Func(f) => extract_func_branches(f, guards, ctx),
        Expr::Binary { left, op, right } => {
            extract_expr_branches(left, guards, ctx);
            match op {
                BinOp::And => {
                    let mut right_guards = guards.to_vec();
                    right_guards.push(ProbeBool::IsNotFalse((**left).clone()));
                    extract_expr_branches(right, &right_guards, ctx);
                }
                BinOp::Or => {
                    let mut right_guards = guards.to_vec();
                    right_guards.push(ProbeBool::IsNotTrue((**left).clone()));
                    extract_expr_branches(right, &right_guards, ctx);
                }
                _ => extract_expr_branches(right, guards, ctx),
            }
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            extract_expr_branches(expr, guards, ctx);
            extract_expr_branches(low, guards, ctx);
            extract_expr_branches(high, guards, ctx);
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            extract_expr_branches(expr, guards, ctx);
            extract_expr_branches(pattern, guards, ctx);
            extract_expr_branches(escape, guards, ctx);
        }
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            record_subquery_expr(subquery, guards, ctx);
        }
        Expr::InSubquery { expr, subquery, .. } | Expr::EqAnyArraySubquery { expr, subquery } => {
            extract_expr_branches(expr, guards, ctx);
            record_subquery_expr(subquery, guards, ctx);
        }
        Expr::AtTimeZone { expr, tz } => {
            extract_expr_branches(expr, guards, ctx);
            extract_expr_branches(tz, guards, ctx);
        }
        Expr::InList { .. } | Expr::EqAny { .. } | Expr::NeAll { .. } | Expr::EqAnySlot { .. } => {
            extract_array_or_in_list_branches(expr, guards, ctx)
        }
        Expr::IsBool { expr, .. }
        | Expr::Collate { expr, .. }
        | Expr::IsNull(expr)
        | Expr::IsNotNull(expr)
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. } => extract_expr_branches(expr, guards, ctx),
        Expr::Tuple(items) => {
            for item in items {
                extract_expr_branches(item, guards, ctx);
            }
        }
        Expr::Annotated {
            expr: inner,
            origin,
        } => {
            if matches!(origin, ExprOrigin::TableFilter { .. }) {
                ctx.with_provenance(
                    Some(origin.as_str().to_owned()),
                    origin.rollup_key(),
                    |ctx| extract_expr_branches(inner, guards, ctx),
                );
            }
        }
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::SqlKeyword(_)
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_)
        | Expr::Currval { .. } => {}
    }
}

pub(super) fn extract_array_or_in_list_branches(
    expr: &Expr,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match expr {
        Expr::InList {
            expr: lhs,
            list,
            negated,
        } => {
            if *negated && ctx.env.schema.strict {
                extract_strict_not_in_branches(expr, list, guards, ctx);
            }
            extract_expr_branches(lhs, guards, ctx);
            for item in list {
                extract_expr_branches(item, guards, ctx);
            }
        }
        Expr::EqAny {
            expr: lhs,
            elem_type,
            values,
        }
        | Expr::NeAll {
            expr: lhs,
            elem_type,
            values,
        } => {
            if ctx.env.schema.strict {
                extract_strict_array_pred_branches(expr, elem_type, values, None, guards, ctx);
            }
            extract_expr_branches(lhs, guards, ctx);
        }
        Expr::EqAnySlot {
            expr: lhs,
            name,
            elem_type,
        } => {
            if ctx.env.schema.strict {
                extract_strict_array_pred_branches(expr, elem_type, &[], Some(name), guards, ctx);
            }
            extract_expr_branches(lhs, guards, ctx);
        }
        _ => {}
    }
}

pub(super) fn record_subquery_expr(
    subquery: &SelectStmt,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    if is_subquery_correlated(subquery, ctx.env) {
        ctx.stage.correlated.push(CorrelatedSubquery {
            ast: QueryAst::Select(Box::new(subquery.clone())),
            guards: guards.to_vec(),
        });
    } else {
        record_uncorrelated_subquery(subquery, guards, ctx.stage);
    }
}

pub(super) fn record_uncorrelated_subquery(
    subquery: &SelectStmt,
    guards: &[ProbeBool],
    stage: &mut StageProbes,
) {
    let gate_idx = if guards.is_empty() {
        None
    } else {
        let idx = stage.gates.len();
        let gate = if guards.len() == 1 {
            guards[0].clone()
        } else {
            ProbeBool::guarded(guards, ProbeBool::True)
        };
        stage.gates.push(gate);
        Some(idx)
    };
    stage.subqueries.push((subquery.clone(), gate_idx));
}

/// Extract row-level branches inside aggregate `FILTER` and arguments into a pre-`GROUP BY` stage.
pub(crate) fn extract_agg_inner_branches(
    expr: &Expr,
    where_guard: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match expr {
        Expr::Func(f) if is_aggregate_func_in_schema(f, Some(ctx.env.schema)) => {
            extract_func_branches(f, where_guard, ctx)
        }
        Expr::Func(f) => {
            for arg in &f.args {
                extract_agg_inner_branches(arg, where_guard, ctx);
            }
            if let Some(win) = &f.over {
                for pe in &win.partition_by {
                    extract_agg_inner_branches(pe, where_guard, ctx);
                }
                for ob in &win.order_by {
                    if let Some(e) = &ob.expr {
                        extract_agg_inner_branches(e, where_guard, ctx);
                    }
                }
            }
        }
        Expr::Binary { left, right, .. } => {
            extract_agg_inner_branches(left, where_guard, ctx);
            extract_agg_inner_branches(right, where_guard, ctx);
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            extract_agg_inner_branches(low, where_guard, ctx);
            extract_agg_inner_branches(high, where_guard, ctx);
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            extract_agg_inner_branches(pattern, where_guard, ctx);
            extract_agg_inner_branches(escape, where_guard, ctx);
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                extract_agg_inner_branches(c, where_guard, ctx);
                extract_agg_inner_branches(r, where_guard, ctx);
            }
            if let Some(el) = else_expr.as_deref() {
                extract_agg_inner_branches(el, where_guard, ctx);
            }
        }
        Expr::AtTimeZone { expr, tz } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            extract_agg_inner_branches(tz, where_guard, ctx);
        }
        Expr::InList { expr, list, .. } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            for item in list {
                extract_agg_inner_branches(item, where_guard, ctx);
            }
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
        | Expr::Annotated { expr, .. } => extract_agg_inner_branches(expr, where_guard, ctx),
        Expr::Tuple(items) => {
            for item in items {
                extract_agg_inner_branches(item, where_guard, ctx);
            }
        }
        _ => {}
    }
}

fn extract_case_branches(
    whens: &[(Expr, Expr)],
    else_expr: Option<&Expr>,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let mut fallthrough = guards.to_vec();
    for (i, (cond, res)) in whens.iter().enumerate() {
        let frag = render_expr_fragment(cond, ctx.qualify);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::CaseArm),
            format!("when[{i}]"),
            frag.clone(),
            format!("CASE WHEN[{i}] `{frag}` taken"),
            ProbeBool::guarded(&fallthrough, ProbeBool::IsTrue(cond.clone())),
        );
        if is_compound_logic(cond) || matches!(cond, Expr::Between { .. }) {
            extract_pred_tree(cond, SqlBranchKind::CasePredicate, &fallthrough, ctx);
        } else {
            extract_expr_branches(cond, &fallthrough, ctx);
        }
        let mut res_guards = fallthrough.clone();
        res_guards.push(ProbeBool::IsTrue(cond.clone()));
        extract_expr_branches(res, &res_guards, ctx);
        fallthrough.push(ProbeBool::IsNotTrue(cond.clone()));
    }
    let else_frag = else_expr.map_or_else(
        || "ELSE NULL".to_owned(),
        |el| format!("ELSE {}", render_expr_fragment(el, ctx.qualify)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::CaseArm),
        "else",
        else_frag,
        "CASE ELSE arm taken".to_owned(),
        ProbeBool::guarded(&fallthrough, ProbeBool::True),
    );
    if let Some(el) = else_expr {
        extract_expr_branches(el, &fallthrough, ctx);
    }
}
