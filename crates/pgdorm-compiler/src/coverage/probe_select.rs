//! 6-stage `SELECT`, `SetOp`, `WITH [RECURSIVE]`, and `LateralJsonb` coverage probe emitters.

use crate::ast::{
    BinOp, Expr, GroupByItem, JoinClause, JoinCondition, JoinKind, SelectItem, SelectStmt,
};
use crate::compose::{
    write_query_ast, CteDef, CteMaterialized, LateralJsonbStmt, QueryAst, SearchOrder, SetOpKind,
    SetOpStmt, WithStmt,
};
use crate::coverage::extract::{
    expr_contains_aggregate, expr_contains_window, extract_clause_branches, extract_expr_branches,
    write_probe_bool, BranchCatalog, ExtractCtx, ProbeBool,
};
use crate::coverage::nullability::NullabilityEnv;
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
    },
    DirectBools {
        probes: Vec<(usize, ProbeBool)>,
    },
    DmlFilter {
        schema: Option<String>,
        table: String,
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
    DupDetect {
        name: String,
        src_name: String,
        target_columns: Vec<String>,
    },
    MergeSourceCte {
        name: String,
        source: crate::ast::MergeSource,
    },
}

pub(crate) enum CustomFrom {
    SrcLeftJoinTarget {
        src_cte: String,
        target_schema: Option<String>,
        target_table: String,
        target_alias: String,
        on_pairs: Vec<(String, String)>,
        target_filter: Option<Expr>,
    },
    LateralChildFilter {
        parent_schema: Option<String>,
        parent_table: String,
        parent_key: String,
        parent_filter: Option<Expr>,
        child_schema: Option<String>,
        child_table: String,
        child_fk: String,
    },
    LateralParent {
        parent_schema: Option<String>,
        parent_table: String,
        parent_filter: Option<Expr>,
    },
}

/// Accumulated probe plan across all stages and subqueries.
#[derive(Default)]
pub(crate) struct ProbePlan {
    pub(crate) user_ctes: Vec<CteDef>,
    pub(crate) stages: Vec<ProbeStage>,
    pub(crate) attempted_count_source: Option<QueryAst>,
}

impl ProbeStage {
    pub(crate) fn probe_indices(&self) -> Vec<usize> {
        let slice = match self {
            Self::FlatSelect { probes, .. }
            | Self::GroupedSelect { probes, .. }
            | Self::WindowQualify { probes, .. }
            | Self::BoundedProj { probes, .. }
            | Self::DirectBools { probes }
            | Self::DmlFilter { probes, .. }
            | Self::DmlCustomCtes { probes, .. } => probes,
        };
        slice.iter().map(|(idx, _)| *idx).collect()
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
    let env = NullabilityEnv::from_select(stmt, schema);
    let mut flat_probes: Vec<(usize, ProbeBool)> = Vec::new();

    // Stage 1-2: outer JoinMatch (pre-WHERE), JOIN ON expressions, and WHERE clause/predicates.
    let (wrap_base, wrapped_joins) =
        extract_outer_join_branches(stmt, schema, catalog, &mut flat_probes);
    collect_join_and_where_probes(stmt, &env, qualify, catalog, &mut flat_probes);

    let where_guard: Vec<ProbeBool> = stmt
        .filter
        .as_ref()
        .map(|f| vec![ProbeBool::IsTrue(f.clone())])
        .unwrap_or_default();

    // Stage 3-6: GROUP BY, projections, HAVING, QUALIFY, and ORDER BY.
    let mut stage4 = Vec::new();
    let mut stage5 = Vec::new();
    let mut stage6 = Vec::new();
    let post_env = env.with_grouping_nulls(&stmt.group_by);
    let needs_s6 = select_needs_bounded_stage6(stmt);

    for gb in &stmt.group_by {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify,
            catalog,
            probes: &mut flat_probes,
        };
        extract_group_by_exprs(gb, &where_guard, &mut ctx);
    }
    collect_select_items_probes(
        stmt,
        (&env, &post_env),
        &where_guard,
        (qualify, needs_s6),
        catalog,
        (&mut flat_probes, &mut stage4, &mut stage5, &mut stage6),
    );
    if let Some(having) = &stmt.having {
        let mut ctx = ExtractCtx {
            env: &post_env,
            qualify,
            catalog,
            probes: &mut stage4,
        };
        extract_clause_branches(
            having,
            (SqlBranchKind::HavingClause, SqlBranchKind::HavingPredicate),
            &[],
            &mut ctx,
        );
    }
    if let Some(qualify_expr) = &stmt.qualify {
        let mut ctx = ExtractCtx {
            env: &post_env,
            qualify,
            catalog,
            probes: &mut stage5,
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
            if needs_s6 {
                let mut ctx = ExtractCtx {
                    env: &post_env,
                    qualify,
                    catalog,
                    probes: &mut stage6,
                };
                extract_expr_branches(e, &[], &mut ctx);
            } else {
                let mut ctx = ExtractCtx {
                    env: &env,
                    qualify,
                    catalog,
                    probes: &mut flat_probes,
                };
                extract_expr_branches(e, &where_guard, &mut ctx);
            }
        }
    }

