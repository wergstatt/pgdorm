//! 6-stage `SELECT`, `SetOp`, `WITH [RECURSIVE]`, and `LateralJsonb` coverage probe emitters.

use std::collections::{HashMap, HashSet};

use crate::ast::{
    BinOp, Expr, GroupByItem, JoinClause, JoinCondition, JoinKind, OrderBy, SelectItem, SelectStmt,
};
use crate::compose::{
    write_query_ast, CteDef, CteMaterialized, LateralJsonbStmt, QueryAst, SearchOrder, SetOpKind,
    SetOpStmt, WithStmt,
};
use crate::coverage::extract::{
    expr_contains_aggregate, expr_contains_window, extract_agg_inner_branches,
    extract_clause_branches, extract_expr_branches, extract_pred_tree, is_subquery_correlated,
    map_expr_leaves, write_probe_bool, BranchCatalog, ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::{is_cte_relation, NullabilityEnv};
use crate::coverage::types::{SchemaNullability, SqlBranchKind};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{write_group_by_clause, write_join_clause, write_unnest_table};
use crate::writer::SqlWriter;

/// One executable SQL probe unit emitting a 1-row `bool[]` array.
pub(crate) enum ProbeStage {
    FlatSelect {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        wrap_base: bool,
        wrapped_joins: Vec<bool>,
    },
    GroupedSelect {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        qualify: bool,
    },
    WindowQualify {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        qualify: bool,
    },
    BoundedProj {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        qualify: bool,
        apply_limit: bool,
    },
    DirectBools {
        probes: Vec<(usize, ProbeBool)>,
    },
    DmlFilter {
        schema: Option<String>,
        table: String,
        table_alias: Option<String>,
        extra_tables: Vec<crate::ast::FromTable>,
        probes: Vec<(usize, ProbeBool)>,
        qualify: bool,
    },
    DmlCustomCtes {
        ctes: Vec<CustomCte>,
        from_sql: CustomFrom,
        probes: Vec<(usize, ProbeBool)>,
        qualify: bool,
        table_aliases: Vec<(String, &'static str)>,
        default_schema: Option<String>,
    },
}

pub(crate) enum CustomCte {
    InsertSingle {
        name: String,
        columns: Vec<String>,
        values: Vec<crate::ast::InsertValue>,
    },
    InsertMany {
        name: String,
        stmt: crate::ast::InsertManyStmt,
    },
    InsertFromSelect {
        name: String,
        columns: Vec<String>,
        source: QueryAst,
    },
    NullsNotDistinctCheck {
        name: String,
        schema: Option<String>,
        table: String,
        target_columns: Vec<String>,
    },
    DupDetect {
        name: String,
        src_name: String,
        target_columns: Vec<String>,
        nnd_cte: Option<String>,
    },
    MergeSourceCte {
        name: String,
        source: crate::ast::MergeSource,
    },
}

pub(crate) enum CustomFrom {
    CteAlias {
        cte: String,
        alias: String,
    },
    SrcLeftJoinTarget {
        src_cte: String,
        target_schema: Option<String>,
        target_table: String,
        target_alias: String,
        on_pairs: Vec<(String, String)>,
        target_filter: Option<Expr>,
        nnd_cte: Option<String>,
    },
    LateralChildFilter {
        parent_schema: Option<String>,
        parent_table: String,
        parent_key: String,
        parent_filter: Option<Expr>,
        child_schema: Option<String>,
        child_table: String,
        child_fk: String,
        order_by: Vec<OrderBy>,
        limit: Option<i64>,
    },
    LateralParent {
        parent_schema: Option<String>,
        parent_table: String,
        parent_filter: Option<Expr>,
        order_by: Vec<OrderBy>,
        limit: Option<i64>,
    },
    Subquery {
        ast: Box<QueryAst>,
        alias: &'static str,
    },
}

/// One scheduled stage in `ProbePlan`, with optional outgoing gates and incoming short-circuit guard.
pub(crate) struct PlanStage {
    pub(crate) stage: ProbeStage,
    pub(crate) gates: Vec<ProbeBool>,
    pub(crate) guard: Option<(usize, usize)>,
}

/// Accumulated probe plan across all stages and subqueries.
#[derive(Default)]
pub(crate) struct ProbePlan {
    pub(crate) user_ctes: Vec<CteDef>,
    pub(crate) active_ctes: Vec<String>,
    pub(crate) stages: Vec<PlanStage>,
    pub(crate) attempted_count_source: Option<QueryAst>,
    pub(crate) active_gate: Option<(usize, usize)>,
}

impl ProbePlan {
    pub(crate) fn push_stage(&mut self, stage: ProbeStage, gates: Vec<ProbeBool>) -> usize {
        let idx = self.stages.len();
        self.stages.push(PlanStage {
            stage,
            gates,
            guard: self.active_gate,
        });
        idx
    }

    pub(crate) fn collect_deferred_subqueries(
        &mut self,
        subqueries: Vec<(SelectStmt, Option<usize>)>,
        stage_idx: usize,
        schema: &SchemaNullability,
        catalog: &mut BranchCatalog,
    ) {
        let prev = self.active_gate;
        for (sub, gate_slot) in subqueries {
            self.active_gate = gate_slot.map_or(prev, |slot| Some((stage_idx, slot + 1)));
            collect_select_probe(&sub, schema, catalog, self);
        }
        self.active_gate = prev;
    }
}

impl ProbeStage {
    pub(crate) fn probe_slice(&self) -> &[(usize, ProbeBool)] {
        match self {
            Self::FlatSelect { probes, .. }
            | Self::GroupedSelect { probes, .. }
            | Self::WindowQualify { probes, .. }
            | Self::BoundedProj { probes, .. }
            | Self::DirectBools { probes }
            | Self::DmlFilter { probes, .. }
            | Self::DmlCustomCtes { probes, .. } => probes,
        }
    }

    pub(crate) fn probe_indices(&self) -> Vec<usize> {
        self.probe_slice().iter().map(|(idx, _)| *idx).collect()
    }

    pub(crate) fn probe_count(&self) -> usize {
        self.probe_slice().len()
    }

    pub(crate) fn has_custom_ctes(&self) -> bool {
        matches!(self, Self::DmlCustomCtes { ctes, .. } if !ctes.is_empty())
    }
}

/// Collect probe stages for a `SelectStmt` following PostgreSQL's 6-stage evaluation pipeline.
pub(crate) fn collect_select_probe(
    stmt: &SelectStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let qualify =
        !stmt.joins.is_empty() || stmt.table_alias.is_some() || stmt.unnest_from.is_some();
    let env = NullabilityEnv::from_select_with_ctes(stmt, schema, &plan.active_ctes);
    let mut flat = StageProbes::default();

    // Stage 1-2: outer JoinMatch (pre-WHERE), pre-join JOIN ON expressions, and WHERE.
    let (wrap_base, wrapped_joins) =
        extract_outer_join_branches(stmt, schema, catalog, &mut flat.probes, plan);
    collect_join_and_where_probes(stmt, (&env, schema), qualify, catalog, &mut flat, plan);

    let where_guard: Vec<ProbeBool> = stmt
        .filter
        .as_ref()
        .map(|f| vec![ProbeBool::IsTrue(f.clone())])
        .unwrap_or_default();

    // Stage 3-6: GROUP BY, aggregate internals, HAVING, QUALIFY, ORDER BY, and bounded projections.
    let mut s4 = StageProbes::default();
    let mut s5 = StageProbes::default();
    let mut s6_pre_limit = StageProbes::default();
    let mut s6 = StageProbes::default();
    let post_env = env.with_grouping_nulls(&stmt.group_by);
    let has_grouping = select_has_grouping(stmt);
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
            s6_pre_limit: &mut s6_pre_limit,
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
            s6_pre_limit: &mut s6_pre_limit,
        },
    );

    push_select_stages(
        stmt,
        qualify,
        (wrap_base, wrapped_joins),
        [flat, s4, s5, s6_pre_limit, s6],
        (schema, catalog, plan),
    );
}

struct SelectStageBuckets<'a> {
    flat: &'a mut StageProbes,
    s5: &'a mut StageProbes,
    s6_pre_limit: &'a mut StageProbes,
    s6: &'a mut StageProbes,
}

struct PostGroupBuckets<'a> {
    flat: &'a mut StageProbes,
    s4: &'a mut StageProbes,
    s5: &'a mut StageProbes,
    s6_pre_limit: &'a mut StageProbes,
}

