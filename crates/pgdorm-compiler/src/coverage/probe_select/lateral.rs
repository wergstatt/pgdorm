//! `INCLUDE`/`KNN`/`LATERAL` subquery and `JOIN ON` branch collectors.

use pgdorm_ir::{PgType, Value};

use super::{compile_correlated_laterals, ProbePlan, ProbeStage};
use crate::ast::{
    BinOp, Expr, ExprOrigin, FuncExpr, FuncName, JoinClause, JoinCondition, JoinKind, JoinOrigin,
    SelectItem, SelectStmt,
};
use crate::compose::QueryAst;
use crate::coverage::extract::{
    expr_contains_aggregate_in_schema, extract_pred_tree, is_ast_correlated,
    strip_correlation_guards, BranchCatalog, CorrelatedSubquery, ExtractCtx, ProbeBool,
    StageProbes,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

pub(super) fn collect_include_children_branches(
    stmt: &SelectStmt,
    where_guard: &[ProbeBool],
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    for j in &stmt.joins {
        let is_decorr = match j.origin {
            Some(JoinOrigin::Include) => false,
            Some(JoinOrigin::IncludeDecorrelated) => true,
            _ => continue,
        };
        let alias = j.alias.as_deref().unwrap_or(&j.table).to_owned();
        let lat_is_columnar = !is_decorr
            && matches!(
                j.lateral_subquery.as_deref(),
                Some(QueryAst::Select(sub))
                    if matches!(
                        sub.items.first(),
                        Some(SelectItem::Expr { alias: Some(a), .. }) if a == "_a0"
                    )
            );
        let (has_child_pb, empty_pb) = if is_decorr || lat_is_columnar {
            let key_col = Expr::Column {
                table: Some(alias.clone()),
                name: if is_decorr { "_k0" } else { "_a0" }.to_owned(),
            };
            (
                ProbeBool::IsNotNull(key_col.clone()),
                ProbeBool::IsNull(key_col),
            )
        } else {
            let len_expr = Expr::Func(Box::new(FuncExpr {
                name: FuncName::known_builtin("jsonb_array_length"),
                args: vec![Expr::Column {
                    table: Some(alias.clone()),
                    name: "items".to_owned(),
                }],
                distinct: false,
                order_by: Vec::new(),
                within_group: Vec::new(),
                filter: None,
                over: None,
            }));
            let zero = Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            };
            let has_children = Expr::Binary {
                left: Box::new(len_expr.clone()),
                op: BinOp::Gt,
                right: Box::new(zero.clone()),
            };
            let is_empty = Expr::Binary {
                left: Box::new(len_expr),
                op: BinOp::Eq,
                right: Box::new(zero),
            };
            (ProbeBool::IsTrue(has_children), ProbeBool::IsTrue(is_empty))
        };
        let frag = format!("include {alias}");
        catalog.with_provenance(Some("include".to_owned()), None, |catalog| {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::IncludeChildren),
                "has_children",
                frag.clone(),
                format!("include `{alias}` returned >= 1 child"),
                ProbeBool::guarded(where_guard, has_child_pb),
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::IncludeChildren),
                "empty",
                frag,
                format!("include `{alias}` returned 0 children"),
                ProbeBool::guarded(where_guard, empty_pb),
            );
        });
    }
}

fn strip_lateral_select_for_user_probes(sub: &SelectStmt) -> SelectStmt {
    SelectStmt {
        items: Vec::new(),
        group_by: Vec::new(),
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        ..sub.clone()
    }
}