    push_select_stages(
        stmt,
        qualify,
        (wrap_base, wrapped_joins),
        (flat_probes, stage4, stage5, stage6),
        plan,
    );

    let subs: Vec<SelectStmt> = std::mem::take(&mut catalog.uncorrelated_subqueries);
    for sub in subs {
        collect_select_probe(&sub, schema, catalog, plan);
    }
}

fn collect_join_and_where_probes(
    stmt: &SelectStmt,
    env: &NullabilityEnv<'_>,
    qualify: bool,
    catalog: &mut BranchCatalog,
    flat_probes: &mut Vec<(usize, ProbeBool)>,
) {
    let mut join_ctx = ExtractCtx {
        env,
        qualify: true,
        catalog,
        probes: flat_probes,
    };
    for j in &stmt.joins {
        if let JoinCondition::OnExpr(e) = &j.condition {
            extract_expr_branches(e, &[], &mut join_ctx);
        }
        if let Some(extra) = &j.extra_filter {
            extract_expr_branches(extra, &[], &mut join_ctx);
        }
        if let Some(lat) = &j.lateral_subquery {
            if let QueryAst::Select(sub) = lat.as_ref() {
                if !crate::coverage::extract::is_subquery_correlated(sub, env) {
                    join_ctx
                        .catalog
                        .uncorrelated_subqueries
                        .push((**sub).clone());
                }
            }
        }
    }
    if let Some(filter) = &stmt.filter {
        let mut where_ctx = ExtractCtx {
            env,
            qualify,
            catalog,
            probes: flat_probes,
        };
        extract_clause_branches(
            filter,
            (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
            &[],
            &mut where_ctx,
        );
    }
}

fn select_needs_bounded_stage6(stmt: &SelectStmt) -> bool {
    let has_grouping = !stmt.group_by.is_empty()
        || stmt.having.is_some()
        || stmt.items.iter().any(|it| match it {
            SelectItem::Expr { expr, .. } => expr_contains_aggregate(expr),
            _ => false,
        });
    let has_distinct = stmt
        .items
        .iter()
        .any(|it| matches!(it, SelectItem::Distinct(_)));
    has_distinct
        || stmt.limit.is_some()
        || stmt.offset.is_some()
        || stmt.having.is_some()
        || stmt.qualify.is_some()
        || has_grouping
}

type StageProbeSlots<'a> = (
    &'a mut Vec<(usize, ProbeBool)>,
    &'a mut Vec<(usize, ProbeBool)>,
    &'a mut Vec<(usize, ProbeBool)>,
    &'a mut Vec<(usize, ProbeBool)>,
);