fn collect_post_group_clauses(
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
        if expr_contains_aggregate(having) {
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
    if let Some(qualify_expr) = &stmt.qualify {
        if expr_contains_aggregate(qualify_expr) {
            let mut fctx = ExtractCtx {
                env,
                qualify,
                skip_agg_internals: false,
                catalog,
                stage: buckets.flat,
            };
            extract_agg_inner_branches(qualify_expr, where_guard, &mut fctx);
        }
        let mut ctx = ExtractCtx {
            env: post_env,
            qualify,
            skip_agg_internals: true,
            catalog,
            stage: buckets.s5,
        };
        extract_clause_branches(
            qualify_expr,
            (
                SqlBranchKind::QualifyClause,
                SqlBranchKind::QualifyPredicate,
            ),
            &[],
            &mut ctx,
        );
    }
    for ob in &stmt.order_by {
        if let Some(e) = &ob.expr {
            extract_pre_limit_expr(
                stmt,
                e,
                (env, post_env),
                where_guard,
                (qualify, has_grouping),
                catalog,
                (buckets.flat, buckets.s5, buckets.s6_pre_limit),
            );
        }
    }
}

fn extract_pre_limit_expr(
    stmt: &SelectStmt,
    expr: &Expr,
    envs: (&NullabilityEnv<'_>, &NullabilityEnv<'_>),
    where_guard: &[ProbeBool],
    flags: (bool, bool),
    catalog: &mut BranchCatalog,
    slots: (&mut StageProbes, &mut StageProbes, &mut StageProbes),
) {
    let (env, post_env) = envs;
    let (qualify, has_grouping) = flags;
    let (flat, s5, s6_pre_limit) = slots;
    if expr_contains_aggregate(expr) {
        let mut fctx = ExtractCtx {
            env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: flat,
        };
        extract_agg_inner_branches(expr, where_guard, &mut fctx);
    }
    if stmt.qualify.is_some() {
        let mut ctx = ExtractCtx {
            env: post_env,
            qualify,
            skip_agg_internals: true,
            catalog,
            stage: s6_pre_limit,
        };
        extract_expr_branches(expr, &[], &mut ctx);
    } else if has_grouping || expr_contains_aggregate(expr) || expr_contains_window(expr) {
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

fn collect_join_and_where_probes(
    stmt: &SelectStmt,
    env_schema: (&NullabilityEnv<'_>, &SchemaNullability),
    qualify: bool,
    catalog: &mut BranchCatalog,
    flat: &mut StageProbes,
    plan: &mut ProbePlan,
) {
    let (env, schema) = env_schema;
    for (idx, j) in stmt.joins.iter().enumerate() {
        collect_single_join_on_probes(stmt, idx, j, schema, catalog, plan);
        if let Some(lat) = &j.lateral_subquery {
            if let QueryAst::Select(sub) = lat.as_ref() {
                if !is_subquery_correlated(sub, env) {
                    flat.subqueries.push(((**sub).clone(), None));
                }
            }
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

fn collect_single_join_on_probes(
    stmt: &SelectStmt,
    idx: usize,
    j: &JoinClause,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let has_on_expr = matches!(&j.condition, JoinCondition::OnExpr(_));
    if !has_on_expr && j.extra_filter.is_none() {
        return;
    }
    let mut join_env =
        NullabilityEnv::from_select_joins_with_ctes(stmt, idx, schema, &plan.active_ctes);
    join_env.register_join_target(j, &plan.active_ctes);
    let mut join_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env: &join_env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut join_stage,
        };
        if let JoinCondition::OnExpr(e) = &j.condition {
            extract_pred_tree(e, SqlBranchKind::JoinPredicate, &[], &mut ctx);
        }
        if let Some(extra) = &j.extra_filter {
            let extra_guards = join_extra_guards(&j.condition);
            extract_pred_tree(extra, SqlBranchKind::JoinPredicate, &extra_guards, &mut ctx);
        }
    }
    if join_stage.is_empty() && join_stage.subqueries.is_empty() {
        return;
    }
    let mut pre_stmt = stmt.clone();
    pre_stmt.joins = stmt.joins[..idx].to_vec();
    pre_stmt.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: j.schema.clone(),
        table: j.table.clone(),
        alias: j.alias.clone(),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: j.lateral_subquery.clone(),
        unnest: j.unnest.clone(),
    });
    let stage_idx = plan.push_stage(
        ProbeStage::FlatSelect {
            stmt: pre_stmt,
            probes: join_stage.probes,
            wrap_base: false,
            wrapped_joins: Vec::new(),
        },
        join_stage.gates,
    );
    plan.collect_deferred_subqueries(join_stage.subqueries, stage_idx, schema, catalog);
}

fn join_extra_guards(cond: &JoinCondition) -> Vec<ProbeBool> {
    match cond {
        JoinCondition::On(pairs) if !pairs.is_empty() => {
            let mut iter = pairs.iter().map(|(lt, lc, rt, rc)| Expr::Binary {
                left: Box::new(Expr::Column {
                    table: Some(lt.clone()),
                    name: lc.clone(),
                }),
                op: BinOp::Eq,
                right: Box::new(Expr::Column {
                    table: Some(rt.clone()),
                    name: rc.clone(),
                }),
            });
            if let Some(first) = iter.next() {
                let combined = iter.fold(first, |acc, rhs| Expr::Binary {
                    left: Box::new(acc),
                    op: BinOp::And,
                    right: Box::new(rhs),
                });
                vec![ProbeBool::IsNotFalse(combined)]
            } else {
                Vec::new()
            }
        }
        JoinCondition::OnExpr(e) => vec![ProbeBool::IsNotFalse(e.clone())],
        _ => Vec::new(),
    }
}

fn select_has_grouping(stmt: &SelectStmt) -> bool {
    !stmt.group_by.is_empty()
        || stmt.having.is_some()
        || stmt.items.iter().any(|it| match it {
            SelectItem::Expr { expr, .. } => expr_contains_aggregate(expr),
            _ => false,
        })
}

fn select_needs_bounded_stage6(stmt: &SelectStmt, has_grouping: bool) -> bool {
    let has_distinct_on = stmt
        .items
        .iter()
        .any(|it| matches!(it, SelectItem::Distinct(on) if !on.is_empty()));
    has_distinct_on
        || stmt.limit.is_some()
        || stmt.offset.is_some()
        || stmt.having.is_some()
        || stmt.qualify.is_some()
        || has_grouping
}

fn collect_select_items_probes(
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
                        stmt,
                        e,
                        (env, post_env),
                        where_guard,
                        (qualify, has_grouping),
                        catalog,
                        (buckets.flat, buckets.s5, buckets.s6_pre_limit),
                    );
                }
            }
            SelectItem::Expr { expr, .. } => {
                let has_agg = expr_contains_aggregate(expr);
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

fn push_select_stages(
    stmt: &SelectStmt,
    qualify: bool,
    wraps: (bool, Vec<bool>),
    stages: [StageProbes; 5],
    ctx: (&SchemaNullability, &mut BranchCatalog, &mut ProbePlan),
) {
    let (wrap_base, wrapped_joins) = wraps;
    let [flat, s4, s5, s6_pre_limit, s6] = stages;
    let (schema, catalog, plan) = ctx;
    let mut deferred: DeferredSubqueries = Vec::new();
    let mut push = |stage: ProbeStage, sp: StageProbes, plan: &mut ProbePlan| {
        let idx = plan.push_stage(stage, sp.gates);
        if !sp.subqueries.is_empty() {
            deferred.push((idx, sp.subqueries));
        }
    };
    if !flat.is_empty() {
        let stage = ProbeStage::FlatSelect {
            stmt: stmt.clone(),
            probes: flat.probes,
            wrap_base,
            wrapped_joins,
        };
        push(
            stage,
            StageProbes {
                probes: Vec::new(),
                ..flat
            },
            plan,
        );
    } else if !flat.subqueries.is_empty() {
        for (sub, _) in flat.subqueries {
            collect_select_probe(&sub, schema, catalog, plan);
        }
    }
    if !s4.is_empty() {
        let stage = ProbeStage::GroupedSelect {
            stmt: stmt.clone(),
            probes: s4.probes,
            qualify,
        };
        push(
            stage,
            StageProbes {
                probes: Vec::new(),
                ..s4
            },
            plan,
        );
    }
    if !s5.is_empty() {
        let stage = ProbeStage::WindowQualify {
            stmt: stmt.clone(),
            probes: s5.probes,
            qualify,
        };
        push(
            stage,
            StageProbes {
                probes: Vec::new(),
                ..s5
            },
            plan,
        );
    }
    if !s6_pre_limit.is_empty() {
        let stage = ProbeStage::BoundedProj {
            stmt: stmt.clone(),
            probes: s6_pre_limit.probes,
            qualify,
            apply_limit: false,
        };
        push(
            stage,
            StageProbes {
                probes: Vec::new(),
                ..s6_pre_limit
            },
            plan,
        );
    }
    if !s6.is_empty() {
        let stage = ProbeStage::BoundedProj {
            stmt: stmt.clone(),
            probes: s6.probes,
            qualify,
            apply_limit: true,
        };
        push(
            stage,
            StageProbes {
                probes: Vec::new(),
                ..s6
            },
            plan,
        );
    }
    for (stage_idx, subs) in deferred {
        plan.collect_deferred_subqueries(subs, stage_idx, schema, catalog);
    }
}

fn extract_group_by_exprs(gb: &GroupByItem, guards: &[ProbeBool], ctx: &mut ExtractCtx<'_, '_>) {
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

fn extract_outer_join_branches(
    stmt: &SelectStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
    plan: &mut ProbePlan,
) -> (bool, Vec<bool>) {
    let mut wrap_base = false;
    let mut wrapped_joins = vec![false; stmt.joins.len()];
    let active_ctes = plan.active_ctes.clone();
    let base_alias = stmt.table_alias.as_deref().unwrap_or(&stmt.table);
    let base_nn = if stmt.unnest_from.is_none()
        && !stmt.is_cte_ref
        && !is_cte_relation(stmt.schema.as_deref(), &stmt.table, &active_ctes)
        && !stmt.table.is_empty()
    {
        schema.first_not_null_col(stmt.schema.as_deref(), &stmt.table)
    } else {
        None
    };

    for (idx, j) in stmt.joins.iter().enumerate() {
        if !matches!(j.kind, JoinKind::Left | JoinKind::Right | JoinKind::Full) {
            continue;
        }
        let has_disturbing_follower = stmt.joins[idx + 1..]
            .iter()
            .any(|later| !matches!(later.kind, JoinKind::Left));
        if has_disturbing_follower {
            let mut prefix = stmt.clone();
            prefix.joins = stmt.joins[..=idx].to_vec();
            let mut prefix_probes = Vec::new();
            let mut p_wrap_base = false;
            let mut p_wrapped = vec![false; idx + 1];
            push_join_match_for_index(
                &prefix,
                idx,
                (base_alias, base_nn),
                (schema, &active_ctes),
                (&mut p_wrap_base, &mut p_wrapped),
                (catalog, &mut prefix_probes),
            );
            plan.push_stage(
                ProbeStage::FlatSelect {
                    stmt: prefix,
                    probes: prefix_probes,
                    wrap_base: p_wrap_base,
                    wrapped_joins: p_wrapped,
                },
                Vec::new(),
            );
        } else {
            push_join_match_for_index(
                stmt,
                idx,
                (base_alias, base_nn),
                (schema, &active_ctes),
                (&mut wrap_base, &mut wrapped_joins),
                (catalog, probes),
            );
        }
    }
    (wrap_base, wrapped_joins)
}

fn push_join_match_for_index(
    stmt: &SelectStmt,
    idx: usize,
    base: (&str, Option<&str>),
    schema_ctes: (&SchemaNullability, &[String]),
    wraps: (&mut bool, &mut [bool]),
    out: (&mut BranchCatalog, &mut Vec<(usize, ProbeBool)>),
) {
    let (base_alias, base_nn) = base;
    let (wrap_base, wrapped_joins) = wraps;
    let (catalog, probes) = out;
    let j = &stmt.joins[idx];
    let j_alias = j.alias.as_deref().unwrap_or(&j.table).to_owned();
    let r_col = join_non_null_col(j, idx, schema_ctes, wrapped_joins);
    let r_nn = ProbeBool::ColNotNull(Some(j_alias.clone()), r_col.clone());
    let r_nu = ProbeBool::ColNull(Some(j_alias.clone()), r_col);

    let (l_nn, l_nu) = if matches!(j.kind, JoinKind::Right | JoinKind::Full) {
        build_left_presence_checks(
            stmt,
            idx,
            (base_alias, base_nn),
            schema_ctes,
            (wrap_base, wrapped_joins),
        )
    } else {
        (ProbeBool::True, ProbeBool::True)
    };
    push_join_match_specs(
        j.kind,
        &j_alias,
        (l_nn, l_nu),
        (r_nn, r_nu),
        catalog,
        probes,
    );
}

fn join_non_null_col(
    j: &JoinClause,
    idx: usize,
    schema_ctes: (&SchemaNullability, &[String]),
    wrapped_joins: &mut [bool],
) -> String {
    let (schema, cte_names) = schema_ctes;
    let j_nn = if j.lateral_subquery.is_none()
        && j.unnest.is_none()
        && !is_cte_relation(j.schema.as_deref(), &j.table, cte_names)
    {
        schema
            .first_not_null_col(j.schema.as_deref(), &j.table)
            .map(str::to_owned)
    } else {
        None
    };
    match j_nn {
        Some(c) => c,
        None => {
            wrapped_joins[idx] = true;
            format!("_cov_j{idx}")
        }
    }
}

fn build_left_presence_checks(
    stmt: &SelectStmt,
    idx: usize,
    base: (&str, Option<&str>),
    schema_ctes: (&SchemaNullability, &[String]),
    wraps: (&mut bool, &mut [bool]),
) -> (ProbeBool, ProbeBool) {
    let (base_alias, base_nn) = base;
    let (wrap_base, wrapped_joins) = wraps;
    let l_col = match base_nn {
        Some(c) => c.to_owned(),
        None => {
            *wrap_base = true;
            "_cov_base".to_owned()
        }
    };
    let has_prior_right_or_full = stmt.joins[..idx]
        .iter()
        .any(|prev| matches!(prev.kind, JoinKind::Right | JoinKind::Full));
    if !has_prior_right_or_full {
        return (
            ProbeBool::ColNotNull(Some(base_alias.to_owned()), l_col.clone()),
            ProbeBool::ColNull(Some(base_alias.to_owned()), l_col),
        );
    }
    let mut nn_parts = vec![ProbeBool::ColNotNull(
        Some(base_alias.to_owned()),
        l_col.clone(),
    )];
    let mut nu_parts = vec![ProbeBool::ColNull(Some(base_alias.to_owned()), l_col)];
    for (p_idx, prev) in stmt.joins[..idx].iter().enumerate() {
        let p_alias = prev.alias.as_deref().unwrap_or(&prev.table).to_owned();
        let p_col = join_non_null_col(prev, p_idx, schema_ctes, wrapped_joins);
        nn_parts.push(ProbeBool::ColNotNull(Some(p_alias.clone()), p_col.clone()));
        nu_parts.push(ProbeBool::ColNull(Some(p_alias), p_col));
    }
    (ProbeBool::Or(nn_parts), ProbeBool::And(nu_parts))
}

fn push_join_match_specs(
    kind: JoinKind,
    j_alias: &str,
    left: (ProbeBool, ProbeBool),
    right: (ProbeBool, ProbeBool),
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    let (l_nn, l_nu) = left;
    let (r_nn, r_nu) = right;
    let frag = format!("{} {j_alias}", kind.as_sql());
    match kind {
        JoinKind::Left => {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "matched",
                frag.clone(),
                format!("LEFT JOIN `{j_alias}` matched"),
                r_nn,
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "unmatched",
                frag,
                format!("LEFT JOIN `{j_alias}` unmatched (NULL right side)"),
                r_nu,
            );
        }
        JoinKind::Right => {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "matched",
                frag.clone(),
                format!("RIGHT JOIN `{j_alias}` matched"),
                l_nn,
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "unmatched",
                frag,
                format!("RIGHT JOIN `{j_alias}` unmatched (NULL left side)"),
                l_nu,
            );
        }
        JoinKind::Full => {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "matched",
                frag.clone(),
                format!("FULL JOIN `{j_alias}` both sides matched"),
                ProbeBool::And(vec![l_nn.clone(), r_nn.clone()]),
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "left_only",
                frag.clone(),
                format!("FULL JOIN `{j_alias}` left-only row"),
                ProbeBool::And(vec![l_nn, r_nu]),
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "right_only",
                frag,
                format!("FULL JOIN `{j_alias}` right-only row"),
                ProbeBool::And(vec![l_nu, r_nn]),
            );
        }
        JoinKind::Inner | JoinKind::Cross => {}
    }
}