fn build_knn_user_filter_ast(lat: &QueryAst) -> Option<QueryAst> {
    let QueryAst::SetOp(set_op) = lat else {
        return None;
    };
    let QueryAst::Select(le_sub) = &set_op.left else {
        return None;
    };
    let le_filter = le_sub.filter.as_ref()?;
    let (_, Some(user_rem)) = strip_correlation_guards(le_filter) else {
        return None;
    };
    let mut probe_sel = strip_lateral_select_for_user_probes(le_sub);
    let le_corr = extract_correlation_expr(le_filter);
    let gt_corr = match &set_op.right {
        QueryAst::Select(gt_sub) => gt_sub.filter.as_ref().and_then(extract_correlation_expr),
        _ => None,
    };
    let combined_corr = match (le_corr, gt_corr) {
        (Some(l), Some(g)) => Some(Expr::Annotated {
            expr: Box::new(Expr::Binary {
                left: Box::new(l),
                op: BinOp::Or,
                right: Box::new(g),
            }),
            origin: ExprOrigin::SemiJoinCorrelation,
        }),
        (Some(c), None) | (None, Some(c)) => Some(Expr::Annotated {
            expr: Box::new(c),
            origin: ExprOrigin::SemiJoinCorrelation,
        }),
        (None, None) => None,
    };
    probe_sel.filter = Some(match combined_corr {
        Some(corr) => Expr::Binary {
            left: Box::new(corr),
            op: BinOp::And,
            right: Box::new(user_rem),
        },
        None => user_rem,
    });
    Some(QueryAst::Select(Box::new(probe_sel)))
}

fn extract_correlation_expr(expr: &Expr) -> Option<Expr> {
    match expr {
        Expr::Annotated {
            expr: inner,
            origin: ExprOrigin::SemiJoinCorrelation,
        } => Some((**inner).clone()),
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => match (
            extract_correlation_expr(left),
            extract_correlation_expr(right),
        ) {
            (None, None) => None,
            (Some(e), None) | (None, Some(e)) => Some(e),
            (Some(l), Some(r)) => Some(Expr::Binary {
                left: Box::new(l),
                op: BinOp::And,
                right: Box::new(r),
            }),
        },
        _ => None,
    }
}

fn lateral_probe_ast_for_origin(origin: JoinOrigin, lat: &QueryAst) -> Option<QueryAst> {
    match origin {
        JoinOrigin::Include | JoinOrigin::IncludeDecorrelated => {
            let inner_sel = match lat {
                QueryAst::Select(sub) => Some(sub.as_ref()),
                QueryAst::With(w) => w.ctes.first().and_then(|c| match &c.base {
                    QueryAst::Select(sub) => Some(sub.as_ref()),
                    _ => None,
                }),
                _ => None,
            }?;
            Some(QueryAst::Select(Box::new(
                strip_lateral_select_for_user_probes(inner_sel),
            )))
        }
        JoinOrigin::AsofJoin => match lat {
            QueryAst::Select(sub) => Some(QueryAst::Select(Box::new(
                strip_lateral_select_for_user_probes(sub),
            ))),
            _ => None,
        },
        JoinOrigin::KnnJoin => build_knn_user_filter_ast(lat),
    }
}

