//! Branch extractors, 2-valued short-circuit guard builder, and AST slot/EXCLUDED substitution.

mod correlation;
mod exprs;
mod func_branches;
mod predicates;
mod rewrite;
mod writer;

pub(crate) use correlation::is_ast_correlated;
pub(crate) use exprs::{extract_agg_inner_branches, extract_expr_branches};
pub(crate) use func_branches::expr_contains_aggregate_in_schema;
pub use func_branches::{expr_contains_aggregate, expr_contains_window};
pub(crate) use predicates::{extract_clause_branches, extract_pred_tree, is_compound_logic};
pub use rewrite::map_expr_leaves;
pub(crate) use rewrite::{
    expr_has_origin, rewrite_excluded_in_expr, rewrite_probe_bool_post_image,
    strip_annotated_origin, strip_correlation_guards, substitute_slots_in_ast,
};
pub(crate) use writer::{render_expr_fragment, write_probe_bool};

use pgdorm_ir::{PgType, Value};

use crate::ast::{Expr, SelectStmt};
use crate::compose::QueryAst;
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::types::{ResultDerivedRule, SqlBranchKind, SqlBranchSpec};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ArrayCheckKind {
    Empty,
    HasNull,
    NonEmptyNoNull,
}

/// Structured 2-valued boolean probe expression emitted inside `count(*) FILTER (WHERE ...) > 0`.
#[derive(Debug, Clone, PartialEq)]
pub(crate) enum ProbeBool {
    True,
    IsTrue(Expr),
    IsFalse(Expr),
    IsNotTrue(Expr),
    IsNotFalse(Expr),
    IsNull(Expr),
    IsNotNull(Expr),
    ColNotNull(Option<String>, String),
    ColNull(Option<String>, String),
    EqIsTrue(Expr, Expr),
    EqIsNotTrue(Expr, Expr),
    And(Vec<ProbeBool>),
    Or(Vec<ProbeBool>),
    Not(Box<ProbeBool>),
    Guarded {
        guards: Vec<ProbeBool>,
        check: Box<ProbeBool>,
    },
    ExistsAst(Box<QueryAst>),
    LtInt8Count {
        ast: Box<QueryAst>,
        limit: i64,
    },
    CountGt {
        left: Box<QueryAst>,
        right: Box<QueryAst>,
    },
    ArrayCheck {
        elem_type: PgType,
        values: Vec<Value>,
        slot_name: Option<String>,
        check: ArrayCheckKind,
    },
    /// Reference to a per-stage deduplicated subquery lateral (`_cov_sq<k>._v`).
    SqRef(usize),
}

impl ProbeBool {
    pub(crate) fn guarded(guards: &[ProbeBool], check: ProbeBool) -> Self {
        if guards.is_empty() {
            check
        } else {
            Self::Guarded {
                guards: guards.to_vec(),
                check: Box::new(check),
            }
        }
    }
}

/// Correlated subquery discovered inside a stage expression, paired with its outer short-circuit guards.
#[derive(Debug, Clone)]
pub(crate) struct CorrelatedSubquery {
    pub(crate) ast: QueryAst,
    pub(crate) guards: Vec<ProbeBool>,
}

/// Per-stage accumulated probe booleans, reachability gates, and deferred subqueries.
#[derive(Default)]
pub(crate) struct StageProbes {
    pub(crate) probes: Vec<(usize, ProbeBool)>,
    pub(crate) gates: Vec<ProbeBool>,
    pub(crate) subqueries: Vec<(SelectStmt, Option<usize>)>,
    pub(crate) correlated: Vec<CorrelatedSubquery>,
}

impl StageProbes {
    pub(crate) fn is_empty(&self) -> bool {
        self.probes.is_empty() && self.gates.is_empty() && self.correlated.is_empty()
    }
}

/// Shared catalog accumulating static branch specs and result-derived rules across all stages.
#[derive(Default)]
pub(crate) struct BranchCatalog {
    pub(crate) branches: Vec<SqlBranchSpec>,
    pub(crate) result_derived: Vec<ResultDerivedRule>,
    next_decision: u32,
    pub(crate) active_origin: Option<String>,
    pub(crate) active_rollup_key: Option<String>,
}

impl BranchCatalog {
    pub(crate) fn next_decision_id(&mut self) -> u32 {
        let id = self.next_decision;
        self.next_decision += 1;
        id
    }

    pub(crate) fn with_provenance<R>(
        &mut self,
        origin: Option<String>,
        rollup_key: Option<String>,
        f: impl FnOnce(&mut Self) -> R,
    ) -> R {
        let prev_origin = std::mem::replace(&mut self.active_origin, origin);
        let prev_rollup = std::mem::replace(&mut self.active_rollup_key, rollup_key);
        let out = f(self);
        self.active_origin = prev_origin;
        self.active_rollup_key = prev_rollup;
        out
    }

    pub(crate) fn push_sql(
        &mut self,
        probes: &mut Vec<(usize, ProbeBool)>,
        meta: (u32, SqlBranchKind),
        outcome: impl Into<String>,
        sql_fragment: impl Into<String>,
        description: impl Into<String>,
        probe: ProbeBool,
    ) -> usize {
        let (decision_id, kind) = meta;
        let index = self.branches.len();
        let outcome = outcome.into();
        let branch_id = format!("b{index}:{}:{outcome}", kind.as_str());
        self.branches.push(SqlBranchSpec {
            index,
            decision_id,
            branch_id,
            kind,
            outcome,
            sql_fragment: sql_fragment.into(),
            description: description.into(),
            origin: self.active_origin.clone(),
            rollup_key: self.active_rollup_key.clone(),
        });
        probes.push((index, probe));
        index
    }

    pub(crate) fn push_result_derived(
        &mut self,
        meta: (u32, SqlBranchKind),
        outcome: impl Into<String>,
        sql_fragment: impl Into<String>,
        description: impl Into<String>,
        make_rule: impl FnOnce(usize) -> ResultDerivedRule,
    ) -> usize {
        let (decision_id, kind) = meta;
        let index = self.branches.len();
        let outcome = outcome.into();
        let branch_id = format!("b{index}:{}:{outcome}", kind.as_str());
        self.branches.push(SqlBranchSpec {
            index,
            decision_id,
            branch_id,
            kind,
            outcome,
            sql_fragment: sql_fragment.into(),
            description: description.into(),
            origin: self.active_origin.clone(),
            rollup_key: self.active_rollup_key.clone(),
        });
        self.result_derived.push(make_rule(index));
        index
    }
}

/// Bundled extraction context keeping extractor signatures compact (`<= 4` params).
pub(crate) struct ExtractCtx<'a, 'b> {
    pub(crate) env: &'a NullabilityEnv<'b>,
    pub(crate) qualify: bool,
    pub(crate) skip_agg_internals: bool,
    pub(crate) catalog: &'a mut BranchCatalog,
    pub(crate) stage: &'a mut StageProbes,
}

impl ExtractCtx<'_, '_> {
    pub(crate) fn with_provenance(
        &mut self,
        origin: Option<String>,
        rollup_key: Option<String>,
        f: impl FnOnce(&mut Self),
    ) {
        let prev_origin = std::mem::replace(&mut self.catalog.active_origin, origin);
        let prev_rollup = std::mem::replace(&mut self.catalog.active_rollup_key, rollup_key);
        f(self);
        self.catalog.active_origin = prev_origin;
        self.catalog.active_rollup_key = prev_rollup;
    }
}
