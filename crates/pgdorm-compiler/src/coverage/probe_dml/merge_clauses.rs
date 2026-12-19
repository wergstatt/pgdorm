//! Per-arm `MERGE` clause, fallthrough, and `RETURNING` probe extraction.

use std::collections::HashMap;

use super::append_transformed_stage;
use super::merge::{MergeBucketState, MergeMatchPreds, MergeReturningArm};
use crate::ast::{Expr, MergeAction, MergeClause, MergeMatchKind, MergeStmt, MergeValue};
use crate::coverage::extract::{
    extract_expr_branches, extract_pred_tree, is_compound_logic, render_expr_fragment,
    rewrite_probe_bool_post_image, BranchCatalog, ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::{expr_can_be_null, NullabilityEnv};
use crate::coverage::types::SqlBranchKind;

fn collapse_guards(guards: &[ProbeBool]) -> ProbeBool {
    match guards {
        [] => ProbeBool::True,
        [single] => single.clone(),
        many => ProbeBool::guarded(many, ProbeBool::True),
    }
}

fn extract_merge_cond_branches(cond: &Expr, guards: &[ProbeBool], ctx: &mut ExtractCtx<'_, '_>) {
    if is_compound_logic(cond) || matches!(cond, Expr::Between { .. }) {
        extract_pred_tree(cond, SqlBranchKind::WherePredicate, guards, ctx);
    } else {
        if expr_can_be_null(cond, ctx.env) {
            let unk_id = ctx.catalog.next_decision_id();
            let frag = render_expr_fragment(cond, ctx.qualify);
            ctx.catalog.push_sql(
                &mut ctx.stage.probes,
                (unk_id, SqlBranchKind::WherePredicate),
                "unknown",
                frag.clone(),
                format!("predicate `{frag}` is UNKNOWN (NULL)"),
                ProbeBool::guarded(guards, ProbeBool::IsNull(cond.clone())),
            );
        }
        extract_expr_branches(cond, guards, ctx);
    }
}

pub(super) fn collect_merge_clause_probes(
    stmt: &MergeStmt,
    preds: &MergeMatchPreds,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    let mut matched = MergeBucketState::new(preds.is_matched.clone());
    let mut by_target = MergeBucketState::new(preds.not_matched_by_target.clone());
    let mut by_source = MergeBucketState::new(preds.not_matched_by_source.clone());
    let mut ret_arms: Vec<MergeReturningArm> = Vec::new();

    let decision_id = if stmt.clauses.is_empty() {
        0
    } else {
        catalog.next_decision_id()
    };

    {
        let mut ctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage,
        };
        for (i, clause) in stmt.clauses.iter().enumerate() {
            let (bucket, label) = match clause.kind {
                MergeMatchKind::Matched => (&mut matched, "matched"),
                MergeMatchKind::NotMatchedByTarget => (&mut by_target, "unmatched"),
                MergeMatchKind::NotMatchedBySource => (&mut by_source, "not_matched_by_source"),
            };
            collect_single_merge_clause(
                i,
                clause,
                (decision_id, label),
                bucket,
                &mut ctx,
                &mut ret_arms,
            );
        }
        push_merge_fallthroughs(decision_id, [&matched, &by_target, &by_source], &mut ctx);
    }

    append_merge_returning_probes(stmt, &ret_arms, env, catalog, stage);
}