pub(super) fn collect_lateral_join_subquery_probes(
    stmt: &SelectStmt,
    join_pos: (usize, &JoinClause),
    lat: &QueryAst,
    env_schema: (Option<&NullabilityEnv<'_>>, &SchemaNullability),
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let (idx, j) = join_pos;
    let (outer_env, schema) = env_schema;
    let owned_ast;
    let target_lat = if let Some(origin) = j.origin {
        let Some(stripped) = lateral_probe_ast_for_origin(origin, lat) else {
            return;
        };
        owned_ast = stripped;
        &owned_ast
    } else {
        lat
    };
    let base_pre =
        NullabilityEnv::from_select_joins_with_ctes(stmt, idx, schema, &plan.active_ctes);
    let pre_env = match outer_env {
        Some(outer) => base_pre.with_outer_scope(outer),
        None => base_pre,
    };
    if is_ast_correlated(target_lat, &pre_env) {
        let laterals = compile_correlated_laterals(
            vec![CorrelatedSubquery {
                ast: target_lat.clone(),
                guards: Vec::new(),
            }],
            &pre_env,
            schema,
            catalog,
            plan,
        );
        if !laterals.is_empty() {
            let mut pre_stmt = stmt.clone();
            pre_stmt.joins = stmt.joins[..idx].to_vec();
            let pre_qualify = outer_env.is_some()
                || !pre_stmt.joins.is_empty()
                || pre_stmt.table_alias.is_some()
                || pre_stmt.unnest_from.is_some()
                || pre_stmt.from_source.is_some();
            plan.push_stage(
                ProbeStage::FlatSelect {
                    stmt: pre_stmt,
                    probes: Vec::new(),
                    laterals,
                    qualify: pre_qualify,
                    wrap_base: false,
                    wrapped_joins: Vec::new(),
                },
                Vec::new(),
            );
        }
    } else {
        crate::coverage::collect_ast_probe(target_lat, schema, catalog, plan);
    }
}

pub(super) struct JoinOnProbeCtx<'a, 'b> {
    pub(super) stmt: &'a SelectStmt,
    pub(super) idx: usize,
    pub(super) join: &'a JoinClause,
    pub(super) outer_env: Option<&'a NullabilityEnv<'b>>,
    pub(super) schema: &'a SchemaNullability,
}

fn join_on_pairs_expr(pairs: &[(String, String, String, String)]) -> Option<Expr> {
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
    let first = iter.next()?;
    Some(iter.fold(first, |acc, rhs| Expr::Binary {
        left: Box::new(acc),
        op: BinOp::And,
        right: Box::new(rhs),
    }))
}

fn join_condition_expr(cond: &JoinCondition) -> Option<Expr> {
    match cond {
        JoinCondition::On(pairs) => join_on_pairs_expr(pairs),
        JoinCondition::OnExpr(e) => Some(e.clone()),
        JoinCondition::Using(_) | JoinCondition::None => None,
    }
}

pub(super) fn collect_single_join_on_probes(
    probe_ctx: JoinOnProbeCtx<'_, '_>,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let JoinOnProbeCtx {
        stmt,
        idx,
        join: j,
        outer_env,
        schema,
    } = probe_ctx;
    if j.origin == Some(JoinOrigin::IncludeDecorrelated) {
        return;
    }
    let cond_expr = join_condition_expr(&j.condition);
    if cond_expr.is_none() && j.extra_filter.is_none() {
        return;
    }
    let base_join_env =
        NullabilityEnv::from_select_joins_with_ctes(stmt, idx, schema, &plan.active_ctes);
    let mut join_env = match outer_env {
        Some(outer) => base_join_env.with_outer_scope(outer),
        None => base_join_env,
    };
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
        if let Some(e) = &cond_expr {
            extract_pred_tree(e, SqlBranchKind::JoinPredicate, &[], &mut ctx);
        }
        if let Some(extra) = &j.extra_filter {
            let extra_guards = cond_expr
                .as_ref()
                .map(|e| vec![ProbeBool::IsNotFalse(e.clone())])
                .unwrap_or_default();
            extract_pred_tree(extra, SqlBranchKind::JoinPredicate, &extra_guards, &mut ctx);
        }
    }
    let laterals =
        compile_correlated_laterals(join_stage.correlated, &join_env, schema, catalog, plan);
    if join_stage.probes.is_empty()
        && join_stage.gates.is_empty()
        && laterals.is_empty()
        && join_stage.subqueries.is_empty()
    {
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
        origin: j.origin,
    });
    let stage_idx = plan.push_stage(
        ProbeStage::FlatSelect {
            stmt: pre_stmt,
            probes: join_stage.probes,
            laterals,
            qualify: true,
            wrap_base: false,
            wrapped_joins: Vec::new(),
        },
        join_stage.gates,
    );
    plan.collect_deferred_subqueries(join_stage.subqueries, stage_idx, schema, catalog);
}

pub(super) fn select_has_grouping(stmt: &SelectStmt, schema: &SchemaNullability) -> bool {
    !stmt.group_by.is_empty()
        || stmt.having.is_some()
        || stmt.items.iter().any(|it| match it {
            SelectItem::Expr { expr, .. } => expr_contains_aggregate_in_schema(expr, Some(schema)),
            _ => false,
        })
}

pub(super) fn select_needs_bounded_stage6(stmt: &SelectStmt, has_grouping: bool) -> bool {
    let has_distinct_on = stmt
        .items
        .iter()
        .any(|it| matches!(it, SelectItem::Distinct(on) if !on.is_empty()));
    has_distinct_on
        || stmt.limit.is_some()
        || stmt.offset.is_some()
        || stmt.having.is_some()
        || has_grouping
}
