//! Top-level `SelectStmt` probe collector and strict-profile `DISTINCT`/`LIMIT`/`OFFSET` probes.

use pgdorm_ir::{PgType, Value};

use super::joins::extract_outer_join_branches;
use super::lateral::{
    collect_include_children_branches, select_has_grouping, select_needs_bounded_stage6,
};
use super::select_clauses::{
    collect_join_and_where_probes, collect_post_group_clauses, collect_select_items_probes,
    extract_group_by_exprs, push_select_stages, PostGroupBuckets, SelectStageBuckets,
};
use super::{ProbePlan, ProbeStage};
use crate::ast::{Expr, FromSource, SelectItem, SelectStmt};
use crate::compose::QueryAst;
use crate::coverage::extract::{
    extract_expr_branches, BranchCatalog, ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

/// Collect probe stages for a `SelectStmt` following PostgreSQL's 6-stage evaluation pipeline.
pub(crate) fn collect_select_probe(
    stmt: &SelectStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    collect_select_probe_with_outer(stmt, None, schema, catalog, plan);
}

/// Collect probe stages for a `SelectStmt`, optionally inheriting an enclosing correlated `outer_env`.
pub(crate) fn collect_select_probe_with_outer(
    stmt: &SelectStmt,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let qualify = outer_env.is_some()
        || !stmt.joins.is_empty()
        || stmt.table_alias.is_some()
        || stmt.unnest_from.is_some()
        || stmt.from_source.is_some();
    let base_env = NullabilityEnv::from_select_with_ctes(stmt, schema, &plan.active_ctes);
    let env = match outer_env {
        Some(outer) => base_env.with_outer_scope(outer),
        None => base_env,
    };
    let mut flat = StageProbes::default();
    if let Some(FromSource::Function { func, .. }) = &stmt.from_source {
        collect_from_func_arg_probes(func, (&env, schema), qualify, catalog, plan);
    }

    // Stage 1-2: outer JoinMatch (pre-WHERE), pre-join JOIN ON expressions, and WHERE.
    let (wrap_base, wrapped_joins) =
        extract_outer_join_branches(stmt, qualify, schema, catalog, &mut flat.probes, plan);
    collect_join_and_where_probes(
        stmt,
        (&env, outer_env, schema),
        qualify,
        catalog,
        &mut flat,
        plan,
    );

    let where_guard: Vec<ProbeBool> = stmt
        .filter
        .as_ref()
        .map(|f| vec![ProbeBool::IsTrue(f.clone())])
        .unwrap_or_default();
    collect_include_children_branches(stmt, &where_guard, catalog, &mut flat.probes);

    // Stage 3-6: GROUP BY, aggregate internals, HAVING, ORDER BY, and bounded projections.
    let mut s4 = StageProbes::default();
    let mut s5 = StageProbes::default();
    let mut s6 = StageProbes::default();
    let post_env = env.with_grouping_nulls(&stmt.group_by);
    let has_grouping = select_has_grouping(stmt, schema);
    let needs_s6 = select_needs_bounded_stage6(stmt, has_grouping);

    for gb in &stmt.group_by {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: &mut flat,
        };
        extract_group_by_exprs(gb, &where_guard, &mut ctx);
    }
    collect_select_items_probes(
        stmt,
        (&env, &post_env),
        &where_guard,
        (qualify, has_grouping, needs_s6),
        catalog,
        SelectStageBuckets {
            flat: &mut flat,
            s5: &mut s5,
            s6: &mut s6,
        },
    );
    collect_post_group_clauses(
        stmt,
        (&env, &post_env),
        &where_guard,
        (qualify, has_grouping),
        catalog,
        PostGroupBuckets {
            flat: &mut flat,
            s4: &mut s4,
            s5: &mut s5,
        },
    );

    push_select_stages(
        stmt,
        qualify,
        (wrap_base, wrapped_joins),
        (&env, &post_env),
        [flat, s4, s5, s6],
        (schema, catalog, plan),
    );
    if schema.strict {
        collect_strict_select_clauses(stmt, catalog, plan);
    }
}

fn collect_strict_select_clauses(
    stmt: &SelectStmt,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let mut direct_probes = Vec::new();
    if let Some(SelectItem::Distinct(on_exprs)) = stmt.items.first() {
        collect_strict_distinct_probes(stmt, on_exprs, catalog, &mut direct_probes);
    }
    if stmt.limit.is_some() || stmt.offset.is_some_and(|o| o > 0) {
        collect_strict_limit_offset_probes(stmt, catalog, &mut direct_probes);
    }
    if !direct_probes.is_empty() {
        plan.push_stage(
            ProbeStage::DirectBools {
                probes: direct_probes,
            },
            Vec::new(),
        );
    }
}

