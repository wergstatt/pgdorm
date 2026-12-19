//! `INSERT ... ON CONFLICT` branch probes (targetless, targeted, `NULLS NOT DISTINCT`, returning).

use std::collections::HashMap;

use super::insert::{build_source_alias_map, has_returning_exprs};
use super::{append_transformed_stage, build_update_post_map, expr_target_cols_available};
use crate::ast::{Expr, OnConflict, OnConflictAction, ReturningItem, UpdateValue};
use crate::coverage::extract::{
    extract_expr_branches, extract_pred_tree, is_compound_logic, render_expr_fragment,
    rewrite_excluded_in_expr, rewrite_probe_bool_post_image, BranchCatalog, ExtractCtx, ProbeBool,
    StageProbes,
};
use crate::coverage::nullability::{expr_can_be_null, NullabilityEnv};
use crate::coverage::probe_select::{
    compile_correlated_laterals, CustomCte, CustomFrom, ProbePlan, ProbeStage,
};
use crate::coverage::types::{ResultDerivedRule, SchemaNullability, SqlBranchKind};

pub(super) fn prepare_conflict_nulls_check(
    idx: usize,
    schema_name: Option<&str>,
    table: &str,
    target_columns: &[String],
    schema: &SchemaNullability,
    ctes: &mut Vec<CustomCte>,
) -> (Option<String>, String) {
    let any_nullable = target_columns
        .iter()
        .any(|c| !schema.is_col_not_null(schema_name, table, c));
    if any_nullable {
        let nnd_cte = format!("_cov_nnd_{idx}");
        ctes.push(CustomCte::NullsNotDistinctCheck {
            name: nnd_cte.clone(),
            schema: schema_name.map(str::to_owned),
            table: table.to_owned(),
            target_columns: target_columns.to_vec(),
        });
        let match_col = schema
            .first_not_null_col(schema_name, table)
            .unwrap_or("ctid")
            .to_owned();
        (Some(nnd_cte), match_col)
    } else {
        (None, target_columns[0].clone())
    }
}

pub(super) struct OnConflictStageSpec<'a> {
    pub(super) schema_name: Option<String>,
    pub(super) table: &'a str,
    pub(super) inserted_cols: &'a [String],
    pub(super) returning: &'a [ReturningItem],
    pub(super) oc: &'a OnConflict,
    pub(super) ctes: Vec<CustomCte>,
    pub(super) src_cte: String,
    pub(super) nnd_cte: Option<String>,
    pub(super) is_conflict: ProbeBool,
}

pub(super) fn push_targetless_on_conflict(catalog: &mut BranchCatalog, table: &str) {
    let decision_id = catalog.next_decision_id();
    let frag = format!("ON CONFLICT DO NOTHING ({table})");
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::OnConflictOutcome),
        "inserted",
        frag.clone(),
        format!("INSERT INTO `{table}` inserted >= 1 row"),
        |branch_index| ResultDerivedRule::OnConflictInserted { branch_index },
    );
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::OnConflictOutcome),
        "conflicted",
        frag,
        format!("INSERT INTO `{table}` skipped >= 1 conflicting row"),
        |branch_index| ResultDerivedRule::OnConflictSkipped { branch_index },
    );
}

pub(super) fn push_targeted_on_conflict_stage(
    spec: OnConflictStageSpec<'_>,
    env_schema: (&NullabilityEnv<'_>, &SchemaNullability),
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let (env, schema) = env_schema;
    let mut stage = StageProbes::default();
    let decision_id = catalog.next_decision_id();
    let cols_desc = spec.oc.target_columns.join(", ");
    let frag = format!("ON CONFLICT ({cols_desc})");
    let not_conflict = ProbeBool::Not(Box::new(spec.is_conflict.clone()));
    catalog.push_sql(
        &mut stage.probes,
        (decision_id, SqlBranchKind::OnConflictOutcome),
        "inserted",
        frag.clone(),
        format!("ON CONFLICT ({cols_desc}) took INSERT path"),
        not_conflict.clone(),
    );
    extract_on_conflict_action_probes(
        &spec.oc.action,
        (decision_id, &cols_desc, &frag),
        &spec.is_conflict,
        env,
        catalog,
        &mut stage,
    );
    append_on_conflict_returning_probes(&spec, &not_conflict, env, catalog, &mut stage);
    let on_pairs = spec
        .oc
        .target_columns
        .iter()
        .map(|c| (c.clone(), c.clone()))
        .collect();
    let laterals = compile_correlated_laterals(stage.correlated, env, schema, catalog, plan);
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: spec.ctes,
            from_sql: CustomFrom::SrcLeftJoinTarget {
                src_cte: spec.src_cte,
                target_schema: spec.schema_name.clone(),
                target_table: spec.table.to_owned(),
                target_alias: spec.table.to_owned(),
                on_pairs,
                on_never: false,
                target_filter: None,
                nnd_cte: spec.nnd_cte,
                full_outer: false,
            },
            probes: stage.probes,
            laterals,
            qualify: true,
            table_aliases: Vec::new(),
            default_schema: spec.schema_name,
        },
        stage.gates,
    );
    plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
}