/// Collect probe stages for `UNION` / `INTERSECT` / `EXCEPT` and both operand ASTs.
pub(crate) fn collect_set_op_probe(
    stmt: &SetOpStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let mut set_probes: Vec<(usize, ProbeBool)> = Vec::new();
    let mut gates: Vec<ProbeBool> = Vec::new();
    let op_sql = stmt.op.as_sql();
    let left_clean = strip_locks_in_ast(&stmt.left);
    let right_clean = strip_locks_in_ast(&stmt.right);
    let mut right_gate_slot: Option<usize> = None;

    match stmt.op {
        SetOpKind::Union | SetOpKind::UnionAll => {
            right_gate_slot = collect_set_op_union_probes(
                stmt,
                &left_clean,
                &right_clean,
                catalog,
                (&mut set_probes, &mut gates),
            );
        }
        SetOpKind::Intersect | SetOpKind::IntersectAll => {
            let decision_id = catalog.next_decision_id();
            let (inter_op, diff_op) = if stmt.op == SetOpKind::IntersectAll {
                (SetOpKind::IntersectAll, SetOpKind::ExceptAll)
            } else {
                (SetOpKind::Intersect, SetOpKind::Except)
            };
            let inter = make_set_op_ast(inter_op, &left_clean, &right_clean);
            let left_only = make_set_op_ast(diff_op, &left_clean, &right_clean);
            let right_only = make_set_op_ast(diff_op, &right_clean, &left_clean);
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "matched",
                op_sql,
                format!("{op_sql} intersection non-empty"),
                ProbeBool::ExistsAst(Box::new(inter)),
            );
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "left_only",
                op_sql,
                format!("{op_sql} rows only in left arm"),
                ProbeBool::ExistsAst(Box::new(left_only)),
            );
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "right_only",
                op_sql,
                format!("{op_sql} rows only in right arm"),
                ProbeBool::ExistsAst(Box::new(right_only)),
            );
        }
        SetOpKind::Except | SetOpKind::ExceptAll => {
            let decision_id = catalog.next_decision_id();
            let (kept_op, excl_op) = if stmt.op == SetOpKind::ExceptAll {
                (SetOpKind::ExceptAll, SetOpKind::IntersectAll)
            } else {
                (SetOpKind::Except, SetOpKind::Intersect)
            };
            let kept = make_set_op_ast(kept_op, &left_clean, &right_clean);
            let excluded = make_set_op_ast(excl_op, &left_clean, &right_clean);
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "kept",
                op_sql,
                format!("{op_sql} kept rows from left arm"),
                ProbeBool::ExistsAst(Box::new(kept)),
            );
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "excluded",
                op_sql,
                format!("{op_sql} excluded rows matched in right arm"),
                ProbeBool::ExistsAst(Box::new(excluded)),
            );
        }
    }
    let stage_idx = plan.push_stage(ProbeStage::DirectBools { probes: set_probes }, gates);
    crate::coverage::collect_ast_probe(&stmt.left, schema, catalog, plan);
    let prev_gate = plan.active_gate;
    if let Some(slot) = right_gate_slot {
        plan.active_gate = Some((stage_idx, slot));
    }
    crate::coverage::collect_ast_probe(&stmt.right, schema, catalog, plan);
    plan.active_gate = prev_gate;
    collect_set_op_order_by_probes(stmt, (&left_clean, &right_clean), schema, catalog, plan);
}