fn collect_strict_distinct_probes(
    stmt: &SelectStmt,
    on_exprs: &[Expr],
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    let mut raw_sub = stmt.clone();
    raw_sub.items = vec![SelectItem::Expr {
        expr: Expr::Param {
            value: Value::Int4(1),
            pg_type: PgType::Int4,
        },
        alias: Some("_c".to_owned()),
    }];
    raw_sub.order_by.clear();
    raw_sub.limit = None;
    raw_sub.offset = None;
    raw_sub.for_lock = None;

    let mut dist_sub = stmt.clone();
    dist_sub.order_by.clear();
    dist_sub.limit = None;
    dist_sub.offset = None;
    dist_sub.for_lock = None;
    let mut dist_items = vec![SelectItem::Distinct(Vec::new())];
    if !on_exprs.is_empty() {
        for (i, e) in on_exprs.iter().enumerate() {
            dist_items.push(SelectItem::Expr {
                expr: e.clone(),
                alias: Some(format!("_d{i}")),
            });
        }
    } else {
        for (i, item) in stmt.items.iter().skip(1).enumerate() {
            let expr = match item {
                SelectItem::Column(c) => Expr::Column {
                    table: c.table.clone(),
                    name: c.name.clone(),
                },
                SelectItem::Expr { expr, .. } => expr.clone(),
                SelectItem::Distinct(_) => continue,
            };
            dist_items.push(SelectItem::Expr {
                expr,
                alias: Some(format!("_d{i}")),
            });
        }
    }
    dist_sub.items = dist_items;

    let dedup = ProbeBool::CountGt {
        left: Box::new(QueryAst::Select(Box::new(raw_sub))),
        right: Box::new(QueryAst::Select(Box::new(dist_sub))),
    };
    let unique = ProbeBool::Not(Box::new(dedup.clone()));
    let frag = if on_exprs.is_empty() {
        "DISTINCT".to_owned()
    } else {
        "DISTINCT ON".to_owned()
    };
    let decision_id = catalog.next_decision_id();
    catalog.push_sql(
        probes,
        (decision_id, SqlBranchKind::DistinctOutcome),
        "deduplicated",
        frag.clone(),
        format!("{frag} removed >= 1 duplicate row"),
        dedup,
    );
    catalog.push_sql(
        probes,
        (decision_id, SqlBranchKind::DistinctOutcome),
        "unique",
        frag.clone(),
        format!("{frag} found all rows already unique"),
        unique,
    );
}

fn collect_strict_limit_offset_probes(
    stmt: &SelectStmt,
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    let mut probe_sub = stmt.clone();
    probe_sub.for_lock = None;
    let (frag, has_more) = if let Some(lim) = stmt.limit {
        let cap = stmt.offset.unwrap_or(0).saturating_add(lim);
        probe_sub.offset = Some(cap);
        probe_sub.limit = Some(1);
        let label = match stmt.offset {
            Some(off) if off > 0 => format!("LIMIT {lim} OFFSET {off}"),
            _ => format!("LIMIT {lim}"),
        };
        (
            label,
            ProbeBool::ExistsAst(Box::new(QueryAst::Select(Box::new(probe_sub)))),
        )
    } else {
        let off = stmt.offset.unwrap_or(0);
        probe_sub.offset = None;
        probe_sub.limit = Some(1);
        (
            format!("OFFSET {off}"),
            ProbeBool::ExistsAst(Box::new(QueryAst::Select(Box::new(probe_sub)))),
        )
    };
    let not_trunc = ProbeBool::Not(Box::new(has_more.clone()));
    let decision_id = catalog.next_decision_id();
    catalog.push_sql(
        probes,
        (decision_id, SqlBranchKind::LimitOffset),
        "truncated",
        frag.clone(),
        format!("{frag} discarded >= 1 row"),
        has_more,
    );
    catalog.push_sql(
        probes,
        (decision_id, SqlBranchKind::LimitOffset),
        "not_truncated",
        frag.clone(),
        format!("{frag} discarded 0 rows"),
        not_trunc,
    );
}

fn collect_from_func_arg_probes(
    func: &crate::ast::FuncExpr,
    env_schema: (&NullabilityEnv<'_>, &SchemaNullability),
    qualify: bool,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let (env, schema) = env_schema;
    let mut arg_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: &mut arg_stage,
        };
        for arg in &func.args {
            extract_expr_branches(arg, &[], &mut ctx);
        }
    }
    if !arg_stage.probes.is_empty() || !arg_stage.gates.is_empty() {
        let stage_idx = plan.push_stage(
            ProbeStage::DirectBools {
                probes: arg_stage.probes,
            },
            arg_stage.gates,
        );
        plan.collect_deferred_subqueries(arg_stage.subqueries, stage_idx, schema, catalog);
    } else if !arg_stage.subqueries.is_empty() {
        for (sub, _) in arg_stage.subqueries {
            collect_select_probe(&sub, schema, catalog, plan);
        }
    }
}
