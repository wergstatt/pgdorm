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

use crate::ast::SelectStmt;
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
    collect_select_probe_with_outer, collect_set_op_probe_with_outer,
    collect_with_probe_with_outer, emit_probe_plan, ProbePlan,
};
pub use crate::coverage::types::{
    CoverageProbe, ProbeSkipReason, ProbeTiming, ResultDerivedRule, SchemaNullability,
    SqlBranchKind, SqlBranchSpec,
};
pub use crate::coverage::volatility::{check_probe_safety, check_probe_safety_with_schema};

/// Compile a structural SQL AST coverage probe for `ast` under `schema`.
pub fn compile_coverage_probe(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<CoverageProbe, ProbeSkipReason> {
    compile_coverage_probe_inner(ast, schema)
}

/// Compile a structural SQL AST coverage probe, substituting any bound prepared-query slots first.
pub fn compile_coverage_probe_with_slots(
    ast: &QueryAst,
    schema: &SchemaNullability,
    slots: &HashMap<String, Value>,
) -> Result<CoverageProbe, ProbeSkipReason> {
    if slots.is_empty() {
        return compile_coverage_probe_inner(ast, schema);
    }
    let resolved = substitute_slots_in_ast(ast, slots);
    compile_coverage_probe_inner(&resolved, schema)
}

fn compile_coverage_probe_inner(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<CoverageProbe, ProbeSkipReason> {
    check_probe_safety_with_schema(ast, schema)?;

    let timing = probe_timing_for(ast);
    let has_row_lock = ast_has_row_lock(ast);
    let mut catalog = BranchCatalog::default();
    let mut plan = ProbePlan::default();
    let static_attempted_rows = collect_ast_probe(ast, schema, &mut catalog, &mut plan);
    let needs_attempted_count = plan.attempted_count_source.is_some();

    let (probe_query, sql_branch_indices) = match emit_probe_plan(&plan) {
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
        QueryAst::Truncate(_) => None,
    }
}

fn probe_timing_for(ast: &QueryAst) -> ProbeTiming {
    match ast {
        QueryAst::Select(_) | QueryAst::SetOp(_) => ProbeTiming::ReadOnly,
        QueryAst::With(w) => probe_timing_for(&w.main),
        QueryAst::Insert(_)
        | QueryAst::InsertMany(_)
        | QueryAst::InsertFromSelect(_)
        | QueryAst::Update(_)
        | QueryAst::Delete(_)
        | QueryAst::Merge(_)
        | QueryAst::Truncate(_) => ProbeTiming::BeforeMain,
    }
}

fn ast_has_row_lock(ast: &QueryAst) -> bool {
    struct RowLockFinder;
    impl crate::visit::AstVisitor for RowLockFinder {
        type Break = ();
        fn visit_query(&mut self, ast: &QueryAst) -> crate::visit::WalkAction {
            match ast {
                QueryAst::Select(_) | QueryAst::SetOp(_) | QueryAst::With(_) => {
                    crate::visit::WalkAction::Continue
                }
                _ => crate::visit::WalkAction::Skip,
            }
        }
        fn visit_select(&mut self, s: &SelectStmt) -> crate::visit::WalkAction {
            if s.for_lock.is_some() {
                crate::visit::WalkAction::Break(())
            } else {
                crate::visit::WalkAction::Continue
            }
        }
        fn visit_subquery(&mut self, _sub: &SelectStmt) -> crate::visit::WalkAction {
            crate::visit::WalkAction::Continue
        }
    }
    crate::visit::walk_query(ast, &mut RowLockFinder).is_break()
}

/// Merge SQL probe booleans and optional `CommandComplete` `rows_affected` into final per-branch hit flags.
///
/// When `rows_affected` is `None` (e.g. a `BeforeMain` probe succeeded before the main DML raised an
/// error), SQL probe hits are preserved and `result_derived` rules are skipped.
pub fn finalize_probe_hits(
    probe: &CoverageProbe,
    sql_hits: &[bool],
    rows_affected: Option<u64>,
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
    let Some(rows_affected) = rows_affected else {
        return hits;
    };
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
