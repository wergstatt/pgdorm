//! 6-stage `SELECT`, `SetOp`, and `WITH [RECURSIVE]` coverage probe emitters.

mod dedup_subqueries;
#[cfg(test)]
mod dedup_tests;
mod emit_laterals;
mod emit_plan;
mod emit_stages;
mod joins;
mod lateral;
mod select_clauses;
mod select_collect;
mod set_ops_with;

pub(crate) use emit_plan::emit_probe_plan;
pub(crate) use select_collect::{collect_select_probe, collect_select_probe_with_outer};
pub(crate) use set_ops_with::{
    collect_set_op_probe_with_outer, collect_with_probe_with_outer, strip_locks_in_ast,
};

use crate::ast::{Expr, SelectStmt};
use crate::compose::{CteDef, QueryAst};
use crate::coverage::extract::{BranchCatalog, CorrelatedSubquery, ProbeBool};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::types::SchemaNullability;

/// Compiled correlated subquery probe executed via `LEFT JOIN LATERAL (...) AS _cov_latN ON (...)`.
pub(crate) struct CorrelatedLateral {
    pub(crate) guards: Vec<ProbeBool>,
    pub(crate) plan: ProbePlan,
    pub(crate) branch_indices: Vec<usize>,
}

/// One executable SQL probe unit emitting a 1-row `bool[]` array.
pub(crate) enum ProbeStage {
    FlatSelect {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        laterals: Vec<CorrelatedLateral>,
        qualify: bool,
        wrap_base: bool,
        wrapped_joins: Vec<bool>,
    },
    GroupedSelect {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        laterals: Vec<CorrelatedLateral>,
        qualify: bool,
        ungrouped_agg: bool,
    },
    WindowQualify {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        laterals: Vec<CorrelatedLateral>,
        qualify: bool,
        ungrouped_agg: bool,
    },
    BoundedProj {
        stmt: SelectStmt,
        probes: Vec<(usize, ProbeBool)>,
        laterals: Vec<CorrelatedLateral>,
        qualify: bool,
        ungrouped_agg: bool,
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
        laterals: Vec<CorrelatedLateral>,
        qualify: bool,
    },
    DmlCustomCtes {
        ctes: Vec<CustomCte>,
        from_sql: CustomFrom,
        probes: Vec<(usize, ProbeBool)>,
        laterals: Vec<CorrelatedLateral>,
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
        include_marker: bool,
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
        on_never: bool,
        target_filter: Option<Expr>,
        nnd_cte: Option<String>,
        full_outer: bool,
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

    pub(crate) fn laterals_slice(&self) -> &[CorrelatedLateral] {
        match self {
            Self::FlatSelect { laterals, .. }
            | Self::GroupedSelect { laterals, .. }
            | Self::WindowQualify { laterals, .. }
            | Self::BoundedProj { laterals, .. }
            | Self::DmlFilter { laterals, .. }
            | Self::DmlCustomCtes { laterals, .. } => laterals,
            Self::DirectBools { .. } => &[],
        }
    }

    pub(crate) fn probe_indices(&self) -> Vec<usize> {
        let mut out: Vec<usize> = self.probe_slice().iter().map(|(idx, _)| *idx).collect();
        for lat in self.laterals_slice() {
            out.extend_from_slice(&lat.branch_indices);
        }
        out
    }

    pub(crate) fn probe_count(&self) -> usize {
        self.probe_slice().len()
            + self
                .laterals_slice()
                .iter()
                .map(|l| l.branch_indices.len())
                .sum::<usize>()
    }

    pub(crate) fn has_custom_ctes(&self) -> bool {
        matches!(self, Self::DmlCustomCtes { ctes, .. } if !ctes.is_empty())
    }
}

/// Compile correlated subqueries discovered in a stage into `LEFT JOIN LATERAL` probe plans.
pub(crate) fn compile_correlated_laterals(
    correlated: Vec<CorrelatedSubquery>,
    outer_env: &NullabilityEnv<'_>,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Vec<CorrelatedLateral> {
    let mut out = Vec::new();
    for corr in correlated {
        let mut sub_plan = ProbePlan {
            active_ctes: plan.active_ctes.clone(),
            ..ProbePlan::default()
        };
        crate::coverage::collect_ast_probe_with_outer(
            &corr.ast,
            Some(outer_env),
            schema,
            catalog,
            &mut sub_plan,
        );
        let mut branch_indices = Vec::new();
        for ps in &sub_plan.stages {
            branch_indices.extend(ps.stage.probe_indices());
        }
        if !branch_indices.is_empty() {
            out.push(CorrelatedLateral {
                guards: corr.guards,
                plan: sub_plan,
                branch_indices,
            });
        }
    }
    out
}
