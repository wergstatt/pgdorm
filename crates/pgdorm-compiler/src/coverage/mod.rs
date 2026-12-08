//! Structural SQL AST branch coverage compiler (`compile_coverage_probe` & `finalize_probe_hits`).

pub mod extract;
pub mod nullability;
pub mod probe_dml;
pub mod probe_select;
pub mod types;
pub mod volatility;

use std::collections::HashMap;

use pgdorm_ir::Value;

use crate::compose::QueryAst;
use crate::coverage::extract::{substitute_slots_in_ast, BranchCatalog};
use crate::coverage::probe_dml::{
    collect_delete_probe, collect_insert_from_select_probe, collect_insert_many_probe,
    collect_insert_probe, collect_merge_probe, collect_update_probe,
};
use crate::coverage::probe_select::{
    collect_lateral_jsonb_probe, collect_select_probe, collect_set_op_probe, collect_with_probe,
    emit_probe_plan, ProbePlan,
};
pub use crate::coverage::types::{
    CoverageProbe, ProbeSkipReason, ProbeTiming, ResultDerivedRule, SchemaNullability,
    SqlBranchKind, SqlBranchSpec,
};
pub use crate::coverage::volatility::check_probe_safety;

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
    check_probe_safety(ast, schema)?;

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
    match ast {
        QueryAst::Select(s) => {
            collect_select_probe(s, schema, catalog, plan);
            None
        }
        QueryAst::SetOp(s) => {
            collect_set_op_probe(s, schema, catalog, plan);
            None
        }
        QueryAst::With(s) => {
            collect_with_probe(s, schema, catalog, plan);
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
        QueryAst::Select(s) => s.for_lock.is_some(),
        QueryAst::SetOp(s) => ast_has_row_lock(&s.left) || ast_has_row_lock(&s.right),
        QueryAst::With(w) => {
            ast_has_row_lock(&w.main)
                || w.ctes.iter().any(|c| {
                    ast_has_row_lock(&c.base)
                        || c.recursive_step
                            .as_ref()
                            .is_some_and(|(_, st)| ast_has_row_lock(st))
                })
        }
        _ => false,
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
        }
    }
    hits
}
