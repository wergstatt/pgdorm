//! Top-level `MERGE` coverage probe orchestration and target-filter staging.

use std::collections::HashMap;

use super::merge_clauses::collect_merge_clause_probes;
use crate::ast::{Expr, MergeMatchKind, MergeSource, MergeStmt};
use crate::coverage::extract::{
    extract_pred_tree, BranchCatalog, ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::probe_select::{
    compile_correlated_laterals, CustomCte, CustomFrom, ProbePlan, ProbeStage,
};
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

pub(super) struct MergeMatchPreds {
    pub(super) is_matched: ProbeBool,
    pub(super) not_matched_by_target: ProbeBool,
    pub(super) not_matched_by_source: ProbeBool,
    pub(super) has_not_matched_by_source: bool,
}

pub(super) struct MergeBucketState {
    pub(super) guards: Vec<ProbeBool>,
    pub(super) had_clause: bool,
    pub(super) has_unconditional: bool,
}

impl MergeBucketState {
    pub(super) fn new(initial: ProbeBool) -> Self {
        Self {
            guards: vec![initial],
            had_clause: false,
            has_unconditional: false,
        }
    }
}

pub(super) type MergeReturningArm = (Vec<ProbeBool>, &'static str, HashMap<String, Expr>);

fn build_merge_match_preds(stmt: &MergeStmt, schema: &SchemaNullability) -> MergeMatchPreds {
    let has_not_matched_by_source = stmt
        .clauses
        .iter()
        .any(|c| c.kind == MergeMatchKind::NotMatchedBySource);
    let target_nn = schema
        .first_not_null_col(stmt.target_schema.as_deref(), &stmt.target_table)
        .map(str::to_owned);
    if has_not_matched_by_source {
        let t_col = target_nn.unwrap_or_else(|| "ctid".to_owned());
        let s_present = ProbeBool::ColNotNull(Some("s".to_owned()), "_cov_sp".to_owned());
        let s_absent = ProbeBool::ColNull(Some("s".to_owned()), "_cov_sp".to_owned());
        let t_present = ProbeBool::ColNotNull(Some("t".to_owned()), t_col.clone());
        let t_absent = ProbeBool::ColNull(Some("t".to_owned()), t_col);
        MergeMatchPreds {
            is_matched: ProbeBool::And(vec![s_present.clone(), t_present.clone()]),
            not_matched_by_target: ProbeBool::And(vec![s_present, t_absent]),
            not_matched_by_source: ProbeBool::And(vec![s_absent, t_present]),
            has_not_matched_by_source: true,
        }
    } else {
        let match_col = stmt
            .on
            .first()
            .map(|(tc, _)| tc.clone())
            .or(target_nn)
            .unwrap_or_else(|| "ctid".to_owned());
        let is_matched = ProbeBool::ColNotNull(Some("t".to_owned()), match_col);
        let not_matched = ProbeBool::Not(Box::new(is_matched.clone()));
        MergeMatchPreds {
            is_matched,
            not_matched_by_target: not_matched,
            not_matched_by_source: ProbeBool::Not(Box::new(ProbeBool::True)),
            has_not_matched_by_source: false,
        }
    }
}

/// Collect `MERGE` arm (`MergeArm`) and expression probes on the pre-mutation snapshot.
pub(crate) fn collect_merge_probe(
    stmt: &MergeStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    if let MergeSource::Select(sub) = &stmt.source {
        crate::coverage::probe_select::collect_select_probe(sub, schema, catalog, plan);
    }
    let mut env = NullabilityEnv::for_table(
        schema,
        stmt.target_schema.as_deref(),
        &stmt.target_table,
        Some("t"),
    );
    let mut table_aliases = vec![(stmt.target_table.clone(), "t")];
    register_merge_source_env(stmt, &mut env, &mut table_aliases);
    let preds = build_merge_match_preds(stmt, schema);
    let tf_match_col = stmt
        .on
        .first()
        .map(|(tc, _)| tc.clone())
        .or_else(|| {
            schema
                .first_not_null_col(stmt.target_schema.as_deref(), &stmt.target_table)
                .map(str::to_owned)
        })
        .unwrap_or_else(|| "ctid".to_owned());
    let tf_matched = ProbeBool::ColNotNull(Some("t".to_owned()), tf_match_col);

    let src_cte = format!("_cov_mgsrc_{}", plan.stages.len());
    let emitted_src_cte = push_merge_target_filter_stage(
        stmt,
        (&src_cte, &tf_matched, preds.has_not_matched_by_source),
        (&env, schema, &table_aliases),
        catalog,
        plan,
    );

    let mut stage = StageProbes::default();
    collect_merge_clause_probes(stmt, &preds, &env, catalog, &mut stage);
    let laterals = compile_correlated_laterals(stage.correlated, &env, schema, catalog, plan);
    if stage.probes.is_empty() && stage.gates.is_empty() && laterals.is_empty() {
        return;
    }
    let ctes = if emitted_src_cte {
        Vec::new()
    } else {
        vec![CustomCte::MergeSourceCte {
            name: src_cte.clone(),
            source: stmt.source.clone(),
            include_marker: preds.has_not_matched_by_source,
        }]
    };
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes,
            from_sql: CustomFrom::SrcLeftJoinTarget {
                src_cte,
                target_schema: stmt.target_schema.clone(),
                target_table: stmt.target_table.clone(),
                target_alias: "t".to_owned(),
                on_pairs: stmt.on.clone(),
                on_never: stmt.on_never,
                target_filter: stmt.target_filter.clone(),
                nnd_cte: None,
                full_outer: preds.has_not_matched_by_source,
            },
            probes: stage.probes,
            laterals,
            qualify: true,
            table_aliases,
            default_schema: stmt.target_schema.clone(),
        },
        stage.gates,
    );
    plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
}

