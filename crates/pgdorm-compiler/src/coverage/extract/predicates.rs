//! Clause-level boolean predicate tree and `BETWEEN` branch extractors.

use super::exprs::extract_expr_branches;
use super::rewrite::strip_correlation_guards;
use super::writer::render_expr_fragment;
use super::{ExtractCtx, ProbeBool};
use crate::ast::{BinOp, Expr, ExprOrigin};
use crate::coverage::nullability::expr_can_be_null;
use crate::coverage::types::SqlBranchKind;

/// Extract branches for a top-level boolean clause (`WHERE`, `HAVING`, `QUALIFY`, `FILTER`).
///
/// Compound `AND`/`OR` clauses emit a `*Clause` (`kept` / `filtered_out`) plus short-circuit-guarded
/// atomic `*Predicate` branches. Single-atom clauses omit `*Clause` to avoid 2x counting.
pub(crate) fn extract_clause_branches(
    expr: &Expr,
    kinds: (SqlBranchKind, SqlBranchKind),
    outer_guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let (corr_guards, Some(rem)) = strip_correlation_guards(expr) else {
        return;
    };
    let eff_guards: Vec<ProbeBool> = outer_guards.iter().cloned().chain(corr_guards).collect();
    if let Expr::Annotated {
        expr: inner,
        origin: origin @ ExprOrigin::TableFilter { .. },
    } = &rem
    {
        ctx.with_provenance(
            Some(origin.as_str().to_owned()),
            origin.rollup_key(),
            |ctx| extract_clause_branches(inner, kinds, &eff_guards, ctx),
        );
        return;
    }
    let (clause_kind, pred_kind) = kinds;
    if is_compound_logic(&rem) {
        let decision_id = ctx.catalog.next_decision_id();
        let frag = render_expr_fragment(&rem, ctx.qualify);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, clause_kind),
            "kept",
            frag.clone(),
            format!("{} evaluates true (row kept)", clause_kind.as_str()),
            ProbeBool::guarded(&eff_guards, ProbeBool::IsTrue(rem.clone())),
        );
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, clause_kind),
            "filtered_out",
            frag,
            format!(
                "{} evaluates false/unknown (row filtered out)",
                clause_kind.as_str()
            ),
            ProbeBool::guarded(&eff_guards, ProbeBool::IsNotTrue(rem.clone())),
        );
    }
    extract_pred_tree(&rem, pred_kind, &eff_guards, ctx);
}

pub(crate) fn is_compound_logic(expr: &Expr) -> bool {
    match expr {
        Expr::Binary {
            op: BinOp::And | BinOp::Or,
            ..
        } => true,
        Expr::Not(inner) => is_compound_logic(inner),
        Expr::Annotated {
            expr: inner,
            origin: ExprOrigin::TableFilter { .. },
        } => is_compound_logic(inner),
        Expr::Annotated { .. } => false,
        _ => false,
    }
}

pub(crate) fn extract_pred_tree(
    expr: &Expr,
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    if ctx.env.is_group_by_expr(expr) {
        extract_atomic_pred(expr, pred_kind, guards, ctx);
        return;
    }
    match expr {
        Expr::Annotated {
            expr: inner,
            origin,
        } => extract_annotated_pred(inner, origin, pred_kind, guards, ctx),
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => {
            extract_pred_tree(left, pred_kind, guards, ctx);
            let mut right_guards = guards.to_vec();
            right_guards.push(ProbeBool::IsNotFalse((**left).clone()));
            extract_pred_tree(right, pred_kind, &right_guards, ctx);
        }
        Expr::Binary {
            left,
            op: BinOp::Or,
            right,
        } => {
            extract_pred_tree(left, pred_kind, guards, ctx);
            let mut right_guards = guards.to_vec();
            right_guards.push(ProbeBool::IsNotTrue((**left).clone()));
            extract_pred_tree(right, pred_kind, &right_guards, ctx);
        }
        Expr::Not(inner) if is_compound_logic(inner) => {
            extract_pred_tree(inner, pred_kind, guards, ctx);
        }
        Expr::Between {
            expr: val,
            low,
            high,
            ..
        } => {
            extract_between_branches(expr, (val, low, high), pred_kind, guards, ctx);
        }
        atom => extract_atomic_pred(atom, pred_kind, guards, ctx),
    }
}