fn collect_single_merge_clause(
    idx: usize,
    clause: &MergeClause,
    meta: (u32, &str),
    bucket: &mut MergeBucketState,
    ctx: &mut ExtractCtx<'_, '_>,
    ret_arms: &mut Vec<MergeReturningArm>,
) {
    let (decision_id, label) = meta;
    bucket.had_clause = true;
    let base_guards: Vec<ProbeBool> = if bucket.has_unconditional {
        vec![ProbeBool::Not(Box::new(ProbeBool::True))]
    } else {
        bucket.guards.clone()
    };
    let (frag, arm_probe, action_guards) = if let Some(cond) = &clause.condition {
        let cond_frag = render_expr_fragment(cond, ctx.qualify);
        let mut ag = base_guards.clone();
        ag.push(ProbeBool::IsTrue(cond.clone()));
        (
            format!("{} AND {cond_frag}", clause.kind.as_sql()),
            ProbeBool::guarded(&base_guards, ProbeBool::IsTrue(cond.clone())),
            ag,
        )
    } else {
        (
            clause.kind.as_sql().to_owned(),
            collapse_guards(&base_guards),
            base_guards.clone(),
        )
    };
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::MergeArm),
        format!("clause[{idx}]:{label}"),
        frag,
        format!("MERGE clause[{idx}] {} taken", clause.kind.as_sql()),
        arm_probe,
    );
    if let Some(cond) = &clause.condition {
        extract_merge_cond_branches(cond, &base_guards, ctx);
        if !bucket.has_unconditional {
            bucket.guards.push(ProbeBool::IsNotTrue(cond.clone()));
        }
    } else {
        bucket.has_unconditional = true;
    }
    match &clause.action {
        MergeAction::Update { sets } => {
            extract_merge_val_exprs(sets, &action_guards, ctx);
            ret_arms.push((action_guards, "UPDATE", build_merge_val_map(sets)));
        }
        MergeAction::Insert { columns } => {
            extract_merge_val_exprs(columns, &action_guards, ctx);
            ret_arms.push((action_guards, "INSERT", build_merge_val_map(columns)));
        }
        MergeAction::Delete => {
            ret_arms.push((action_guards, "DELETE", HashMap::new()));
        }
        MergeAction::DoNothing => {}
    }
}

pub(super) fn push_merge_fallthroughs(
    decision_id: u32,
    buckets: [&MergeBucketState; 3],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let specs = [
        ("matched_fallthrough", "WHEN MATCHED"),
        ("unmatched_fallthrough", "WHEN NOT MATCHED"),
        (
            "not_matched_by_source_fallthrough",
            "WHEN NOT MATCHED BY SOURCE",
        ),
    ];
    for (bucket, (outcome, kind_sql)) in buckets.into_iter().zip(specs) {
        if bucket.had_clause && !bucket.has_unconditional {
            ctx.catalog.push_sql(
                &mut ctx.stage.probes,
                (decision_id, SqlBranchKind::MergeArm),
                outcome,
                format!("{kind_sql} (no arm matched)"),
                format!("MERGE {kind_sql} fell through with no action taken"),
                collapse_guards(&bucket.guards),
            );
        }
    }
}

pub(super) fn append_merge_returning_probes(
    stmt: &MergeStmt,
    ret_arms: &[MergeReturningArm],
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        for ret in &stmt.returning {
            if let Some(expr) = ret.expr() {
                extract_expr_branches(expr, &[], &mut rctx);
            }
        }
    }
    if ret_stage.is_empty() {
        return;
    }
    let target_rels = [stmt.target_table.as_str(), "t"];
    append_transformed_stage(stage, ret_stage, |pb| {
        let mut arms: Vec<ProbeBool> = Vec::with_capacity(ret_arms.len());
        for (guards, act_name, col_map) in ret_arms {
            let rewritten =
                rewrite_probe_bool_post_image(&pb, &target_rels, col_map, Some(act_name));
            arms.push(ProbeBool::guarded(guards, rewritten));
        }
        match arms.len() {
            0 => ProbeBool::Not(Box::new(ProbeBool::True)),
            1 => arms.into_iter().next().unwrap_or(ProbeBool::True),
            _ => ProbeBool::Or(arms),
        }
    });
}

fn build_merge_val_map(items: &[(String, MergeValue)]) -> HashMap<String, Expr> {
    let mut map = HashMap::with_capacity(items.len());
    for (col, val) in items {
        let expr = match val {
            MergeValue::SourceCol(sc) => Expr::Column {
                table: Some("s".to_owned()),
                name: sc.clone(),
            },
            MergeValue::Expr(e) => e.clone(),
        };
        map.insert(col.clone(), expr);
    }
    map
}

fn extract_merge_val_exprs(
    items: &[(String, MergeValue)],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    for (_, val) in items {
        if let MergeValue::Expr(e) = val {
            extract_expr_branches(e, guards, ctx);
        }
    }
}
