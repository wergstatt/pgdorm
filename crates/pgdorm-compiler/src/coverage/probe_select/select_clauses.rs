//! Per-stage `SELECT` clause, projection, `GROUP BY`, `HAVING`, and stage-packing helpers.

use super::collect_select_probe;
use super::lateral::{
    collect_lateral_join_subquery_probes, collect_single_join_on_probes, select_has_grouping,
    JoinOnProbeCtx,
};
use super::{compile_correlated_laterals, CorrelatedLateral, ProbePlan, ProbeStage};
use crate::ast::{Expr, GroupByItem, SelectItem, SelectStmt};
use crate::coverage::extract::{
    expr_contains_aggregate_in_schema, expr_contains_window, extract_agg_inner_branches,
    extract_clause_branches, extract_expr_branches, BranchCatalog, ExtractCtx, ProbeBool,
    StageProbes,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

pub(super) struct SelectStageBuckets<'a> {
    pub(super) flat: &'a mut StageProbes,
    pub(super) s5: &'a mut StageProbes,
    pub(super) s6: &'a mut StageProbes,
}

pub(super) struct PostGroupBuckets<'a> {
    pub(super) flat: &'a mut StageProbes,
    pub(super) s4: &'a mut StageProbes,
    pub(super) s5: &'a mut StageProbes,
}

pub(super) fn collect_post_group_clauses(
    stmt: &SelectStmt,
    envs: (&NullabilityEnv<'_>, &NullabilityEnv<'_>),
    where_guard: &[ProbeBool],
    flags: (bool, bool),
    catalog: &mut BranchCatalog,
    buckets: PostGroupBuckets<'_>,
) {
    let (env, post_env) = envs;
    let (qualify, has_grouping) = flags;
    if let Some(having) = &stmt.having {
        if expr_contains_aggregate_in_schema(having, Some(env.schema)) {
            let mut fctx = ExtractCtx {
                env,
                qualify,
                skip_agg_internals: false,
                catalog,
                stage: buckets.flat,
            };
            extract_agg_inner_branches(having, where_guard, &mut fctx);
        }
        let mut ctx = ExtractCtx {
            env: post_env,
            qualify,
            skip_agg_internals: true,
            catalog,
            stage: buckets.s4,
        };
        extract_clause_branches(
            having,
            (SqlBranchKind::HavingClause, SqlBranchKind::HavingPredicate),
            &[],
            &mut ctx,
        );
    }
    for ob in &stmt.order_by {
        if let Some(e) = &ob.expr {
            extract_pre_limit_expr(
                e,
                (env, post_env),
                where_guard,
                (qualify, has_grouping),
                catalog,
                (buckets.flat, buckets.s5),
            );
        }
    }
}

fn extract_pre_limit_expr(
    expr: &Expr,
    envs: (&NullabilityEnv<'_>, &NullabilityEnv<'_>),
    where_guard: &[ProbeBool],
    flags: (bool, bool),
    catalog: &mut BranchCatalog,
    slots: (&mut StageProbes, &mut StageProbes),
) {
    let (env, post_env) = envs;
    let (qualify, has_grouping) = flags;
    let (flat, s5) = slots;
    if expr_contains_aggregate_in_schema(expr, Some(env.schema)) {
        let mut fctx = ExtractCtx {
            env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: flat,
        };
        extract_agg_inner_branches(expr, where_guard, &mut fctx);
    }
    if has_grouping
        || expr_contains_aggregate_in_schema(expr, Some(env.schema))
        || expr_contains_window(expr)
    {
        let mut ctx = ExtractCtx {
            env: post_env,
            qualify,
            skip_agg_internals: true,
            catalog,
            stage: s5,
        };
        extract_expr_branches(expr, &[], &mut ctx);
    } else {
        let mut ctx = ExtractCtx {
            env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: flat,
        };
        extract_expr_branches(expr, where_guard, &mut ctx);
    }
}