fn collect_set_op_order_by_probes(
    stmt: &SetOpStmt,
    arms: (&QueryAst, &QueryAst),
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    if stmt.order_by.iter().all(|ob| ob.expr.is_none()) {
        return;
    }
    let ob_env = NullabilityEnv {
        schema,
        alias_to_table: HashMap::new(),
        default_table: None,
        default_rel: None,
        nullable_relations: HashSet::new(),
        shadowed_relations: HashSet::new(),
        nullable_group_cols: HashSet::new(),
        group_by_exprs: Vec::new(),
    };
    let mut ob_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env: &ob_env,
            qualify: false,
            skip_agg_internals: false,
            catalog,
            stage: &mut ob_stage,
        };
        for ob in &stmt.order_by {
            if let Some(e) = &ob.expr {
                extract_expr_branches(e, &[], &mut ctx);
            }
        }
    }
    if ob_stage.is_empty() && ob_stage.subqueries.is_empty() {
        return;
    }
    let (left_clean, right_clean) = arms;
    let combined = make_set_op_ast(stmt.op, left_clean, right_clean);
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: Vec::new(),
            from_sql: CustomFrom::Subquery {
                ast: Box::new(combined),
                alias: "_cov_so",
            },
            probes: ob_stage.probes,
            qualify: false,
            table_aliases: Vec::new(),
            default_schema: None,
        },
        ob_stage.gates,
    );
    plan.collect_deferred_subqueries(ob_stage.subqueries, stage_idx, schema, catalog);
}

fn collect_set_op_union_probes(
    stmt: &SetOpStmt,
    left_clean: &QueryAst,
    right_clean: &QueryAst,
    catalog: &mut BranchCatalog,
    out: (&mut Vec<(usize, ProbeBool)>, &mut Vec<ProbeBool>),
) -> Option<usize> {
    let (set_probes, gates) = out;
    let decision_id = catalog.next_decision_id();
    let op_sql = stmt.op.as_sql();
    let union_all_lim = if stmt.op == SetOpKind::UnionAll && stmt.order_by.is_empty() {
        stmt.limit
    } else {
        None
    };
    let left_probe = if union_all_lim.is_some_and(|l| l <= 0) {
        ProbeBool::Not(Box::new(ProbeBool::True))
    } else {
        ProbeBool::ExistsAst(Box::new(left_clean.clone()))
    };
    let mut right_gate_slot = None;
    let right_probe = match union_all_lim {
        Some(lim) if lim <= 0 => {
            gates.push(ProbeBool::Not(Box::new(ProbeBool::True)));
            right_gate_slot = Some(gates.len());
            ProbeBool::Not(Box::new(ProbeBool::True))
        }
        Some(lim) => {
            let gate = ProbeBool::LtInt8Count {
                ast: Box::new(left_clean.clone()),
                limit: lim,
            };
            gates.push(gate.clone());
            right_gate_slot = Some(gates.len());
            ProbeBool::guarded(&[gate], ProbeBool::ExistsAst(Box::new(right_clean.clone())))
        }
        None => ProbeBool::ExistsAst(Box::new(right_clean.clone())),
    };
    catalog.push_sql(
        set_probes,
        (decision_id, SqlBranchKind::SetOpBranch),
        "left_non_empty",
        op_sql,
        format!("{op_sql} left arm produced rows"),
        left_probe,
    );
    catalog.push_sql(
        set_probes,
        (decision_id, SqlBranchKind::SetOpBranch),
        "right_non_empty",
        op_sql,
        format!("{op_sql} right arm produced rows"),
        right_probe,
    );
    right_gate_slot
}

fn make_set_op_ast(op: SetOpKind, left: &QueryAst, right: &QueryAst) -> QueryAst {
    QueryAst::SetOp(Box::new(SetOpStmt {
        op,
        left: left.clone(),
        right: right.clone(),
        order_by: Vec::new(),
        limit: None,
        tag: None,
    }))
}

/// Collect probe stages for `WITH [RECURSIVE] ... <main>`.
pub(crate) fn collect_with_probe(
    stmt: &WithStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let mut rec_probes: Vec<(usize, ProbeBool)> = Vec::new();
    let mut probed_steps: Vec<Option<QueryAst>> = Vec::with_capacity(stmt.ctes.len());
    for cte in &stmt.ctes {
        plan.user_ctes.push(cte.clone());
        let mut probed_step = None;
        if cte.recursive {
            if let Some((_, step)) = &cte.recursive_step {
                let eff_step = if let Some(cyc) = &cte.cycle {
                    let nc_name = format!("_cov_nc_{}", cte.name);
                    plan.user_ctes
                        .push(build_non_cycle_cte(&nc_name, &cte.name, &cyc.set_column));
                    rewrite_cte_ref_in_ast(step, &cte.name, &nc_name)
                } else {
                    step.clone()
                };
                let decision_id = catalog.next_decision_id();
                let frag = format!("WITH RECURSIVE {}", cte.name);
                catalog.push_sql(
                    &mut rec_probes,
                    (decision_id, SqlBranchKind::RecursiveCte),
                    "base_step",
                    frag.clone(),
                    format!("recursive CTE `{}` base step produced rows", cte.name),
                    ProbeBool::ExistsAst(Box::new(strip_locks_in_ast(&cte.base))),
                );
                catalog.push_sql(
                    &mut rec_probes,
                    (decision_id, SqlBranchKind::RecursiveCte),
                    "recursive_step",
                    frag.clone(),
                    format!("recursive CTE `{}` recursive step produced rows", cte.name),
                    ProbeBool::ExistsAst(Box::new(strip_locks_in_ast(&eff_step))),
                );
                if let Some(cyc) = &cte.cycle {
                    catalog.push_sql(
                        &mut rec_probes,
                        (decision_id, SqlBranchKind::RecursiveCte),
                        "cycle_detected",
                        frag,
                        format!("recursive CTE `{}` detected a cycle", cte.name),
                        ProbeBool::ExistsAst(Box::new(build_cycle_detect_ast(
                            &cte.name,
                            &cyc.set_column,
                        ))),
                    );
                }
                probed_step = Some(eff_step);
            }
        }
        probed_steps.push(probed_step);
    }
    let prev_active_len = plan.active_ctes.len();
    for (cte, probed_step) in stmt.ctes.iter().zip(probed_steps.iter()) {
        crate::coverage::collect_ast_probe(&cte.base, schema, catalog, plan);
        plan.active_ctes.push(cte.name.clone());
        if cte.recursive && cte.cycle.is_some() {
            plan.active_ctes.push(format!("_cov_nc_{}", cte.name));
        }
        if let Some(step) = probed_step {
            crate::coverage::collect_ast_probe(step, schema, catalog, plan);
        } else if let Some((_, step)) = &cte.recursive_step {
            crate::coverage::collect_ast_probe(step, schema, catalog, plan);
        }
    }
    if !rec_probes.is_empty() {
        plan.push_stage(ProbeStage::DirectBools { probes: rec_probes }, Vec::new());
    }
    crate::coverage::collect_ast_probe(&stmt.main, schema, catalog, plan);
    plan.active_ctes.truncate(prev_active_len);
}