fn register_merge_source_env(
    stmt: &MergeStmt,
    env: &mut NullabilityEnv<'_>,
    table_aliases: &mut Vec<(String, &'static str)>,
) {
    match &stmt.source {
        MergeSource::Cte(name) => {
            env.shadowed_relations.insert("s".to_owned());
            env.cte_aliases.insert("s".to_owned(), name.clone());
            if name != &stmt.target_table {
                table_aliases.push((name.clone(), "s"));
                env.shadowed_relations.insert(name.clone());
                env.cte_aliases.insert(name.clone(), name.clone());
            }
        }
        MergeSource::Table { schema, table, .. } => {
            let entry = (schema.clone(), table.clone());
            env.alias_to_table.insert("s".to_owned(), entry.clone());
            if table != &stmt.target_table {
                table_aliases.push((table.clone(), "s"));
                env.alias_to_table.insert(table.clone(), entry);
            }
        }
        MergeSource::Unnest { table, .. } => {
            if let Some(src_tbl) = table.as_deref() {
                env.alias_to_table
                    .insert("s".to_owned(), (None, src_tbl.to_owned()));
                if src_tbl != stmt.target_table {
                    table_aliases.push((src_tbl.to_owned(), "s"));
                    env.alias_to_table
                        .insert(src_tbl.to_owned(), (None, src_tbl.to_owned()));
                }
            }
        }
        MergeSource::Select(sub) => {
            let src_tbl = sub.table_alias.as_deref().unwrap_or(sub.table.as_str());
            if !src_tbl.is_empty() {
                let entry = (sub.schema.clone(), sub.table.clone());
                if sub.is_cte_ref {
                    env.shadowed_relations.insert("s".to_owned());
                    env.cte_aliases.insert("s".to_owned(), sub.table.clone());
                } else {
                    env.alias_to_table.insert("s".to_owned(), entry.clone());
                }
                if src_tbl != stmt.target_table {
                    table_aliases.push((src_tbl.to_owned(), "s"));
                    if sub.is_cte_ref {
                        env.shadowed_relations.insert(src_tbl.to_owned());
                        env.cte_aliases
                            .insert(src_tbl.to_owned(), sub.table.clone());
                    } else {
                        env.alias_to_table.insert(src_tbl.to_owned(), entry);
                    }
                }
            }
        }
    }
}

fn push_merge_target_filter_stage(
    stmt: &MergeStmt,
    src_and_match: (&str, &ProbeBool, bool),
    ctx_env: (
        &NullabilityEnv<'_>,
        &SchemaNullability,
        &[(String, &'static str)],
    ),
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> bool {
    if stmt.on_never {
        return false;
    }
    let Some(tf) = &stmt.target_filter else {
        return false;
    };
    let (src_cte, is_matched, include_marker) = src_and_match;
    let (env, schema, table_aliases) = ctx_env;
    let mut tf_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut tf_stage,
        };
        extract_pred_tree(
            tf,
            SqlBranchKind::JoinPredicate,
            std::slice::from_ref(is_matched),
            &mut ctx,
        );
    }
    let laterals = compile_correlated_laterals(tf_stage.correlated, env, schema, catalog, plan);
    if tf_stage.probes.is_empty()
        && tf_stage.gates.is_empty()
        && laterals.is_empty()
        && tf_stage.subqueries.is_empty()
    {
        return false;
    }
    let tf_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: vec![CustomCte::MergeSourceCte {
                name: src_cte.to_owned(),
                source: stmt.source.clone(),
                include_marker,
            }],
            from_sql: CustomFrom::SrcLeftJoinTarget {
                src_cte: src_cte.to_owned(),
                target_schema: stmt.target_schema.clone(),
                target_table: stmt.target_table.clone(),
                target_alias: "t".to_owned(),
                on_pairs: stmt.on.clone(),
                on_never: stmt.on_never,
                target_filter: None,
                nnd_cte: None,
                full_outer: false,
            },
            probes: tf_stage.probes,
            laterals,
            qualify: true,
            table_aliases: table_aliases.to_vec(),
            default_schema: stmt.target_schema.clone(),
        },
        tf_stage.gates,
    );
    plan.collect_deferred_subqueries(tf_stage.subqueries, tf_idx, schema, catalog);
    true
}