pub(super) fn collect_join_and_where_probes(
    stmt: &SelectStmt,
    env_schema: (
        &NullabilityEnv<'_>,
        Option<&NullabilityEnv<'_>>,
        &SchemaNullability,
    ),
    qualify: bool,
    catalog: &mut BranchCatalog,
    flat: &mut StageProbes,
    plan: &mut ProbePlan,
) {
    let (env, outer_env, schema) = env_schema;
    for (idx, j) in stmt.joins.iter().enumerate() {
        collect_single_join_on_probes(
            JoinOnProbeCtx {
                stmt,
                idx,
                join: j,
                outer_env,
                schema,
            },
            catalog,
            plan,
        );
        if let Some(lat) = &j.lateral_subquery {
            collect_lateral_join_subquery_probes(
                stmt,
                (idx, j),
                lat,
                (outer_env, schema),
                catalog,
                plan,
            );
        }
    }
    if let Some(filter) = &stmt.filter {
        let mut where_ctx = ExtractCtx {
            env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: flat,
        };
        extract_clause_branches(
            filter,
            (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
            &[],
            &mut where_ctx,
        );
    }
}

pub(super) fn collect_select_items_probes(
    stmt: &SelectStmt,
    envs: (&NullabilityEnv<'_>, &NullabilityEnv<'_>),
    where_guard: &[ProbeBool],
    flags: (bool, bool, bool),
    catalog: &mut BranchCatalog,
    buckets: SelectStageBuckets<'_>,
) {
    let (env, post_env) = envs;
    let (qualify, has_grouping, needs_s6) = flags;
    for item in &stmt.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Distinct(es) => {
                for e in es {
                    extract_pre_limit_expr(
                        e,
                        (env, post_env),
                        where_guard,
                        (qualify, has_grouping),
                        catalog,
                        (buckets.flat, buckets.s5),
                    );
                }
            }
            SelectItem::Expr { expr, .. } => {
                let has_agg = expr_contains_aggregate_in_schema(expr, Some(env.schema));
                if has_agg {
                    let mut fctx = ExtractCtx {
                        env,
                        qualify,
                        skip_agg_internals: false,
                        catalog,
                        stage: buckets.flat,
                    };
                    extract_agg_inner_branches(expr, where_guard, &mut fctx);
                }
                if needs_s6 || has_agg || expr_contains_window(expr) {
                    let mut ctx = ExtractCtx {
                        env: post_env,
                        qualify,
                        skip_agg_internals: true,
                        catalog,
                        stage: buckets.s6,
                    };
                    extract_expr_branches(expr, &[], &mut ctx);
                } else {
                    let mut ctx = ExtractCtx {
                        env,
                        qualify,
                        skip_agg_internals: false,
                        catalog,
                        stage: buckets.flat,
                    };
                    extract_expr_branches(expr, where_guard, &mut ctx);
                }
            }
        }
    }
}

type DeferredSubqueries = Vec<(usize, Vec<(SelectStmt, Option<usize>)>)>;

fn probe_bool_has_window(pb: &ProbeBool) -> bool {
    match pb {
        ProbeBool::IsTrue(e)
        | ProbeBool::IsFalse(e)
        | ProbeBool::IsNotTrue(e)
        | ProbeBool::IsNotFalse(e)
        | ProbeBool::IsNull(e)
        | ProbeBool::IsNotNull(e) => expr_contains_window(e),
        ProbeBool::EqIsTrue(a, b) | ProbeBool::EqIsNotTrue(a, b) => {
            expr_contains_window(a) || expr_contains_window(b)
        }
        ProbeBool::And(parts) | ProbeBool::Or(parts) => parts.iter().any(probe_bool_has_window),
        ProbeBool::Not(inner) => probe_bool_has_window(inner),
        ProbeBool::Guarded { guards, check } => {
            guards.iter().any(probe_bool_has_window) || probe_bool_has_window(check)
        }
        _ => false,
    }
}

fn can_fuse_into_grouped(
    having: Option<&Expr>,
    has_s4: bool,
    bucket: &StageProbes,
    lats: &[CorrelatedLateral],
) -> bool {
    having.is_some()
        && has_s4
        && !bucket.probes.is_empty()
        && bucket.gates.is_empty()
        && bucket.subqueries.is_empty()
        && lats.is_empty()
        && !bucket
            .probes
            .iter()
            .any(|(_, pb)| probe_bool_has_window(pb))
}

fn fuse_having_probes(
    dst: &mut Vec<(usize, ProbeBool)>,
    src: Vec<(usize, ProbeBool)>,
    having: &Expr,
) {
    let guard = [ProbeBool::IsTrue(having.clone())];
    for (idx, pb) in src {
        dst.push((idx, ProbeBool::guarded(&guard, pb)));
    }
}