fn build_non_cycle_cte(nc_name: &str, cte_name: &str, set_column: &str) -> CteDef {
    CteDef {
        name: nc_name.to_owned(),
        columns: Vec::new(),
        recursive: false,
        materialized: None,
        base: QueryAst::Select(Box::new(SelectStmt {
            schema: None,
            table: cte_name.to_owned(),
            table_alias: None,
            is_cte_ref: true,
            unnest_from: None,
            items: vec![SelectItem::Expr {
                expr: Expr::Star,
                alias: None,
            }],
            joins: Vec::new(),
            filter: Some(Expr::IsBool {
                expr: Box::new(Expr::Column {
                    table: None,
                    name: set_column.to_owned(),
                }),
                expected: false,
                negated: false,
            }),
            group_by: Vec::new(),
            having: None,
            qualify: None,
            order_by: Vec::new(),
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        })),
        recursive_step: None,
        search: None,
        cycle: None,
    }
}

fn build_cycle_detect_ast(cte_name: &str, set_column: &str) -> QueryAst {
    QueryAst::Select(Box::new(SelectStmt {
        schema: None,
        table: cte_name.to_owned(),
        table_alias: None,
        is_cte_ref: true,
        unnest_from: None,
        items: vec![SelectItem::Expr {
            expr: Expr::Param {
                value: pgdorm_ir::Value::Int4(1),
                pg_type: pgdorm_ir::PgType::Int4,
            },
            alias: None,
        }],
        joins: Vec::new(),
        filter: Some(Expr::IsBool {
            expr: Box::new(Expr::Column {
                table: None,
                name: set_column.to_owned(),
            }),
            expected: true,
            negated: false,
        }),
        group_by: Vec::new(),
        having: None,
        qualify: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }))
}

fn rewrite_cte_ref_in_ast(ast: &QueryAst, old_name: &str, new_name: &str) -> QueryAst {
    match ast {
        QueryAst::Select(s) => {
            let mut copy = (**s).clone();
            if copy.table == old_name && copy.schema.is_none() {
                copy.table = new_name.to_owned();
                if copy.table_alias.is_none() {
                    copy.table_alias = Some(old_name.to_owned());
                }
            }
            for j in &mut copy.joins {
                if j.table == old_name && j.schema.is_none() {
                    j.table = new_name.to_owned();
                    if j.alias.is_none() {
                        j.alias = Some(old_name.to_owned());
                    }
                }
            }
            QueryAst::Select(Box::new(copy))
        }
        QueryAst::SetOp(s) => QueryAst::SetOp(Box::new(SetOpStmt {
            op: s.op,
            left: rewrite_cte_ref_in_ast(&s.left, old_name, new_name),
            right: rewrite_cte_ref_in_ast(&s.right, old_name, new_name),
            order_by: s.order_by.clone(),
            limit: s.limit,
            tag: s.tag.clone(),
        })),
        other => other.clone(),
    }
}

/// Collect probe stages for `LateralJsonbStmt` (`JoinMatch` + `parent_filter` + `child_filter`).
pub(crate) fn collect_lateral_jsonb_probe(
    stmt: &LateralJsonbStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let parent_env = NullabilityEnv::for_table(
        schema,
        stmt.parent_schema.as_deref(),
        &stmt.parent_table,
        Some("_p"),
    );
    let mut p_aliases = vec![(stmt.parent_table.clone(), "_p")];
    if stmt.child_table != stmt.parent_table {
        p_aliases.push((stmt.child_table.clone(), "_c"));
    }

    let mut filter_stage = StageProbes::default();
    if let Some(pf) = &stmt.parent_filter {
        let mut ctx = ExtractCtx {
            env: &parent_env,
            qualify: false,
            skip_agg_internals: false,
            catalog,
            stage: &mut filter_stage,
        };
        extract_clause_branches(
            pf,
            (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
            &[],
            &mut ctx,
        );
    }

    let child_exists = build_lateral_child_exists_ast(stmt);
    let frag = format!("LEFT JOIN LATERAL {}", stmt.child_table);

    if stmt.limit.is_some() {
        push_bounded_lateral_parent_stages(
            stmt,
            filter_stage,
            child_exists,
            p_aliases,
            (schema, catalog, plan),
        );
    } else {
        let parent_guard: Vec<ProbeBool> = stmt
            .parent_filter
            .as_ref()
            .map(|pf| vec![ProbeBool::IsTrue(pf.clone())])
            .unwrap_or_default();
        let decision_id = catalog.next_decision_id();
        catalog.push_sql(
            &mut filter_stage.probes,
            (decision_id, SqlBranchKind::JoinMatch),
            "matched",
            frag.clone(),
            format!("LATERAL `{}` had matching child rows", stmt.alias),
            ProbeBool::guarded(
                &parent_guard,
                ProbeBool::ExistsAst(Box::new(child_exists.clone())),
            ),
        );
        catalog.push_sql(
            &mut filter_stage.probes,
            (decision_id, SqlBranchKind::JoinMatch),
            "unmatched",
            frag,
            format!("LATERAL `{}` had no matching child rows", stmt.alias),
            ProbeBool::guarded(
                &parent_guard,
                ProbeBool::NotExistsAst(Box::new(child_exists)),
            ),
        );
        let stage_idx = plan.push_stage(
            ProbeStage::DmlCustomCtes {
                ctes: Vec::new(),
                from_sql: CustomFrom::LateralParent {
                    parent_schema: stmt.parent_schema.clone(),
                    parent_table: stmt.parent_table.clone(),
                    parent_filter: None,
                    order_by: Vec::new(),
                    limit: None,
                },
                probes: filter_stage.probes,
                qualify: true,
                table_aliases: p_aliases,
                default_schema: stmt.parent_schema.clone(),
            },
            filter_stage.gates,
        );
        plan.collect_deferred_subqueries(filter_stage.subqueries, stage_idx, schema, catalog);
    }

    if let Some(cf) = &stmt.child_filter {
        collect_lateral_child_filter(stmt, cf, schema, catalog, plan);
    }
}

fn push_bounded_lateral_parent_stages(
    stmt: &LateralJsonbStmt,
    filter_stage: StageProbes,
    child_exists: QueryAst,
    p_aliases: Vec<(String, &'static str)>,
    ctx: (&SchemaNullability, &mut BranchCatalog, &mut ProbePlan),
) {
    let (schema, catalog, plan) = ctx;
    let frag = format!("LEFT JOIN LATERAL {}", stmt.child_table);
    if !filter_stage.is_empty() {
        let f_idx = plan.push_stage(
            ProbeStage::DmlCustomCtes {
                ctes: Vec::new(),
                from_sql: CustomFrom::LateralParent {
                    parent_schema: stmt.parent_schema.clone(),
                    parent_table: stmt.parent_table.clone(),
                    parent_filter: None,
                    order_by: Vec::new(),
                    limit: None,
                },
                probes: filter_stage.probes,
                qualify: true,
                table_aliases: p_aliases.clone(),
                default_schema: stmt.parent_schema.clone(),
            },
            filter_stage.gates,
        );
        plan.collect_deferred_subqueries(filter_stage.subqueries, f_idx, schema, catalog);
    }
    let mut join_probes = Vec::new();
    let decision_id = catalog.next_decision_id();
    catalog.push_sql(
        &mut join_probes,
        (decision_id, SqlBranchKind::JoinMatch),
        "matched",
        frag.clone(),
        format!("LATERAL `{}` had matching child rows", stmt.alias),
        ProbeBool::ExistsAst(Box::new(child_exists.clone())),
    );
    catalog.push_sql(
        &mut join_probes,
        (decision_id, SqlBranchKind::JoinMatch),
        "unmatched",
        frag,
        format!("LATERAL `{}` had no matching child rows", stmt.alias),
        ProbeBool::NotExistsAst(Box::new(child_exists)),
    );
    plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: Vec::new(),
            from_sql: CustomFrom::LateralParent {
                parent_schema: stmt.parent_schema.clone(),
                parent_table: stmt.parent_table.clone(),
                parent_filter: stmt.parent_filter.clone(),
                order_by: stmt.order_by.clone(),
                limit: stmt.limit,
            },
            probes: join_probes,
            qualify: true,
            table_aliases: p_aliases,
            default_schema: stmt.parent_schema.clone(),
        },
        Vec::new(),
    );
}