fn collect_select_items_probes(
    stmt: &SelectStmt,
    envs: (&NullabilityEnv<'_>, &NullabilityEnv<'_>),
    where_guard: &[ProbeBool],
    flags: (bool, bool),
    catalog: &mut BranchCatalog,
    slots: StageProbeSlots<'_>,
) {
    let (env, post_env) = envs;
    let (qualify, needs_s6) = flags;
    let (flat, s4, s5, s6) = slots;
    for item in &stmt.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Distinct(es) => {
                let (target, guards) = if needs_s6 {
                    (&mut *s6, &[][..])
                } else {
                    (&mut *flat, where_guard)
                };
                let mut ctx = ExtractCtx {
                    env,
                    qualify,
                    catalog,
                    probes: target,
                };
                for e in es {
                    extract_expr_branches(e, guards, &mut ctx);
                }
            }
            SelectItem::Expr { expr, .. } => {
                if expr_contains_window(expr) {
                    let mut ctx = ExtractCtx {
                        env: post_env,
                        qualify,
                        catalog,
                        probes: s5,
                    };
                    extract_expr_branches(expr, &[], &mut ctx);
                } else if expr_contains_aggregate(expr) {
                    let is_direct_agg = matches!(
                        expr,
                        Expr::Func(f)
                            if f.over.is_none()
                                && (f.filter.is_some()
                                    || !f.within_group.is_empty()
                                    || !matches!(
                                        f.name.as_str().to_ascii_lowercase().as_str(),
                                        "coalesce" | "nullif"
                                    ))
                    );
                    if is_direct_agg {
                        let mut ctx = ExtractCtx {
                            env,
                            qualify,
                            catalog,
                            probes: flat,
                        };
                        extract_expr_branches(expr, where_guard, &mut ctx);
                    } else {
                        let mut ctx = ExtractCtx {
                            env: post_env,
                            qualify,
                            catalog,
                            probes: s4,
                        };
                        extract_expr_branches(expr, &[], &mut ctx);
                    }
                } else if needs_s6 {
                    let mut ctx = ExtractCtx {
                        env: post_env,
                        qualify,
                        catalog,
                        probes: s6,
                    };
                    extract_expr_branches(expr, &[], &mut ctx);
                } else {
                    let mut ctx = ExtractCtx {
                        env,
                        qualify,
                        catalog,
                        probes: flat,
                    };
                    extract_expr_branches(expr, where_guard, &mut ctx);
                }
            }
        }
    }
}

type OwnedStageProbes = (
    Vec<(usize, ProbeBool)>,
    Vec<(usize, ProbeBool)>,
    Vec<(usize, ProbeBool)>,
    Vec<(usize, ProbeBool)>,
);