pub(super) fn push_select_stages(
    stmt: &SelectStmt,
    qualify: bool,
    wraps: (bool, Vec<bool>),
    envs: (&NullabilityEnv<'_>, &NullabilityEnv<'_>),
    stages: [StageProbes; 4],
    ctx: (&SchemaNullability, &mut BranchCatalog, &mut ProbePlan),
) {
    let (wrap_base, wrapped_joins) = wraps;
    let (env, post_env) = envs;
    let [flat, mut s4, mut s5, mut s6] = stages;
    let (schema, catalog, plan) = ctx;
    let mut deferred: DeferredSubqueries = Vec::new();
    let mut push = |stage: ProbeStage,
                    gates: Vec<ProbeBool>,
                    subs: Vec<(SelectStmt, Option<usize>)>,
                    plan: &mut ProbePlan| {
        let idx = plan.push_stage(stage, gates);
        if !subs.is_empty() {
            deferred.push((idx, subs));
        }
    };
    let flat_lats = compile_correlated_laterals(flat.correlated, env, schema, catalog, plan);
    if !flat.probes.is_empty() || !flat.gates.is_empty() || !flat_lats.is_empty() {
        let stage = ProbeStage::FlatSelect {
            stmt: stmt.clone(),
            probes: flat.probes,
            laterals: flat_lats,
            qualify,
            wrap_base,
            wrapped_joins,
        };
        push(stage, flat.gates, flat.subqueries, plan);
    } else if !flat.subqueries.is_empty() {
        for (sub, _) in flat.subqueries {
            collect_select_probe(&sub, schema, catalog, plan);
        }
    }
    let ungrouped_agg = stmt.group_by.is_empty() && select_has_grouping(stmt, schema);
    let s4_lats = compile_correlated_laterals(s4.correlated, post_env, schema, catalog, plan);
    let s5_lats = compile_correlated_laterals(
        std::mem::take(&mut s5.correlated),
        post_env,
        schema,
        catalog,
        plan,
    );
    let s6_lats = compile_correlated_laterals(
        std::mem::take(&mut s6.correlated),
        post_env,
        schema,
        catalog,
        plan,
    );
    let has_s4 = !s4.probes.is_empty() || !s4.gates.is_empty() || !s4_lats.is_empty();
    let has_distinct_on = stmt
        .items
        .iter()
        .any(|it| matches!(it, SelectItem::Distinct(on) if !on.is_empty()));
    let s6_unbounded = !has_distinct_on && stmt.limit.is_none() && stmt.offset.is_none();
    if can_fuse_into_grouped(stmt.having.as_ref(), has_s4, &s5, &s5_lats) {
        if let Some(having) = &stmt.having {
            fuse_having_probes(&mut s4.probes, std::mem::take(&mut s5.probes), having);
        }
    }
    let s5_still_present = !s5.probes.is_empty() || !s5.gates.is_empty() || !s5_lats.is_empty();
    if !s5_still_present
        && s6_unbounded
        && can_fuse_into_grouped(stmt.having.as_ref(), has_s4, &s6, &s6_lats)
    {
        if let Some(having) = &stmt.having {
            fuse_having_probes(&mut s4.probes, std::mem::take(&mut s6.probes), having);
        }
    }
    if has_s4 {
        let stage = ProbeStage::GroupedSelect {
            stmt: stmt.clone(),
            probes: s4.probes,
            laterals: s4_lats,
            qualify,
            ungrouped_agg,
        };
        push(stage, s4.gates, s4.subqueries, plan);
    }
    if !s5.probes.is_empty() || !s5.gates.is_empty() || !s5_lats.is_empty() {
        let stage = ProbeStage::WindowQualify {
            stmt: stmt.clone(),
            probes: s5.probes,
            laterals: s5_lats,
            qualify,
            ungrouped_agg,
        };
        push(stage, s5.gates, s5.subqueries, plan);
    }
    if !s6.probes.is_empty() || !s6.gates.is_empty() || !s6_lats.is_empty() {
        let stage = ProbeStage::BoundedProj {
            stmt: stmt.clone(),
            probes: s6.probes,
            laterals: s6_lats,
            qualify,
            ungrouped_agg,
        };
        push(stage, s6.gates, s6.subqueries, plan);
    }
    for (stage_idx, subs) in deferred {
        plan.collect_deferred_subqueries(subs, stage_idx, schema, catalog);
    }
}

pub(super) fn extract_group_by_exprs(
    gb: &GroupByItem,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match gb {
        GroupByItem::Expr(e) => extract_expr_branches(e, guards, ctx),
        GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
            for e in es {
                extract_expr_branches(e, guards, ctx);
            }
        }
        GroupByItem::GroupingSets(sets) => {
            for set in sets {
                for e in set {
                    extract_expr_branches(e, guards, ctx);
                }
            }
        }
    }
}