fn collect_lateral_child_filter(
    stmt: &LateralJsonbStmt,
    cf: &Expr,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let child_env = NullabilityEnv::for_table(
        schema,
        stmt.child_schema.as_deref(),
        &stmt.child_table,
        Some("_c"),
    );
    let mut child_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env: &child_env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut child_stage,
        };
        extract_clause_branches(
            cf,
            (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
            &[],
            &mut ctx,
        );
    }
    if !child_stage.is_empty() {
        let stage_idx = plan.push_stage(
            ProbeStage::DmlCustomCtes {
                ctes: Vec::new(),
                from_sql: CustomFrom::LateralChildFilter {
                    parent_schema: stmt.parent_schema.clone(),
                    parent_table: stmt.parent_table.clone(),
                    parent_key: stmt.parent_key.clone(),
                    parent_filter: stmt.parent_filter.clone(),
                    child_schema: stmt.child_schema.clone(),
                    child_table: stmt.child_table.clone(),
                    child_fk: stmt.child_fk.clone(),
                    order_by: stmt.order_by.clone(),
                    limit: stmt.limit,
                },
                probes: child_stage.probes,
                qualify: true,
                table_aliases: vec![
                    (stmt.parent_table.clone(), "_p"),
                    (stmt.child_table.clone(), "_c"),
                ],
                default_schema: stmt.child_schema.clone(),
            },
            child_stage.gates,
        );
        plan.collect_deferred_subqueries(child_stage.subqueries, stage_idx, schema, catalog);
    }
}

fn build_lateral_child_exists_ast(stmt: &LateralJsonbStmt) -> QueryAst {
    let fk_eq = Expr::Binary {
        left: Box::new(Expr::Column {
            table: Some("_c".to_owned()),
            name: stmt.child_fk.clone(),
        }),
        op: BinOp::Eq,
        right: Box::new(Expr::Column {
            table: Some("_p".to_owned()),
            name: stmt.parent_key.clone(),
        }),
    };
    let filter = match &stmt.child_filter {
        Some(cf) => Expr::Binary {
            left: Box::new(fk_eq),
            op: BinOp::And,
            right: Box::new(cf.clone()),
        },
        None => fk_eq,
    };
    QueryAst::Select(Box::new(SelectStmt {
        schema: stmt.child_schema.clone(),
        table: stmt.child_table.clone(),
        table_alias: Some("_c".to_owned()),
        is_cte_ref: false,
        unnest_from: None,
        items: vec![SelectItem::Expr {
            expr: Expr::Param {
                value: pgdorm_ir::Value::Int4(1),
                pg_type: pgdorm_ir::PgType::Int4,
            },
            alias: None,
        }],
        joins: Vec::new(),
        filter: Some(filter),
        group_by: Vec::new(),
        having: None,
        qualify: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }))
}

pub(crate) fn strip_locks_in_ast(ast: &QueryAst) -> QueryAst {
    match ast {
        QueryAst::Select(s) => {
            let mut copy = (**s).clone();
            copy.for_lock = None;
            copy.tag = None;
            for j in &mut copy.joins {
                if let Some(sub) = &j.lateral_subquery {
                    j.lateral_subquery = Some(Box::new(strip_locks_in_ast(sub)));
                }
            }
            QueryAst::Select(Box::new(copy))
        }
        QueryAst::SetOp(s) => QueryAst::SetOp(Box::new(SetOpStmt {
            op: s.op,
            left: strip_locks_in_ast(&s.left),
            right: strip_locks_in_ast(&s.right),
            order_by: s.order_by.clone(),
            limit: s.limit,
            tag: None,
        })),
        QueryAst::With(s) => QueryAst::With(Box::new(WithStmt {
            ctes: s
                .ctes
                .iter()
                .map(|c| CteDef {
                    base: strip_locks_in_ast(&c.base),
                    recursive_step: c
                        .recursive_step
                        .as_ref()
                        .map(|(ua, st)| (*ua, strip_locks_in_ast(st))),
                    ..c.clone()
                })
                .collect(),
            main: strip_locks_in_ast(&s.main),
            tag: None,
        })),
        other => other.clone(),
    }
}

/// Emit a complete `ProbePlan` into a single 1-RTT `CompiledQuery` (`op_tag = None`, uncacheable).
pub(crate) fn emit_probe_plan(
    plan: &ProbePlan,
    preserve_unqualified: bool,
) -> Option<(crate::writer::CompiledQuery, Vec<usize>)> {
    let mut indices = Vec::new();
    for ps in &plan.stages {
        indices.extend(ps.stage.probe_indices());
    }
    if indices.is_empty() && plan.attempted_count_source.is_none() {
        return None;
    }

    let mut w = SqlWriter::new(None);
    w.mark_uncacheable();
    w.preserve_unqualified = preserve_unqualified;

    let single_flat = plan.user_ctes.is_empty()
        && plan.stages.len() == 1
        && plan.attempted_count_source.is_none()
        && !plan.stages[0].stage.has_custom_ctes()
        && plan.stages[0].gates.is_empty()
        && plan.stages[0].guard.is_none();

    if single_flat {
        write_stage_body(&mut w, &plan.stages[0].stage, &[], false);
        return Some((w.finish(), indices));
    }

    if plan.stages.is_empty() {
        if let Some(src) = &plan.attempted_count_source {
            w.push_str("SELECT ARRAY[]::boolean[], count(*)::int8\nFROM ");
            w.with_indented_parens(|w| write_query_ast(w, &strip_locks_in_ast(src)));
            w.push_str(" AS _cov_cnt");
            return Some((w.finish(), indices));
        }
    }

    emit_multi_stage_cte(&mut w, plan);
    Some((w.finish(), indices))
}

fn emit_multi_stage_cte(w: &mut SqlWriter, plan: &ProbePlan) {
    let any_recursive = plan.user_ctes.iter().any(|c| c.recursive);
    w.push_str(if any_recursive {
        "WITH RECURSIVE "
    } else {
        "WITH "
    });

    for cte in &plan.user_ctes {
        w.cte_names.push(cte.name.clone());
    }

    let mut first_cte = true;
    for cte in &plan.user_ctes {
        if !first_cte {
            w.push_str(",\n");
        }
        first_cte = false;
        write_user_cte(w, cte);
    }

    let mut stage_names: Vec<String> = Vec::with_capacity(plan.stages.len());
    for (idx, ps) in plan.stages.iter().enumerate() {
        if let ProbeStage::DmlCustomCtes { ctes, .. } = &ps.stage {
            for custom in ctes {
                if !first_cte {
                    w.push_str(",\n");
                }
                first_cte = false;
                crate::coverage::probe_dml::write_custom_cte(w, custom);
            }
        }
        if !first_cte {
            w.push_str(",\n");
        }
        first_cte = false;
        let name = format!("_cov_p{idx}");
        w.push_str(&name);
        w.push_str(" AS ");
        w.with_indented_parens(|w| match ps.guard {
            Some((src_idx, slot)) => {
                write_guarded_stage_body(w, &ps.stage, &ps.gates, src_idx, slot);
            }
            None => write_stage_body(w, &ps.stage, &ps.gates, true),
        });
        stage_names.push(name);
    }

    if let Some(src) = &plan.attempted_count_source {
        if !first_cte {
            w.push_str(",\n");
        }
        w.push_str("_cov_cnt AS ");
        w.with_indented_parens(|w| {
            w.push_str("SELECT count(*)::int8 AS n\nFROM ");
            w.with_indented_parens(|w| write_query_ast(w, &strip_locks_in_ast(src)));
            w.push_str(" AS _cov_s");
        });
    }

    w.push_str("\nSELECT ");
    if stage_names.is_empty() {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.write_sep(&stage_names, " || ", |w, name| {
            w.push_str(name);
            w.push_str(".b");
        });
    }
    if plan.attempted_count_source.is_some() {
        w.push_str(", _cov_cnt.n");
    }
    w.push_str("\nFROM ");
    w.write_sep(&stage_names, ", ", |w, name| w.push_str(name));
    if plan.attempted_count_source.is_some() {
        if !stage_names.is_empty() {
            w.push_str(", ");
        }
        w.push_str("_cov_cnt");
    }
}

fn write_guarded_stage_body(
    w: &mut SqlWriter,
    stage: &ProbeStage,
    gates: &[ProbeBool],
    src_idx: usize,
    slot: usize,
) {
    let n_probes = stage.probe_count();
    let n_gates = gates.len();
    if n_gates == 0 {
        w.push_str("SELECT CASE WHEN _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str(".g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| write_stage_body(w, stage, &[], false));
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_probes);
        w.push_str(" END AS b\nFROM _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
    } else {
        w.push_str("SELECT CASE WHEN _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str(".g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| write_stage_body(w, stage, &[], false));
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_probes);
        w.push_str(" END AS b,\n  CASE WHEN _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str(".g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| write_stage_gates_only(w, stage, gates));
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_gates);
        w.push_str(" END AS g\nFROM _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
    }
}

