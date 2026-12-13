//! Structural SQL AST branch coverage compiler (`compile_coverage_probe` & `finalize_probe_hits`).

pub mod builtins;
pub mod extract;
pub mod nullability;
pub mod probe_dml;
pub mod probe_select;
pub mod types;
pub mod volatility;

use std::collections::HashMap;

use pgdorm_ir::Value;

use crate::ast::{Expr, GroupByItem, JoinCondition, OrderBy, SelectItem, SelectStmt};
use crate::compose::QueryAst;
pub use crate::coverage::builtins::{
    is_deceptive_stable_builtin, is_session_mutating_builtin, lookup_builtin, BuiltinFuncMeta,
    BuiltinKind, BuiltinVolatility, NullabilityRule, BUILTIN_FUNC_TABLE, DECEPTIVE_STABLE_BUILTINS,
    SESSION_MUTATING_BUILTINS,
};
use crate::coverage::extract::{substitute_slots_in_ast, BranchCatalog};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::probe_dml::{
    collect_delete_probe, collect_insert_from_select_probe, collect_insert_many_probe,
    collect_insert_probe, collect_merge_probe, collect_update_probe,
};
use crate::coverage::probe_select::{
    collect_lateral_jsonb_probe, collect_select_probe_with_outer, collect_set_op_probe_with_outer,
    collect_with_probe_with_outer, emit_probe_plan, ProbePlan,
};
pub use crate::coverage::types::{
    CoverageProbe, ProbeSkipReason, ProbeTiming, ResultDerivedRule, SchemaNullability,
    SqlBranchKind, SqlBranchSpec, UserFuncMeta,
};
pub use crate::coverage::volatility::check_probe_safety;