fn extract_annotated_pred(
    inner: &Expr,
    origin: &ExprOrigin,
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match origin {
        ExprOrigin::TableFilter { .. } => {
            ctx.with_provenance(
                Some(origin.as_str().to_owned()),
                origin.rollup_key(),
                |ctx| extract_pred_tree(inner, pred_kind, guards, ctx),
            );
        }
        ExprOrigin::SeekCursor => {
            ctx.with_provenance(Some("seek_cursor".to_owned()), None, |ctx| {
                let decision_id = ctx.catalog.next_decision_id();
                let frag = render_expr_fragment(inner, ctx.qualify);
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::SeekCursor),
                    "kept",
                    frag.clone(),
                    format!("seek cursor `{frag}` kept row"),
                    ProbeBool::guarded(guards, ProbeBool::IsTrue(inner.clone())),
                );
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::SeekCursor),
                    "filtered_out",
                    frag,
                    "seek cursor filtered out row".to_owned(),
                    ProbeBool::guarded(guards, ProbeBool::IsNotTrue(inner.clone())),
                );
            });
        }
        ExprOrigin::SemiJoinCorrelation => {}
        ExprOrigin::OptimisticLock => {
            ctx.with_provenance(Some("optimistic_lock".to_owned()), None, |ctx| {
                let decision_id = ctx.catalog.next_decision_id();
                let frag = render_expr_fragment(inner, ctx.qualify);
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::OptimisticLock),
                    "matched",
                    frag.clone(),
                    format!("optimistic lock `{frag}` matched"),
                    ProbeBool::guarded(guards, ProbeBool::IsTrue(inner.clone())),
                );
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::OptimisticLock),
                    "conflict",
                    frag,
                    "optimistic lock conflict".to_owned(),
                    ProbeBool::guarded(guards, ProbeBool::IsNotTrue(inner.clone())),
                );
            });
        }
        ExprOrigin::ShortcutPkMatch => {
            ctx.with_provenance(Some("shortcut_pk_match".to_owned()), None, |ctx| {
                let decision_id = ctx.catalog.next_decision_id();
                let frag = render_expr_fragment(inner, ctx.qualify);
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, pred_kind),
                    "true",
                    frag.clone(),
                    format!("predicate `{frag}` is TRUE"),
                    ProbeBool::guarded(guards, ProbeBool::IsTrue(inner.clone())),
                );
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, pred_kind),
                    "false",
                    frag.clone(),
                    format!("predicate `{frag}` is FALSE"),
                    ProbeBool::guarded(guards, ProbeBool::IsFalse(inner.clone())),
                );
            });
        }
    }
}

fn extract_atomic_pred(
    atom: &Expr,
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let frag = render_expr_fragment(atom, ctx.qualify);
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "true",
        frag.clone(),
        format!("predicate `{frag}` is TRUE"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(atom.clone())),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "false",
        frag.clone(),
        format!("predicate `{frag}` is FALSE"),
        ProbeBool::guarded(guards, ProbeBool::IsFalse(atom.clone())),
    );
    if expr_can_be_null(atom, ctx.env) {
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, pred_kind),
            "unknown",
            frag.clone(),
            format!("predicate `{frag}` is UNKNOWN (NULL)"),
            ProbeBool::guarded(guards, ProbeBool::IsNull(atom.clone())),
        );
    }
    extract_expr_branches(atom, guards, ctx);
}

fn extract_between_branches(
    between_expr: &Expr,
    bounds: (&Expr, &Expr, &Expr),
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let (val, low, high) = bounds;
    let decision_id = ctx.catalog.next_decision_id();
    let frag = render_expr_fragment(between_expr, ctx.qualify);
    let in_range = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(val.clone()),
            op: BinOp::Ge,
            right: Box::new(low.clone()),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(val.clone()),
            op: BinOp::Le,
            right: Box::new(high.clone()),
        }),
    };
    let below_low = Expr::Binary {
        left: Box::new(val.clone()),
        op: BinOp::Lt,
        right: Box::new(low.clone()),
    };
    let above_high = Expr::Binary {
        left: Box::new(val.clone()),
        op: BinOp::Gt,
        right: Box::new(high.clone()),
    };
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "in_range",
        frag.clone(),
        format!("predicate `{frag}` is in range (low <= x <= high)"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(in_range)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "below_low",
        frag.clone(),
        format!("predicate `{frag}` is below lower bound (x < low)"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(below_low)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "above_high",
        frag.clone(),
        format!("predicate `{frag}` is above upper bound (x > high)"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(above_high)),
    );
    if expr_can_be_null(between_expr, ctx.env) {
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, pred_kind),
            "unknown",
            frag.clone(),
            format!("predicate `{frag}` is UNKNOWN (NULL)"),
            ProbeBool::guarded(guards, ProbeBool::IsNull(between_expr.clone())),
        );
    }
    extract_expr_branches(between_expr, guards, ctx);
}