fn append_on_conflict_returning_probes(
    spec: &OnConflictStageSpec<'_>,
    not_conflict: &ProbeBool,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    if !has_returning_exprs(spec.returning) {
        return;
    }
    let src_map = build_source_alias_map(spec.inserted_cols, "s");
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        for item in spec.returning {
            if let Some(expr) = item.expr() {
                if expr_target_cols_available(expr, spec.table, &|c| src_map.contains_key(c)) {
                    extract_expr_branches(expr, &[], &mut rctx);
                }
            }
        }
    }
    if ret_stage.is_empty() {
        return;
    }
    let upd_info = match &spec.oc.action {
        OnConflictAction::DoUpdate { sets, where_clause } => {
            let mut guards = vec![spec.is_conflict.clone()];
            if let Some(wc) = where_clause {
                guards.push(ProbeBool::IsTrue(rewrite_excluded_in_expr(wc, "s")));
            }
            Some((guards, build_update_post_map(sets, Some("s"))))
        }
        OnConflictAction::DoSelect { .. } => Some((vec![spec.is_conflict.clone()], HashMap::new())),
        OnConflictAction::DoNothing => None,
    };
    append_transformed_stage(stage, ret_stage, |pb| {
        let ins_pb = ProbeBool::guarded(
            std::slice::from_ref(not_conflict),
            rewrite_probe_bool_post_image(&pb, &[spec.table], &src_map, None),
        );
        match &upd_info {
            Some((guards, post_map)) => {
                let upd_pb = ProbeBool::guarded(
                    guards,
                    rewrite_probe_bool_post_image(&pb, &[spec.table], post_map, None),
                );
                ProbeBool::Or(vec![ins_pb, upd_pb])
            }
            None => ins_pb,
        }
    });
}

fn extract_on_conflict_action_probes(
    action: &OnConflictAction,
    meta: (u32, &str, &str),
    is_conflict: &ProbeBool,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    let (decision_id, cols_desc, frag) = meta;
    match action {
        OnConflictAction::DoUpdate {
            sets,
            where_clause: Some(wc),
        } => {
            let rewritten_wc = rewrite_excluded_in_expr(wc, "s");
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflict_updated",
                frag,
                format!("ON CONFLICT ({cols_desc}) DO UPDATE WHERE matched"),
                ProbeBool::guarded(
                    std::slice::from_ref(is_conflict),
                    ProbeBool::IsTrue(rewritten_wc.clone()),
                ),
            );
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflict_skipped",
                frag,
                format!("ON CONFLICT ({cols_desc}) DO UPDATE WHERE filtered out"),
                ProbeBool::guarded(
                    std::slice::from_ref(is_conflict),
                    ProbeBool::IsNotTrue(rewritten_wc.clone()),
                ),
            );
            let mut ctx = ExtractCtx {
                env,
                qualify: true,
                skip_agg_internals: false,
                catalog,
                stage,
            };
            // `conflict_updated`/`conflict_skipped` already serve as the clause decision; only
            // decompose compound/`BETWEEN` predicates or emit a single-atom nullable `unknown`.
            if is_compound_logic(&rewritten_wc) || matches!(rewritten_wc, Expr::Between { .. }) {
                extract_pred_tree(
                    &rewritten_wc,
                    SqlBranchKind::WherePredicate,
                    std::slice::from_ref(is_conflict),
                    &mut ctx,
                );
            } else {
                if expr_can_be_null(&rewritten_wc, env) {
                    let unk_decision_id = ctx.catalog.next_decision_id();
                    let wc_frag = render_expr_fragment(&rewritten_wc, ctx.qualify);
                    ctx.catalog.push_sql(
                        &mut ctx.stage.probes,
                        (unk_decision_id, SqlBranchKind::WherePredicate),
                        "unknown",
                        wc_frag.clone(),
                        format!("predicate `{wc_frag}` is UNKNOWN (NULL)"),
                        ProbeBool::guarded(
                            std::slice::from_ref(is_conflict),
                            ProbeBool::IsNull(rewritten_wc.clone()),
                        ),
                    );
                }
                extract_expr_branches(&rewritten_wc, std::slice::from_ref(is_conflict), &mut ctx);
            }
            let set_guards = vec![is_conflict.clone(), ProbeBool::IsTrue(rewritten_wc)];
            extract_conflict_set_exprs(sets, &set_guards, &mut ctx);
        }
        OnConflictAction::DoUpdate {
            sets,
            where_clause: None,
        } => {
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflicted",
                frag,
                format!("ON CONFLICT ({cols_desc}) hit conflict path"),
                is_conflict.clone(),
            );
            let mut ctx = ExtractCtx {
                env,
                qualify: true,
                skip_agg_internals: false,
                catalog,
                stage,
            };
            extract_conflict_set_exprs(sets, std::slice::from_ref(is_conflict), &mut ctx);
        }
        OnConflictAction::DoNothing | OnConflictAction::DoSelect { .. } => {
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflicted",
                frag,
                format!("ON CONFLICT ({cols_desc}) hit conflict path"),
                is_conflict.clone(),
            );
        }
    }
}

fn extract_conflict_set_exprs(
    sets: &[(String, UpdateValue)],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    for (_, val) in sets {
        if let UpdateValue::Expr(e) = val {
            let rewritten = rewrite_excluded_in_expr(e, "s");
            extract_expr_branches(&rewritten, guards, ctx);
        }
    }
}