/// Compile a structural SQL AST coverage probe for `ast` under `schema`.
pub fn compile_coverage_probe(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<CoverageProbe, ProbeSkipReason> {
    compile_coverage_probe_inner(ast, schema, false)
}

/// Compile a coverage probe for lowered external wire SQL, leaving unqualified relations
/// unqualified so PostgreSQL resolves `pg_temp` and session `search_path` identically to the wire.
pub fn compile_wire_coverage_probe(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<CoverageProbe, ProbeSkipReason> {
    compile_coverage_probe_inner(ast, schema, true)
}

/// Compile a structural SQL AST coverage probe, substituting any bound prepared-query slots first.
pub fn compile_coverage_probe_with_slots(
    ast: &QueryAst,
    schema: &SchemaNullability,
    slots: &HashMap<String, Value>,
) -> Result<CoverageProbe, ProbeSkipReason> {
    if slots.is_empty() {
        return compile_coverage_probe_inner(ast, schema, false);
    }
    let resolved = substitute_slots_in_ast(ast, slots);
    compile_coverage_probe_inner(&resolved, schema, false)
}

fn compile_coverage_probe_inner(
    ast: &QueryAst,
    schema: &SchemaNullability,
    preserve_unqualified: bool,
) -> Result<CoverageProbe, ProbeSkipReason> {
    check_probe_safety(ast, schema)?;

    let timing = probe_timing_for(ast);
    let has_row_lock = ast_has_row_lock(ast);
    let mut catalog = BranchCatalog::default();
    let mut plan = ProbePlan::default();
    let static_attempted_rows = collect_ast_probe(ast, schema, &mut catalog, &mut plan);
    let needs_attempted_count = plan.attempted_count_source.is_some();

    let (probe_query, sql_branch_indices) = match emit_probe_plan(&plan, preserve_unqualified) {
        Some((q, idxs)) => (Some(q), idxs),
        None => (None, Vec::new()),
    };

    Ok(CoverageProbe {
        branches: catalog.branches,
        probe_query,
        timing,
        sql_branch_indices,
        result_derived: catalog.result_derived,
        needs_attempted_count,
        static_attempted_rows,
        has_row_lock,
    })
}

pub(crate) fn collect_ast_probe(
    ast: &QueryAst,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Option<u64> {
    collect_ast_probe_with_outer(ast, None, schema, catalog, plan)
}

pub(crate) fn collect_ast_probe_with_outer(
    ast: &QueryAst,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Option<u64> {
    match ast {
        QueryAst::Select(s) => {
            collect_select_probe_with_outer(s, outer_env, schema, catalog, plan);
            None
        }
        QueryAst::SetOp(s) => {
            collect_set_op_probe_with_outer(s, outer_env, schema, catalog, plan);
            None
        }
        QueryAst::With(s) => {
            collect_with_probe_with_outer(s, outer_env, schema, catalog, plan);
            None
        }
        QueryAst::LateralJsonb(s) => {
            collect_lateral_jsonb_probe(s, schema, catalog, plan);
            None
        }
        QueryAst::Update(s) => {
            collect_update_probe(s, schema, catalog, plan);
            None
        }
        QueryAst::Delete(s) => {
            collect_delete_probe(s, schema, catalog, plan);
            None
        }
        QueryAst::Insert(s) => collect_insert_probe(s, schema, catalog, plan),
        QueryAst::InsertMany(s) => collect_insert_many_probe(s, schema, catalog, plan),
        QueryAst::InsertFromSelect(s) => {
            collect_insert_from_select_probe(s, schema, catalog, plan);
            None
        }
        QueryAst::Merge(s) => {
            collect_merge_probe(s, schema, catalog, plan);
            None
        }
    }
}

fn probe_timing_for(ast: &QueryAst) -> ProbeTiming {
    match ast {
        QueryAst::Select(_) | QueryAst::SetOp(_) | QueryAst::LateralJsonb(_) => {
            ProbeTiming::ReadOnly
        }
        QueryAst::With(w) => probe_timing_for(&w.main),
        QueryAst::Insert(_)
        | QueryAst::InsertMany(_)
        | QueryAst::InsertFromSelect(_)
        | QueryAst::Update(_)
        | QueryAst::Delete(_)
        | QueryAst::Merge(_) => ProbeTiming::BeforeMain,
    }
}

fn ast_has_row_lock(ast: &QueryAst) -> bool {
    match ast {
        QueryAst::Select(s) => select_has_row_lock(s),
        QueryAst::SetOp(s) => {
            ast_has_row_lock(&s.left)
                || ast_has_row_lock(&s.right)
                || order_bys_have_row_lock(&s.order_by)
        }
        QueryAst::With(w) => {
            ast_has_row_lock(&w.main)
                || w.ctes.iter().any(|c| {
                    ast_has_row_lock(&c.base)
                        || c.recursive_step
                            .as_ref()
                            .is_some_and(|(_, st)| ast_has_row_lock(st))
                })
        }
        QueryAst::LateralJsonb(l) => {
            opt_expr_has_row_lock(l.parent_filter.as_ref())
                || opt_expr_has_row_lock(l.child_filter.as_ref())
                || order_bys_have_row_lock(&l.child_order_by)
                || order_bys_have_row_lock(&l.order_by)
        }
        _ => false,
    }
}

fn select_has_row_lock(s: &SelectStmt) -> bool {
    s.for_lock.is_some()
        || s.joins.iter().any(|j| {
            j.lateral_subquery.as_deref().is_some_and(ast_has_row_lock)
                || matches!(&j.condition, JoinCondition::OnExpr(e) if expr_has_row_lock(e))
                || opt_expr_has_row_lock(j.extra_filter.as_ref())
        })
        || s.items.iter().any(|item| match item {
            SelectItem::Column(_) => false,
            SelectItem::Expr { expr, .. } => expr_has_row_lock(expr),
            SelectItem::Distinct(es) => es.iter().any(expr_has_row_lock),
        })
        || opt_expr_has_row_lock(s.filter.as_ref())
        || s.group_by.iter().any(|gb| match gb {
            GroupByItem::Expr(e) => expr_has_row_lock(e),
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => es.iter().any(expr_has_row_lock),
            GroupByItem::GroupingSets(sets) => sets.iter().any(|g| g.iter().any(expr_has_row_lock)),
        })
        || opt_expr_has_row_lock(s.having.as_ref())
        || opt_expr_has_row_lock(s.qualify.as_ref())
        || order_bys_have_row_lock(&s.order_by)
}

fn opt_expr_has_row_lock(expr: Option<&Expr>) -> bool {
    expr.is_some_and(expr_has_row_lock)
}

fn order_bys_have_row_lock(items: &[OrderBy]) -> bool {
    items
        .iter()
        .any(|ob| opt_expr_has_row_lock(ob.expr.as_ref()))
}

fn expr_has_row_lock(expr: &Expr) -> bool {
    match expr {
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            select_has_row_lock(subquery)
        }
        Expr::InSubquery { expr, subquery, .. } => {
            expr_has_row_lock(expr) || select_has_row_lock(subquery)
        }
        Expr::Binary { left, right, .. } => expr_has_row_lock(left) || expr_has_row_lock(right),
        Expr::Between {
            expr, low, high, ..
        } => expr_has_row_lock(expr) || expr_has_row_lock(low) || expr_has_row_lock(high),
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => expr_has_row_lock(expr) || expr_has_row_lock(pattern) || expr_has_row_lock(escape),
        Expr::Case { whens, else_expr } => {
            whens
                .iter()
                .any(|(c, r)| expr_has_row_lock(c) || expr_has_row_lock(r))
                || opt_expr_has_row_lock(else_expr.as_deref())
        }
        Expr::Func(f) => {
            f.args.iter().any(expr_has_row_lock)
                || opt_expr_has_row_lock(f.filter.as_deref())
                || order_bys_have_row_lock(&f.order_by)
                || order_bys_have_row_lock(&f.within_group)
                || f.over.as_ref().is_some_and(|w| {
                    w.partition_by.iter().any(expr_has_row_lock)
                        || order_bys_have_row_lock(&w.order_by)
                })
        }
        Expr::AtTimeZone { expr, tz } => expr_has_row_lock(expr) || expr_has_row_lock(tz),
        Expr::InList { expr, list, .. } => {
            expr_has_row_lock(expr) || list.iter().any(expr_has_row_lock)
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
        | Expr::Extract { source: expr, .. } => expr_has_row_lock(expr),
        Expr::Tuple(items) => items.iter().any(expr_has_row_lock),
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_) => false,
    }
}

/// Merge SQL probe booleans and `CommandComplete` `rows_affected` into final per-branch hit flags.
pub fn finalize_probe_hits(
    probe: &CoverageProbe,
    sql_hits: &[bool],
    rows_affected: u64,
    attempted_rows: Option<u64>,
) -> Vec<bool> {
    let mut hits = vec![false; probe.branches.len()];
    for (pos, &branch_idx) in probe.sql_branch_indices.iter().enumerate() {
        if let Some(&v) = sql_hits.get(pos) {
            if let Some(slot) = hits.get_mut(branch_idx) {
                *slot = v;
            }
        }
    }
    let eff_attempted = attempted_rows.or(probe.static_attempted_rows);
    for rule in &probe.result_derived {
        match *rule {
            ResultDerivedRule::DmlNonZero { branch_index } => {
                if let Some(slot) = hits.get_mut(branch_index) {
                    *slot = rows_affected > 0;
                }
            }
            ResultDerivedRule::DmlZero { branch_index } => {
                if let Some(slot) = hits.get_mut(branch_index) {
                    *slot = rows_affected == 0;
                }
            }
            ResultDerivedRule::OnConflictInserted { branch_index } => {
                if let Some(slot) = hits.get_mut(branch_index) {
                    *slot = rows_affected > 0;
                }
            }
            ResultDerivedRule::OnConflictSkipped { branch_index } => {
                if let Some(slot) = hits.get_mut(branch_index) {
                    *slot = eff_attempted.is_some_and(|a| rows_affected < a);
                }
            }
            ResultDerivedRule::GateOnRowsAffected { branch_index } => {
                if rows_affected == 0 {
                    if let Some(slot) = hits.get_mut(branch_index) {
                        *slot = false;
                    }
                }
            }
        }
    }
    hits
}