fn push_select_stages(
    stmt: &SelectStmt,
    qualify: bool,
    wraps: (bool, Vec<bool>),
    probes: OwnedStageProbes,
    plan: &mut ProbePlan,
) {
    let (wrap_base, wrapped_joins) = wraps;
    let (flat, s4, s5, s6) = probes;
    if !flat.is_empty() {
        plan.stages.push(ProbeStage::FlatSelect {
            stmt: stmt.clone(),
            probes: flat,
            wrap_base,
            wrapped_joins,
        });
    }
    if !s4.is_empty() {
        plan.stages.push(ProbeStage::GroupedSelect {
            stmt: stmt.clone(),
            probes: s4,
            qualify,
        });
    }
    if !s5.is_empty() {
        plan.stages.push(ProbeStage::WindowQualify {
            stmt: stmt.clone(),
            probes: s5,
            qualify,
        });
    }
    if !s6.is_empty() {
        plan.stages.push(ProbeStage::BoundedProj {
            stmt: stmt.clone(),
            probes: s6,
            qualify,
        });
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
) -> (bool, Vec<bool>) {
    let mut wrap_base = false;
    let mut wrapped_joins = vec![false; stmt.joins.len()];
    let base_alias = stmt.table_alias.as_deref().unwrap_or(&stmt.table);
    let base_nn = if stmt.unnest_from.is_none() && !stmt.is_cte_ref && !stmt.table.is_empty() {
        schema.first_not_null_col(stmt.schema.as_deref(), &stmt.table)
    } else {
        None
    };

    for (idx, j) in stmt.joins.iter().enumerate() {
        if !matches!(j.kind, JoinKind::Left | JoinKind::Right | JoinKind::Full) {
            continue;
        }
        let j_alias = j.alias.as_deref().unwrap_or(&j.table).to_owned();
        let j_nn = if j.lateral_subquery.is_none() && j.unnest.is_none() {
            schema
                .first_not_null_col(j.schema.as_deref(), &j.table)
                .map(str::to_owned)
        } else {
            None
        };
        let r_col = match j_nn {
            Some(c) => c,
            None => {
                wrapped_joins[idx] = true;
                format!("_cov_j{idx}")
            }
        };
        let l_col = match base_nn {
            Some(c) => c.to_owned(),
            None => {
                if matches!(j.kind, JoinKind::Right | JoinKind::Full) {
                    wrap_base = true;
                }
                "_cov_base".to_owned()
            }
        };
        push_join_match_specs(
            j.kind,
            (base_alias, &l_col),
            (&j_alias, &r_col),
            catalog,
            probes,
        );
    }
    (wrap_base, wrapped_joins)
}

fn push_join_match_specs(
    kind: JoinKind,
    left: (&str, &str),
    right: (&str, &str),
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    let (base_alias, l_col) = left;
    let (j_alias, r_col) = right;
    let frag = format!("{} {j_alias}", kind.as_sql());
    match kind {
        JoinKind::Left => {
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
                "matched",
                frag.clone(),
                format!("LEFT JOIN `{j_alias}` matched"),
                ProbeBool::ColNotNull(Some(j_alias.to_owned()), r_col.to_owned()),
            );
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
                "unmatched",
                frag,
                format!("LEFT JOIN `{j_alias}` unmatched (NULL right side)"),
                ProbeBool::ColNull(Some(j_alias.to_owned()), r_col.to_owned()),
            );
        }
        JoinKind::Right => {
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
                "matched",
                frag.clone(),
                format!("RIGHT JOIN `{j_alias}` matched"),
                ProbeBool::ColNotNull(Some(base_alias.to_owned()), l_col.to_owned()),
            );
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
                "unmatched",
                frag,
                format!("RIGHT JOIN `{j_alias}` unmatched (NULL left side)"),
                ProbeBool::ColNull(Some(base_alias.to_owned()), l_col.to_owned()),
            );
        }
        JoinKind::Full => {
            let l_nn = ProbeBool::ColNotNull(Some(base_alias.to_owned()), l_col.to_owned());
            let l_nu = ProbeBool::ColNull(Some(base_alias.to_owned()), l_col.to_owned());
            let r_nn = ProbeBool::ColNotNull(Some(j_alias.to_owned()), r_col.to_owned());
            let r_nu = ProbeBool::ColNull(Some(j_alias.to_owned()), r_col.to_owned());
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
                "matched",
                frag.clone(),
                format!("FULL JOIN `{j_alias}` both sides matched"),
                ProbeBool::And(vec![l_nn.clone(), r_nn.clone()]),
            );
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
                "left_only",
                frag.clone(),
                format!("FULL JOIN `{j_alias}` left-only row"),
                ProbeBool::And(vec![l_nn, r_nu]),
            );
            catalog.push_sql(
                probes,
                SqlBranchKind::JoinMatch,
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
    let op_sql = stmt.op.as_sql();
    let left_clean = strip_locks_in_ast(&stmt.left);
    let right_clean = strip_locks_in_ast(&stmt.right);
    match stmt.op {
        SetOpKind::Union | SetOpKind::UnionAll => {
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "left_non_empty",
                op_sql,
                format!("{op_sql} left arm produced rows"),
                ProbeBool::ExistsAst(Box::new(left_clean.clone())),
            );
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "right_non_empty",
                op_sql,
                format!("{op_sql} right arm produced rows"),
                ProbeBool::ExistsAst(Box::new(right_clean.clone())),
            );
        }
        SetOpKind::Intersect | SetOpKind::IntersectAll => {
            let inter = make_set_op_ast(SetOpKind::Intersect, &left_clean, &right_clean);
            let left_only = make_set_op_ast(SetOpKind::Except, &left_clean, &right_clean);
            let right_only = make_set_op_ast(SetOpKind::Except, &right_clean, &left_clean);
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "matched",
                op_sql,
                format!("{op_sql} intersection non-empty"),
                ProbeBool::ExistsAst(Box::new(inter)),
            );
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "left_only",
                op_sql,
                format!("{op_sql} rows only in left arm"),
                ProbeBool::ExistsAst(Box::new(left_only)),
            );
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "right_only",
                op_sql,
                format!("{op_sql} rows only in right arm"),
                ProbeBool::ExistsAst(Box::new(right_only)),
            );
        }
        SetOpKind::Except | SetOpKind::ExceptAll => {
            let kept = make_set_op_ast(SetOpKind::Except, &left_clean, &right_clean);
            let excluded = make_set_op_ast(SetOpKind::Intersect, &left_clean, &right_clean);
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "kept",
                op_sql,
                format!("{op_sql} kept rows from left arm"),
                ProbeBool::ExistsAst(Box::new(kept)),
            );
            catalog.push_sql(
                &mut set_probes,
                SqlBranchKind::SetOpBranch,
                "excluded",
                op_sql,
                format!("{op_sql} excluded rows matched in right arm"),
                ProbeBool::ExistsAst(Box::new(excluded)),
            );
        }
    }
    plan.stages
        .push(ProbeStage::DirectBools { probes: set_probes });
    crate::coverage::collect_ast_probe(&stmt.left, schema, catalog, plan);
    crate::coverage::collect_ast_probe(&stmt.right, schema, catalog, plan);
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
    for cte in &stmt.ctes {
        plan.user_ctes.push(cte.clone());
    }
    let mut rec_probes: Vec<(usize, ProbeBool)> = Vec::new();
    for cte in &stmt.ctes {
        if cte.recursive {
            if let Some((_, step)) = &cte.recursive_step {
                let frag = format!("WITH RECURSIVE {}", cte.name);
                catalog.push_sql(
                    &mut rec_probes,
                    SqlBranchKind::RecursiveCte,
                    "base_step",
                    frag.clone(),
                    format!("recursive CTE `{}` base step produced rows", cte.name),
                    ProbeBool::ExistsAst(Box::new(strip_locks_in_ast(&cte.base))),
                );
                catalog.push_sql(
                    &mut rec_probes,
                    SqlBranchKind::RecursiveCte,
                    "recursive_step",
                    frag.clone(),
                    format!("recursive CTE `{}` recursive step produced rows", cte.name),
                    ProbeBool::ExistsAst(Box::new(strip_locks_in_ast(step))),
                );
                if let Some(cyc) = &cte.cycle {
                    let cyc_sel = SelectStmt {
                        schema: None,
                        table: cte.name.clone(),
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
                                name: cyc.set_column.clone(),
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
                    };
                    catalog.push_sql(
                        &mut rec_probes,
                        SqlBranchKind::RecursiveCte,
                        "cycle_detected",
                        frag,
                        format!("recursive CTE `{}` detected a cycle", cte.name),
                        ProbeBool::ExistsAst(Box::new(QueryAst::Select(Box::new(cyc_sel)))),
                    );
                }
            }
        }
        crate::coverage::collect_ast_probe(&cte.base, schema, catalog, plan);
        if let Some((_, step)) = &cte.recursive_step {
            crate::coverage::collect_ast_probe(step, schema, catalog, plan);
        }
    }
    if !rec_probes.is_empty() {
        plan.stages
            .push(ProbeStage::DirectBools { probes: rec_probes });
    }
    crate::coverage::collect_ast_probe(&stmt.main, schema, catalog, plan);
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
    let mut parent_probes: Vec<(usize, ProbeBool)> = Vec::new();
    if let Some(pf) = &stmt.parent_filter {
        let mut ctx = ExtractCtx {
            env: &parent_env,
            qualify: false,
            catalog,
            probes: &mut parent_probes,
        };
        extract_clause_branches(
            pf,
            (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
            &[],
            &mut ctx,
        );
    }
    let child_exists = build_lateral_child_exists_ast(stmt);
    let parent_guard: Vec<ProbeBool> = stmt
        .parent_filter
        .as_ref()
        .map(|pf| vec![ProbeBool::IsTrue(pf.clone())])
        .unwrap_or_default();
    let frag = format!("LEFT JOIN LATERAL {}", stmt.child_table);
    catalog.push_sql(
        &mut parent_probes,
        SqlBranchKind::JoinMatch,
        "matched",
        frag.clone(),
        format!("LATERAL `{}` had matching child rows", stmt.alias),
        ProbeBool::guarded(
            &parent_guard,
            ProbeBool::ExistsAst(Box::new(child_exists.clone())),
        ),
    );
    catalog.push_sql(
        &mut parent_probes,
        SqlBranchKind::JoinMatch,
        "unmatched",
        frag,
        format!("LATERAL `{}` had no matching child rows", stmt.alias),
        ProbeBool::guarded(
            &parent_guard,
            ProbeBool::NotExistsAst(Box::new(child_exists)),
        ),
    );
    let mut p_aliases = vec![(stmt.parent_table.clone(), "_p")];
    if stmt.child_table != stmt.parent_table {
        p_aliases.push((stmt.child_table.clone(), "_c"));
    }
    plan.stages.push(ProbeStage::DmlCustomCtes {
        ctes: Vec::new(),
        from_sql: CustomFrom::LateralParent {
            parent_schema: stmt.parent_schema.clone(),
            parent_table: stmt.parent_table.clone(),
            parent_filter: None,
        },
        probes: parent_probes,
        qualify: true,
        table_aliases: p_aliases,
        default_schema: stmt.parent_schema.clone(),
    });

    if let Some(cf) = &stmt.child_filter {
        collect_lateral_child_filter(stmt, cf, schema, catalog, plan);
    }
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
    let mut child_probes: Vec<(usize, ProbeBool)> = Vec::new();
    {
        let mut ctx = ExtractCtx {
            env: &child_env,
            qualify: true,
            catalog,
            probes: &mut child_probes,
        };
        extract_clause_branches(
            cf,
            (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
            &[],
            &mut ctx,
        );
    }
    if !child_probes.is_empty() {
        plan.stages.push(ProbeStage::DmlCustomCtes {
            ctes: Vec::new(),
            from_sql: CustomFrom::LateralChildFilter {
                parent_schema: stmt.parent_schema.clone(),
                parent_table: stmt.parent_table.clone(),
                parent_key: stmt.parent_key.clone(),
                parent_filter: stmt.parent_filter.clone(),
                child_schema: stmt.child_schema.clone(),
                child_table: stmt.child_table.clone(),
                child_fk: stmt.child_fk.clone(),
            },
            probes: child_probes,
            qualify: true,
            table_aliases: vec![
                (stmt.parent_table.clone(), "_p"),
                (stmt.child_table.clone(), "_c"),
            ],
            default_schema: stmt.child_schema.clone(),
        });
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
            ctes: s.ctes.clone(),
            main: strip_locks_in_ast(&s.main),
            tag: None,
        })),
        other => other.clone(),
    }
}