fn write_false_bool_array(w: &mut SqlWriter, len: usize) {
    if len == 0 {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("array_fill(false, ARRAY[");
        w.sql.push_str(w.itoa_buf.format(len));
        w.push_str("])");
    }
}

fn write_stage_gates_only(w: &mut SqlWriter, stage: &ProbeStage, gates: &[ProbeBool]) {
    let as_probes: Vec<(usize, ProbeBool)> = gates.iter().cloned().enumerate().collect();
    match stage {
        ProbeStage::FlatSelect {
            stmt,
            wrap_base,
            wrapped_joins,
            ..
        } => write_flat_select_stage(w, stmt, &as_probes, &[], (*wrap_base, wrapped_joins), false),
        ProbeStage::GroupedSelect { stmt, qualify, .. } => {
            write_grouped_stage(w, stmt, &as_probes, &[], (*qualify, false));
        }
        ProbeStage::WindowQualify { stmt, qualify, .. } => {
            write_window_stage(w, stmt, &as_probes, &[], (*qualify, false));
        }
        ProbeStage::BoundedProj {
            stmt,
            qualify,
            apply_limit,
            ..
        } => write_bounded_stage(w, stmt, &as_probes, &[], (*qualify, *apply_limit, false)),
        ProbeStage::DirectBools { .. } => write_direct_bools(w, &as_probes, &[], false),
        ProbeStage::DmlFilter {
            schema,
            table,
            table_alias,
            extra_tables,
            qualify,
            ..
        } => {
            let prev_schema = w.replace_default_schema(schema.clone());
            write_filter_array_header(w, &as_probes, &[], *qualify, false);
            w.push_str("\nFROM ");
            w.push_str(&qualify_table(schema.as_deref(), table));
            if let Some(alias) = table_alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(alias));
            }
            crate::emit::write_from_tables(w, ", ", extra_tables);
            w.default_schema = prev_schema;
        }
        ProbeStage::DmlCustomCtes {
            from_sql,
            qualify,
            table_aliases,
            default_schema,
            ..
        } => {
            let prev_schema = w.replace_default_schema(default_schema.clone());
            let prev_aliases = std::mem::replace(&mut w.table_aliases, table_aliases.clone());
            write_filter_array_header(w, &as_probes, &[], *qualify, false);
            crate::coverage::probe_dml::write_custom_from(w, from_sql);
            w.table_aliases = prev_aliases;
            w.default_schema = prev_schema;
        }
    }
}

fn write_user_cte(w: &mut SqlWriter, cte: &CteDef) {
    w.push_str(&quote_ident(&cte.name));
    if !cte.columns.is_empty() {
        w.push_str(" (");
        w.write_idents(&cte.columns);
        w.push_str(")");
    }
    w.push_str(" AS ");
    match cte.materialized {
        Some(CteMaterialized::Materialized) => w.push_str("MATERIALIZED "),
        Some(CteMaterialized::NotMaterialized) => w.push_str("NOT MATERIALIZED "),
        None => {}
    }
    w.with_indented_parens(|w| {
        write_query_ast(w, &strip_locks_in_ast(&cte.base));
        if let Some((union_all, step)) = &cte.recursive_step {
            w.push_str(if *union_all {
                "\nUNION ALL\n"
            } else {
                "\nUNION\n"
            });
            write_query_ast(w, &strip_locks_in_ast(step));
        }
    });
    if let Some(search) = &cte.search {
        w.push_str(match search.order {
            SearchOrder::Depth => "\nSEARCH DEPTH FIRST BY ",
            SearchOrder::Breadth => "\nSEARCH BREADTH FIRST BY ",
        });
        w.write_idents(&search.by_columns);
        w.push_str(" SET ");
        w.push_str(&quote_ident(&search.set_column));
    }
    if let Some(cycle) = &cte.cycle {
        w.push_str("\nCYCLE ");
        w.write_idents(&cycle.columns);
        w.push_str(" SET ");
        w.push_str(&quote_ident(&cycle.set_column));
        w.push_str(" USING ");
        w.push_str(&quote_ident(&cycle.using_column));
    }
}

fn write_stage_body(w: &mut SqlWriter, stage: &ProbeStage, gates: &[ProbeBool], alias_col: bool) {
    match stage {
        ProbeStage::FlatSelect {
            stmt,
            probes,
            wrap_base,
            wrapped_joins,
        } => write_flat_select_stage(
            w,
            stmt,
            probes,
            gates,
            (*wrap_base, wrapped_joins),
            alias_col,
        ),
        ProbeStage::GroupedSelect {
            stmt,
            probes,
            qualify,
        } => write_grouped_stage(w, stmt, probes, gates, (*qualify, alias_col)),
        ProbeStage::WindowQualify {
            stmt,
            probes,
            qualify,
        } => write_window_stage(w, stmt, probes, gates, (*qualify, alias_col)),
        ProbeStage::BoundedProj {
            stmt,
            probes,
            qualify,
            apply_limit,
        } => write_bounded_stage(w, stmt, probes, gates, (*qualify, *apply_limit, alias_col)),
        ProbeStage::DirectBools { probes } => write_direct_bools(w, probes, gates, alias_col),
        ProbeStage::DmlFilter {
            schema,
            table,
            table_alias,
            extra_tables,
            probes,
            qualify,
        } => {
            let prev_schema = w.replace_default_schema(schema.clone());
            write_filter_array_header(w, probes, gates, *qualify, alias_col);
            w.push_str("\nFROM ");
            w.push_str(&qualify_table(schema.as_deref(), table));
            if let Some(alias) = table_alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(alias));
            }
            crate::emit::write_from_tables(w, ", ", extra_tables);
            w.default_schema = prev_schema;
        }
        ProbeStage::DmlCustomCtes {
            from_sql,
            probes,
            qualify,
            table_aliases,
            default_schema,
            ..
        } => {
            let prev_schema = w.replace_default_schema(default_schema.clone());
            let prev_aliases = std::mem::replace(&mut w.table_aliases, table_aliases.clone());
            write_filter_array_header(w, probes, gates, *qualify, alias_col);
            crate::coverage::probe_dml::write_custom_from(w, from_sql);
            w.table_aliases = prev_aliases;
            w.default_schema = prev_schema;
        }
    }
}