/// Emit a complete `ProbePlan` into a single 1-RTT `CompiledQuery` (`op_tag = None`, uncacheable).
pub(crate) fn emit_probe_plan(
    plan: &ProbePlan,
) -> Option<(crate::writer::CompiledQuery, Vec<usize>)> {
    let mut indices = Vec::new();
    for stage in &plan.stages {
        indices.extend(stage.probe_indices());
    }
    if indices.is_empty() && plan.attempted_count_source.is_none() {
        return None;
    }

    let mut w = SqlWriter::new(None);
    w.mark_uncacheable();

    let single_flat = plan.user_ctes.is_empty()
        && plan.stages.len() == 1
        && plan.attempted_count_source.is_none()
        && !plan.stages[0].has_custom_ctes();

    if single_flat {
        write_stage_body(&mut w, &plan.stages[0], false);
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

    let mut first_cte = true;
    for cte in &plan.user_ctes {
        if !first_cte {
            w.push_str(",\n");
        }
        first_cte = false;
        write_user_cte(w, cte);
    }

    let mut stage_names: Vec<String> = Vec::with_capacity(plan.stages.len());
    for (idx, stage) in plan.stages.iter().enumerate() {
        if let ProbeStage::DmlCustomCtes { ctes, .. } = stage {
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
        w.with_indented_parens(|w| write_stage_body(w, stage, true));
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

fn write_stage_body(w: &mut SqlWriter, stage: &ProbeStage, alias_col: bool) {
    match stage {
        ProbeStage::FlatSelect {
            stmt,
            probes,
            wrap_base,
            wrapped_joins,
        } => write_flat_select_stage(w, stmt, probes, *wrap_base, wrapped_joins, alias_col),
        ProbeStage::GroupedSelect {
            stmt,
            probes,
            qualify,
        } => write_grouped_stage(w, stmt, probes, *qualify, alias_col),
        ProbeStage::WindowQualify {
            stmt,
            probes,
            qualify,
        } => write_window_stage(w, stmt, probes, *qualify, alias_col),
        ProbeStage::BoundedProj {
            stmt,
            probes,
            qualify,
        } => write_bounded_stage(w, stmt, probes, *qualify, alias_col),
        ProbeStage::DirectBools { probes } => {
            w.push_str("SELECT ARRAY[");
            w.write_sep(probes, ", ", |w, (_, pb)| write_probe_bool(w, pb, false));
            w.push_str(if alias_col { "] AS b" } else { "]" });
        }
        ProbeStage::DmlFilter {
            schema,
            table,
            extra_tables,
            probes,
            qualify,
        } => {
            let prev_schema = std::mem::replace(&mut w.default_schema, schema.clone());
            write_filter_array_header(w, probes, *qualify, alias_col);
            w.push_str("\nFROM ");
            w.push_str(&qualify_table(schema.as_deref(), table));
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
            let prev_schema = std::mem::replace(&mut w.default_schema, default_schema.clone());
            let prev_aliases = std::mem::replace(&mut w.table_aliases, table_aliases.clone());
            write_filter_array_header(w, probes, *qualify, alias_col);
            crate::coverage::probe_dml::write_custom_from(w, from_sql);
            w.table_aliases = prev_aliases;
            w.default_schema = prev_schema;
        }
    }
}

fn write_filter_array_header(
    w: &mut SqlWriter,
    probes: &[(usize, ProbeBool)],
    qualify: bool,
    alias_col: bool,
) {
    w.push_str("SELECT ARRAY[\n  ");
    w.write_sep(probes, ",\n  ", |w, (_, pb)| {
        w.push_str("count(*) FILTER (WHERE ");
        write_probe_bool(w, pb, qualify);
        w.push_str(") > 0");
    });
    w.push_str(if alias_col { "\n] AS b" } else { "\n]" });
}

fn write_flat_select_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    wrap_base: bool,
    wrapped_joins: &[bool],
    alias_col: bool,
) {
    let prev_schema = std::mem::replace(&mut w.default_schema, stmt.schema.clone());
    let qualify =
        !stmt.joins.is_empty() || stmt.table_alias.is_some() || stmt.unnest_from.is_some();
    write_filter_array_header(w, probes, qualify, alias_col);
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
        let eff_schema = stmt.schema.as_deref().or(if stmt.is_cte_ref {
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
        let q = qualify_table(
            j.schema.as_deref().or(w.default_schema.as_deref()),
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

fn write_outer_col_agg(w: &mut SqlWriter, count: usize, alias_col: bool) {
    w.push_str("SELECT ARRAY[");
    for i in 0..count {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str("count(*) FILTER (WHERE _c");
        w.sql.push_str(w.itoa_buf.format(i));
        w.push_str(") > 0");
    }
    w.push_str(if alias_col {
        "] AS b\nFROM "
    } else {
        "]\nFROM "
    });
}

fn write_inner_probe_cols_aliased(w: &mut SqlWriter, probes: &[(usize, ProbeBool)], qualify: bool) {
    for (idx, (_, pb)) in probes.iter().enumerate() {
        if idx > 0 {
            w.push_str(", ");
        }
        w.push_str("(");
        write_probe_bool(w, pb, qualify);
        w.push_str(") AS _c");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
}

fn write_grouped_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    qualify: bool,
    alias_col: bool,
) {
    let prev_schema = std::mem::replace(&mut w.default_schema, stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), alias_col);
    w.with_indented_parens(|w| {
        w.push_str("SELECT ");
        write_inner_probe_cols_aliased(w, probes, qualify);
        write_from_and_joins(w, stmt, false, &[]);
        if let Some(filter) = &stmt.filter {
            w.push_str("\nWHERE ");
            w.write_expr(filter, 0, qualify);
        }
        write_group_by_clause(w, &stmt.group_by, qualify, &[]);
    });
    w.push_str(" AS _cov_g");
    w.default_schema = prev_schema;
}

fn write_window_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    qualify: bool,
    alias_col: bool,
) {
    let prev_schema = std::mem::replace(&mut w.default_schema, stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), alias_col);
    w.with_indented_parens(|w| {
        w.push_str("SELECT ");
        write_inner_probe_cols_aliased(w, probes, qualify);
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
    w.push_str(" AS _cov_w");
    w.default_schema = prev_schema;
}

fn write_bounded_stage(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    qualify: bool,
    alias_col: bool,
) {
    let prev_schema = std::mem::replace(&mut w.default_schema, stmt.schema.clone());
    write_outer_col_agg(w, probes.len(), alias_col);
    w.with_indented_parens(|w| {
        if let Some(qualify_expr) = &stmt.qualify {
            let mut hoisted = Vec::new();
            let rewritten_q = crate::emit::hoist_windows(qualify_expr, &mut hoisted);
            w.push_str("SELECT ");
            for idx in 0..probes.len() {
                if idx > 0 {
                    w.push_str(", ");
                }
                w.push_str("_c");
                w.sql.push_str(w.itoa_buf.format(idx));
            }
            w.push_str("\nFROM ");
            w.with_indented_parens(|w| {
                write_bounded_select_inner(w, stmt, probes, qualify, &hoisted, false);
            });
            w.push_str(" AS _cov_q\nWHERE ");
            w.write_expr(&rewritten_q, 0, false);
            write_limit_offset(w, stmt);
        } else {
            write_bounded_select_inner(w, stmt, probes, qualify, &[], true);
        }
    });
    w.push_str(" AS _cov_b");
    w.default_schema = prev_schema;
}

fn write_bounded_select_inner(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    probes: &[(usize, ProbeBool)],
    qualify: bool,
    extra_hoisted: &[(String, Expr)],
    include_limit_offset: bool,
) {
    let distinct_on = match stmt.items.first() {
        Some(SelectItem::Distinct(on)) => Some(on.as_slice()),
        _ => None,
    };
    w.push_str("SELECT");
    if let Some(on) = distinct_on {
        if !on.is_empty() {
            w.push_str(" DISTINCT ON (");
            w.write_sep(on, ", ", |w, e| w.write_expr(e, 0, qualify));
            w.push_str(")");
        } else {
            w.push_str(" DISTINCT");
        }
    }
    w.push_str(" ");
    write_inner_probe_cols_aliased(w, probes, qualify);
    for (alias, expr) in extra_hoisted {
        w.push_str(", ");
        w.write_expr(expr, 0, qualify);
        w.push_str(" AS ");
        w.push_str(&quote_ident(alias));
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
    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        let q = if qualify {
            crate::writer::OrderQualify::Table
        } else {
            crate::writer::OrderQualify::None
        };
        w.write_order_by(&stmt.order_by, q);
    }
    if include_limit_offset {
        write_limit_offset(w, stmt);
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