fn write_direct_bools(
    w: &mut SqlWriter,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    alias_col: bool,
) {
    w.push_str("SELECT ");
    if probes.is_empty() {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[");
        w.write_sep(probes, ", ", |w, (_, pb)| write_probe_bool(w, pb, false));
        w.push_str("]");
    }
    if alias_col {
        w.push_str(" AS b");
    }
    if !gates.is_empty() {
        w.push_str(", ARRAY[");
        w.write_sep(gates, ", ", |w, pb| write_probe_bool(w, pb, false));
        w.push_str("] AS g");
    }
}

fn write_filter_array_header(
    w: &mut SqlWriter,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    qualify: bool,
    alias_col: bool,
) {
    w.push_str("SELECT ");
    if probes.is_empty() {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[\n  ");
        w.write_sep(probes, ",\n  ", |w, (_, pb)| {
            w.push_str("count(*) FILTER (WHERE ");
            write_probe_bool(w, pb, qualify);
            w.push_str(") > 0");
        });
        w.push_str("\n]");
    }
    if alias_col {
        w.push_str(" AS b");
    }
    if !gates.is_empty() {
        w.push_str(", ARRAY[\n  ");
        w.write_sep(gates, ",\n  ", |w, pb| {
            w.push_str("count(*) FILTER (WHERE ");
            write_probe_bool(w, pb, qualify);
            w.push_str(") > 0");
        });
        w.push_str("\n] AS g");
    }
}

fn write_flat_select_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    wraps: (bool, &[bool]),
    alias_col: bool,
) {
    let (wrap_base, wrapped_joins) = wraps;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    let qualify =
        !stmt.joins.is_empty() || stmt.table_alias.is_some() || stmt.unnest_from.is_some();
    write_filter_array_header(w, probes, gates, qualify, alias_col);
    write_from_and_joins(w, stmt, wrap_base, wrapped_joins);
    w.default_schema = prev_schema;
}

fn write_from_and_joins(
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
        w.push_str(" LATERAL (SELECT true AS ");
        w.push_str(&marker);
        w.push_str(", * FROM ");
        w.with_indented_parens(|w| write_query_ast(w, &strip_locks_in_ast(sub)));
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

fn write_join_condition_only(w: &mut SqlWriter, j: &JoinClause) {
    match &j.condition {
        JoinCondition::Using(cols) => {
            w.push_str(" USING (");
            w.write_idents(cols);
            w.push_str(")");
        }
        JoinCondition::On(pairs) => {
            w.push_str(" ON ");
            w.write_sep(pairs, " AND ", |w, (lt, lc, rt, rc)| {
                w.push_str(&quote_ident(lt));
                w.push_str(".");
                w.push_str(&quote_ident(lc));
                w.push_str(" = ");
                w.push_str(&quote_ident(rt));
                w.push_str(".");
                w.push_str(&quote_ident(rc));
            });
            if let Some(extra) = &j.extra_filter {
                w.push_str(" AND ");
                w.write_expr(extra, 2, true);
            }
        }
        JoinCondition::OnExpr(expr) => {
            w.push_str(" ON ");
            let prec = if j.extra_filter.is_some() { 2 } else { 0 };
            w.write_expr(expr, prec, true);
            if let Some(extra) = &j.extra_filter {
                w.push_str(" AND ");
                w.write_expr(extra, 2, true);
            }
        }
        JoinCondition::None => {
            if let Some(extra) = &j.extra_filter {
                w.push_str(" ON ");
                w.write_expr(extra, 0, true);
            } else if !matches!(j.kind, JoinKind::Cross) && j.lateral_subquery.is_some() {
                w.push_str(" ON TRUE");
            }
        }
    }
}

fn write_outer_col_agg(w: &mut SqlWriter, count: usize, gate_count: usize, alias_col: bool) {
    w.push_str("SELECT ");
    if count == 0 {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[");
        for i in 0..count {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("count(*) FILTER (WHERE _c");
            w.sql.push_str(w.itoa_buf.format(i));
            w.push_str(") > 0");
        }
        w.push_str("]");
    }
    if alias_col {
        w.push_str(" AS b");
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
        w.push_str("] AS g");
    }
    w.push_str("\nFROM ");
}

fn write_inner_probe_cols_aliased(
    w: &mut SqlWriter,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    qualify: bool,
) {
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
}

fn needs_ungrouped_agg_anchor(stmt: &SelectStmt) -> bool {
    stmt.group_by.is_empty() && select_has_grouping(stmt)
}

fn write_grouped_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    flags: (bool, bool),
) {
    let (qualify, alias_col) = flags;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), gates.len(), alias_col);
    w.with_indented_parens(|w| {
        w.with_group_by_expr_cache(&stmt.group_by, |w| {
            w.push_str("SELECT ");
            write_inner_probe_cols_aliased(w, probes, gates, qualify);
            if needs_ungrouped_agg_anchor(stmt) {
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

fn write_window_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    flags: (bool, bool),
) {
    let (qualify, alias_col) = flags;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), gates.len(), alias_col);
    w.with_indented_parens(|w| {
        w.with_group_by_expr_cache(&stmt.group_by, |w| {
            w.push_str("SELECT ");
            write_inner_probe_cols_aliased(w, probes, gates, qualify);
            if needs_ungrouped_agg_anchor(stmt) {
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

fn write_bounded_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    flags: (bool, bool, bool),
) {
    let (qualify, apply_limit, alias_col) = flags;
    let prev_schema = w.replace_default_schema(stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), gates.len(), alias_col);
    w.with_indented_parens(|w| {
        if let Some(qualify_expr) = &stmt.qualify {
            write_bounded_with_qualify(
                w,
                stmt,
                qualify_expr,
                probes,
                gates,
                (qualify, apply_limit),
            );
        } else {
            write_bounded_select_inner(w, stmt, probes, gates, (qualify, apply_limit));
        }
    });
    w.push_str(" AS _cov_b");
    w.default_schema = prev_schema;
}

fn inline_select_aliases(expr: &Expr, items: &[SelectItem]) -> Expr {
    let mut alias_map: HashMap<&str, &Expr> = HashMap::new();
    for item in items {
        if let SelectItem::Expr {
            expr: item_expr,
            alias: Some(a),
        } = item
        {
            alias_map.insert(a.as_str(), item_expr);
        }
    }
    if alias_map.is_empty() {
        return expr.clone();
    }
    map_expr_leaves(expr, &|leaf| match leaf {
        Expr::Column { table: None, name } => alias_map.get(name.as_str()).map(|e| (*e).clone()),
        _ => None,
    })
}

fn write_bounded_with_qualify(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    qualify_expr: &Expr,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    flags: (bool, bool),
) {
    let (qualify, apply_limit) = flags;
    let inlined_q = inline_select_aliases(qualify_expr, &stmt.items);
    let distinct_on = match stmt.items.first() {
        Some(SelectItem::Distinct(on)) if !on.is_empty() => Some(on.as_slice()),
        _ => None,
    };
    let need_order =
        apply_limit && (distinct_on.is_some() || stmt.limit.is_some() || stmt.offset.is_some());

    let mut extra: Vec<(String, Expr)> = vec![(
        "_cov_q_pass".to_owned(),
        Expr::IsBool {
            expr: Box::new(inlined_q),
            expected: true,
            negated: false,
        },
    )];
    if apply_limit {
        if let Some(on) = distinct_on {
            for (i, e) in on.iter().enumerate() {
                extra.push((format!("_cov_d{i}"), e.clone()));
            }
        }
    }
    if need_order {
        for (i, ob) in stmt.order_by.iter().enumerate() {
            let e = ob.expr.clone().unwrap_or_else(|| Expr::Column {
                table: ob.table.clone(),
                name: ob.column.clone(),
            });
            extra.push((format!("_cov_o{i}"), e));
        }
    }

    write_qualify_outer_head(
        w,
        probes.len(),
        gates.len(),
        distinct_on.filter(|_| apply_limit),
    );
    w.push_str("\nFROM ");
    w.with_indented_parens(|w| {
        w.with_group_by_expr_cache(&stmt.group_by, |w| {
            w.push_str("SELECT ");
            write_inner_probe_cols_aliased(w, probes, gates, qualify);
            for (alias, expr) in &extra {
                w.push_str(", ");
                w.write_expr(expr, 0, qualify);
                w.push_str(" AS ");
                w.push_str(&quote_ident(alias));
            }
            if needs_ungrouped_agg_anchor(stmt) {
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
    w.push_str(" AS _cov_q\nWHERE _cov_q_pass");
    if need_order && !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, ob) in stmt.order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("_cov_o");
            w.sql.push_str(w.itoa_buf.format(i));
            w.push_str(if ob.descending { " DESC" } else { " ASC" });
            if ob.nulls_first {
                w.push_str(" NULLS FIRST");
            } else if ob.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }
    if apply_limit {
        write_limit_offset(w, stmt);
    }
}

fn write_qualify_outer_head(
    w: &mut SqlWriter,
    probe_len: usize,
    gate_len: usize,
    distinct_on: Option<&[Expr]>,
) {
    w.push_str("SELECT");
    if let Some(on) = distinct_on {
        w.push_str(" DISTINCT ON (");
        for i in 0..on.len() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("_cov_d");
            w.sql.push_str(w.itoa_buf.format(i));
        }
        w.push_str(")");
    }
    w.push_str(" ");
    let mut first = true;
    for idx in 0..probe_len {
        if !first {
            w.push_str(", ");
        }
        first = false;
        w.push_str("_c");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
    for idx in 0..gate_len {
        if !first {
            w.push_str(", ");
        }
        first = false;
        w.push_str("_g");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
}

fn write_bounded_select_inner(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    flags: (bool, bool),
) {
    let (qualify, apply_limit) = flags;
    let distinct_on = match stmt.items.first() {
        Some(SelectItem::Distinct(on)) => Some(on.as_slice()),
        _ => None,
    };
    let has_distinct_on = distinct_on.is_some_and(|on| !on.is_empty());
    let is_plain_distinct = distinct_on.is_some_and(<[Expr]>::is_empty);
    let has_bounds = apply_limit && (stmt.limit.is_some() || stmt.offset.is_some());

    w.with_group_by_expr_cache(&stmt.group_by, |w| {
        w.push_str("SELECT");
        if let Some(on) = distinct_on {
            if !on.is_empty() {
                w.push_str(" DISTINCT ON (");
                w.write_sep(on, ", ", |w, e| w.write_expr(e, 0, qualify));
                w.push_str(")");
            } else if has_bounds {
                w.push_str(" DISTINCT");
            }
        }
        w.push_str(" ");
        write_inner_probe_cols_aliased(w, probes, gates, qualify);
        if is_plain_distinct && has_bounds {
            write_distinct_order_items(w, &stmt.items, qualify);
        }
        if needs_ungrouped_agg_anchor(stmt) {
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
            w.write_order_by(&stmt.order_by, q);
        }
        if apply_limit {
            write_limit_offset(w, stmt);
        }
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

fn write_limit_offset(w: &mut SqlWriter, stmt: &SelectStmt) {
    if let Some(lim) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(pgdorm_ir::Value::Int8(lim), pgdorm_ir::PgType::Int8);
    }
    if let Some(off) = stmt.offset {
        w.push_str("\nOFFSET ");
        w.push_param(pgdorm_ir::Value::Int8(off), pgdorm_ir::PgType::Int8);
    }
}
