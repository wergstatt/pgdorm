//! Branch extractors, 2-valued short-circuit guard builder, and AST slot/EXCLUDED substitution.

use std::collections::{HashMap, HashSet};

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    BinOp, Expr, ExprOrigin, FromSource, FuncExpr, GroupByItem, InsertValue, JoinCondition,
    OrderBy, SelectItem, SelectStmt,
};
use crate::compose::{write_query_ast, QueryAst};
use crate::coverage::builtins::{lookup_builtin, BuiltinKind};
use crate::coverage::nullability::{expr_can_be_null, NullabilityEnv};
use crate::coverage::types::{ResultDerivedRule, SchemaNullability, SqlBranchKind, SqlBranchSpec};
use crate::ddl::quote_ident;
use crate::writer::SqlWriter;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ArrayCheckKind {
    Empty,
    HasNull,
    NonEmptyNoNull,
}

/// Structured 2-valued boolean probe expression emitted inside `count(*) FILTER (WHERE ...) > 0`.
#[derive(Debug, Clone)]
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

/// Emit a 2-valued `ProbeBool` into `SqlWriter` with nested short-circuit `CASE WHEN ... ELSE false END`.
pub(crate) fn write_probe_bool(w: &mut SqlWriter, pb: &ProbeBool, qualify: bool) {
    match pb {
        ProbeBool::True => w.push_str("true"),
        ProbeBool::IsTrue(e) => write_is_pred(w, e, " IS TRUE", qualify),
        ProbeBool::IsFalse(e) => write_is_pred(w, e, " IS FALSE", qualify),
        ProbeBool::IsNotTrue(e) => write_is_pred(w, e, " IS NOT TRUE", qualify),
        ProbeBool::IsNotFalse(e) => write_is_pred(w, e, " IS NOT FALSE", qualify),
        ProbeBool::IsNull(e) => write_null_pred(w, e, " IS NULL", qualify),
        ProbeBool::IsNotNull(e) => write_null_pred(w, e, " IS NOT NULL", qualify),
        ProbeBool::ColNotNull(tbl, col) => {
            write_col_null_check(w, tbl.as_deref(), col, " IS NOT NULL")
        }
        ProbeBool::ColNull(tbl, col) => write_col_null_check(w, tbl.as_deref(), col, " IS NULL"),
        ProbeBool::EqIsTrue(a, b) => write_eq_pred(w, a, b, " IS TRUE", qualify),
        ProbeBool::EqIsNotTrue(a, b) => write_eq_pred(w, a, b, " IS NOT TRUE", qualify),
        ProbeBool::And(parts) => write_logic_list(w, parts, " AND ", qualify),
        ProbeBool::Or(parts) => write_logic_list(w, parts, " OR ", qualify),
        ProbeBool::Not(inner) => {
            w.push_str("NOT (");
            write_probe_bool(w, inner, qualify);
            w.push_str(")");
        }
        ProbeBool::Guarded { guards, check } => write_guarded(w, guards, check, qualify),
        ProbeBool::ExistsAst(ast) => {
            w.push_str("EXISTS ");
            w.with_indented_parens(|w| write_query_ast(w, ast));
        }
        ProbeBool::LtInt8Count { ast, limit } => {
            w.push_str("((SELECT count(*) FROM (SELECT 1 FROM ");
            w.with_indented_parens(|w| write_query_ast(w, ast));
            w.push_str(" AS _cov_l LIMIT ");
            w.push_param(Value::Int8(*limit), pgdorm_ir::PgType::Int8);
            w.push_str(") AS _cov_lc) < ");
            w.push_param(Value::Int8(*limit), pgdorm_ir::PgType::Int8);
            w.push_str(")");
        }
        ProbeBool::CountGt { left, right } => {
            w.push_str("((SELECT count(*) FROM ");
            w.with_indented_parens(|w| write_query_ast(w, left));
            w.push_str(" AS _cov_cl) > (SELECT count(*) FROM ");
            w.with_indented_parens(|w| write_query_ast(w, right));
            w.push_str(" AS _cov_cr))");
        }
        ProbeBool::ArrayCheck {
            elem_type,
            values,
            slot_name,
            check,
        } => write_array_check(w, elem_type, values, slot_name.as_deref(), *check),
    }
}

fn write_array_check(
    w: &mut SqlWriter,
    elem_type: &PgType,
    values: &[Value],
    slot_name: Option<&str>,
    check: ArrayCheckKind,
) {
    let bind_arr = |w: &mut SqlWriter| {
        let val = if slot_name.is_some() {
            Value::Null
        } else {
            Value::Array(elem_type.clone(), values.to_vec())
        };
        w.push_array_bind(val, elem_type, slot_name.map(str::to_owned));
    };
    match check {
        ArrayCheckKind::Empty => {
            w.push_str("(cardinality(");
            bind_arr(w);
            w.push_str(") = 0)");
        }
        ArrayCheckKind::HasNull => {
            w.push_str("EXISTS (SELECT 1 FROM unnest(");
            bind_arr(w);
            w.push_str(") AS _cov_e(_v) WHERE _cov_e._v IS NULL)");
        }
        ArrayCheckKind::NonEmptyNoNull => {
            w.push_str("(cardinality(");
            bind_arr(w);
            w.push_str(") > 0 AND NOT EXISTS (SELECT 1 FROM unnest(");
            bind_arr(w);
            w.push_str(") AS _cov_e(_v) WHERE _cov_e._v IS NULL))");
        }
    }
}

fn write_is_pred(w: &mut SqlWriter, expr: &Expr, suffix: &str, qualify: bool) {
    w.push_str("(");
    w.write_expr(expr, 0, qualify);
    w.push_str(")");
    w.push_str(suffix);
}

fn write_null_pred(w: &mut SqlWriter, expr: &Expr, suffix: &str, qualify: bool) {
    w.push_str("(");
    match expr {
        Expr::Param { value, pg_type } if pg_type.pg_oid() == 0 => {
            w.push_param(value.clone(), PgType::Text);
        }
        Expr::ParamSlot { name, pg_type } if pg_type.pg_oid() == 0 => {
            w.push_param_slot(name.clone(), PgType::Text);
        }
        _ => w.write_expr(expr, 0, qualify),
    }
    w.push_str(")");
    w.push_str(suffix);
}

fn write_col_null_check(w: &mut SqlWriter, tbl: Option<&str>, col: &str, suffix: &str) {
    if let Some(t) = tbl {
        w.push_str(&quote_ident(t));
        w.push_str(".");
    }
    w.push_str(&quote_ident(col));
    w.push_str(suffix);
}

fn write_eq_pred(w: &mut SqlWriter, a: &Expr, b: &Expr, suffix: &str, qualify: bool) {
    w.push_str("((");
    let b_oid0 = matches!(
        b,
        Expr::Param { pg_type, .. } | Expr::ParamSlot { pg_type, .. } if pg_type.pg_oid() == 0
    );
    match a {
        Expr::Param { value, pg_type } if b_oid0 && pg_type.pg_oid() == 0 => {
            if matches!(pg_type, PgType::Unknown) {
                w.push_param(value.clone(), PgType::Text);
            } else {
                w.push_str("cast(");
                w.push_param(value.clone(), PgType::Text);
                w.push_str(" AS ");
                w.push_str(&pg_type.sql_name());
                w.push_str(")");
            }
        }
        Expr::ParamSlot { name, pg_type } if b_oid0 && pg_type.pg_oid() == 0 => {
            if matches!(pg_type, PgType::Unknown) {
                w.push_param_slot(name.clone(), PgType::Text);
            } else {
                w.push_str("cast(");
                w.push_param_slot(name.clone(), PgType::Text);
                w.push_str(" AS ");
                w.push_str(&pg_type.sql_name());
                w.push_str(")");
            }
        }
        _ => w.write_expr(a, 0, qualify),
    }
    w.push_str(") = (");
    w.write_expr(b, 0, qualify);
    w.push_str("))");
    w.push_str(suffix);
}

fn write_logic_list(w: &mut SqlWriter, parts: &[ProbeBool], op: &str, qualify: bool) {
    w.push_str("(");
    w.write_sep(parts, op, |w, p| write_probe_bool(w, p, qualify));
    w.push_str(")");
}

fn write_guarded(w: &mut SqlWriter, guards: &[ProbeBool], check: &ProbeBool, qualify: bool) {
    if let Some((first, rest)) = guards.split_first() {
        w.push_str("CASE WHEN ");
        write_probe_bool(w, first, qualify);
        w.push_str(" THEN ");
        write_guarded(w, rest, check, qualify);
        w.push_str(" ELSE false END");
    } else {
        write_probe_bool(w, check, qualify);
    }
}

/// Render a deterministic, value-invariant SQL fragment (`$1`, `$2`, ...) for branch metadata.
pub(crate) fn render_expr_fragment(expr: &Expr, qualify: bool) -> String {
    let mut w = SqlWriter::new(None);
    w.write_expr(expr, 0, qualify);
    w.sql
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

/// Split top-level `AND`-chained `SemiJoinCorrelation` expressions into `ProbeBool` guards,
/// returning any remaining non-correlation predicate expression.
pub(crate) fn strip_correlation_guards(expr: &Expr) -> (Vec<ProbeBool>, Option<Expr>) {
    let mut guards = Vec::new();
    let rem = split_correlation_inner(expr, &mut guards);
    (guards, rem)
}

fn split_correlation_inner(expr: &Expr, guards: &mut Vec<ProbeBool>) -> Option<Expr> {
    match expr {
        Expr::Annotated {
            expr: inner,
            origin: ExprOrigin::SemiJoinCorrelation,
        } => {
            guards.push(ProbeBool::IsTrue((**inner).clone()));
            None
        }
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => {
            let l = split_correlation_inner(left, guards);
            let r = split_correlation_inner(right, guards);
            match (l, r) {
                (None, None) => None,
                (Some(e), None) | (None, Some(e)) => Some(e),
                (Some(l_expr), Some(r_expr)) => Some(Expr::Binary {
                    left: Box::new(l_expr),
                    op: BinOp::And,
                    right: Box::new(r_expr),
                }),
            }
        }
        other => Some(other.clone()),
    }
}

/// Remove top-level `AND`-chained `Expr::Annotated` nodes whose origin matches `drop_pred`.
pub(crate) fn strip_annotated_origin(
    expr: &Expr,
    drop_pred: &impl Fn(&ExprOrigin) -> bool,
) -> Option<Expr> {
    match expr {
        Expr::Annotated { origin, .. } if drop_pred(origin) => None,
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => {
            let l = strip_annotated_origin(left, drop_pred);
            let r = strip_annotated_origin(right, drop_pred);
            match (l, r) {
                (None, None) => None,
                (Some(e), None) | (None, Some(e)) => Some(e),
                (Some(l_expr), Some(r_expr)) => Some(Expr::Binary {
                    left: Box::new(l_expr),
                    op: BinOp::And,
                    right: Box::new(r_expr),
                }),
            }
        }
        other => Some(other.clone()),
    }
}

/// Check whether a top-level `AND`-tree contains an `Expr::Annotated` node matching `pred`.
pub(crate) fn expr_has_origin(expr: &Expr, pred: &impl Fn(&ExprOrigin) -> bool) -> bool {
    match expr {
        Expr::Annotated {
            expr: inner,
            origin,
        } => pred(origin) || expr_has_origin(inner, pred),
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => expr_has_origin(left, pred) || expr_has_origin(right, pred),
        _ => false,
    }
}

/// Extract branches for a top-level boolean clause (`WHERE`, `HAVING`, `QUALIFY`, `FILTER`).
///
/// Compound `AND`/`OR` clauses emit a `*Clause` (`kept` / `filtered_out`) plus short-circuit-guarded
/// atomic `*Predicate` branches. Single-atom clauses omit `*Clause` to avoid 2x counting.
pub(crate) fn extract_clause_branches(
    expr: &Expr,
    kinds: (SqlBranchKind, SqlBranchKind),
    outer_guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let (corr_guards, Some(rem)) = strip_correlation_guards(expr) else {
        return;
    };
    let eff_guards: Vec<ProbeBool> = outer_guards.iter().cloned().chain(corr_guards).collect();
    if let Expr::Annotated {
        expr: inner,
        origin: origin @ ExprOrigin::TableFilter { .. },
    } = &rem
    {
        ctx.with_provenance(
            Some(origin.as_str().to_owned()),
            origin.rollup_key(),
            |ctx| extract_clause_branches(inner, kinds, &eff_guards, ctx),
        );
        return;
    }
    let (clause_kind, pred_kind) = kinds;
    if is_compound_logic(&rem) {
        let decision_id = ctx.catalog.next_decision_id();
        let frag = render_expr_fragment(&rem, ctx.qualify);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, clause_kind),
            "kept",
            frag.clone(),
            format!("{} evaluates true (row kept)", clause_kind.as_str()),
            ProbeBool::guarded(&eff_guards, ProbeBool::IsTrue(rem.clone())),
        );
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, clause_kind),
            "filtered_out",
            frag,
            format!(
                "{} evaluates false/unknown (row filtered out)",
                clause_kind.as_str()
            ),
            ProbeBool::guarded(&eff_guards, ProbeBool::IsNotTrue(rem.clone())),
        );
    }
    extract_pred_tree(&rem, pred_kind, &eff_guards, ctx);
}

pub(crate) fn is_compound_logic(expr: &Expr) -> bool {
    match expr {
        Expr::Binary {
            op: BinOp::And | BinOp::Or,
            ..
        } => true,
        Expr::Not(inner) => is_compound_logic(inner),
        Expr::Annotated {
            expr: inner,
            origin: ExprOrigin::TableFilter { .. },
        } => is_compound_logic(inner),
        Expr::Annotated { .. } => false,
        _ => false,
    }
}

pub(crate) fn extract_pred_tree(
    expr: &Expr,
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    if ctx.env.is_group_by_expr(expr) {
        extract_atomic_pred(expr, pred_kind, guards, ctx);
        return;
    }
    match expr {
        Expr::Annotated {
            expr: inner,
            origin,
        } => extract_annotated_pred(inner, origin, pred_kind, guards, ctx),
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => {
            extract_pred_tree(left, pred_kind, guards, ctx);
            let mut right_guards = guards.to_vec();
            right_guards.push(ProbeBool::IsNotFalse((**left).clone()));
            extract_pred_tree(right, pred_kind, &right_guards, ctx);
        }
        Expr::Binary {
            left,
            op: BinOp::Or,
            right,
        } => {
            extract_pred_tree(left, pred_kind, guards, ctx);
            let mut right_guards = guards.to_vec();
            right_guards.push(ProbeBool::IsNotTrue((**left).clone()));
            extract_pred_tree(right, pred_kind, &right_guards, ctx);
        }
        Expr::Not(inner) if is_compound_logic(inner) => {
            extract_pred_tree(inner, pred_kind, guards, ctx);
        }
        Expr::Between {
            expr: val,
            low,
            high,
            ..
        } => {
            extract_between_branches(expr, (val, low, high), pred_kind, guards, ctx);
        }
        atom => extract_atomic_pred(atom, pred_kind, guards, ctx),
    }
}

fn extract_annotated_pred(
    inner: &Expr,
    origin: &ExprOrigin,
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match origin {
        ExprOrigin::TableFilter { .. } => {
            ctx.with_provenance(
                Some(origin.as_str().to_owned()),
                origin.rollup_key(),
                |ctx| extract_pred_tree(inner, pred_kind, guards, ctx),
            );
        }
        ExprOrigin::SeekCursor => {
            ctx.with_provenance(Some("seek_cursor".to_owned()), None, |ctx| {
                let decision_id = ctx.catalog.next_decision_id();
                let frag = render_expr_fragment(inner, ctx.qualify);
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::SeekCursor),
                    "kept",
                    frag.clone(),
                    format!("seek cursor `{frag}` kept row"),
                    ProbeBool::guarded(guards, ProbeBool::IsTrue(inner.clone())),
                );
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::SeekCursor),
                    "filtered_out",
                    frag,
                    "seek cursor filtered out row".to_owned(),
                    ProbeBool::guarded(guards, ProbeBool::IsNotTrue(inner.clone())),
                );
            });
        }
        ExprOrigin::SemiJoinCorrelation => {}
        ExprOrigin::OptimisticLock => {
            ctx.with_provenance(Some("optimistic_lock".to_owned()), None, |ctx| {
                let decision_id = ctx.catalog.next_decision_id();
                let frag = render_expr_fragment(inner, ctx.qualify);
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::OptimisticLock),
                    "matched",
                    frag.clone(),
                    format!("optimistic lock `{frag}` matched"),
                    ProbeBool::guarded(guards, ProbeBool::IsTrue(inner.clone())),
                );
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, SqlBranchKind::OptimisticLock),
                    "conflict",
                    frag,
                    "optimistic lock conflict".to_owned(),
                    ProbeBool::guarded(guards, ProbeBool::IsNotTrue(inner.clone())),
                );
            });
        }
        ExprOrigin::ShortcutPkMatch => {
            ctx.with_provenance(Some("shortcut_pk_match".to_owned()), None, |ctx| {
                let decision_id = ctx.catalog.next_decision_id();
                let frag = render_expr_fragment(inner, ctx.qualify);
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, pred_kind),
                    "true",
                    frag.clone(),
                    format!("predicate `{frag}` is TRUE"),
                    ProbeBool::guarded(guards, ProbeBool::IsTrue(inner.clone())),
                );
                ctx.catalog.push_sql(
                    &mut ctx.stage.probes,
                    (decision_id, pred_kind),
                    "false",
                    frag.clone(),
                    format!("predicate `{frag}` is FALSE"),
                    ProbeBool::guarded(guards, ProbeBool::IsFalse(inner.clone())),
                );
            });
        }
    }
}

fn extract_atomic_pred(
    atom: &Expr,
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let frag = render_expr_fragment(atom, ctx.qualify);
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "true",
        frag.clone(),
        format!("predicate `{frag}` is TRUE"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(atom.clone())),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "false",
        frag.clone(),
        format!("predicate `{frag}` is FALSE"),
        ProbeBool::guarded(guards, ProbeBool::IsFalse(atom.clone())),
    );
    if expr_can_be_null(atom, ctx.env) {
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, pred_kind),
            "unknown",
            frag.clone(),
            format!("predicate `{frag}` is UNKNOWN (NULL)"),
            ProbeBool::guarded(guards, ProbeBool::IsNull(atom.clone())),
        );
    }
    extract_expr_branches(atom, guards, ctx);
}

fn extract_between_branches(
    between_expr: &Expr,
    bounds: (&Expr, &Expr, &Expr),
    pred_kind: SqlBranchKind,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let (val, low, high) = bounds;
    let decision_id = ctx.catalog.next_decision_id();
    let frag = render_expr_fragment(between_expr, ctx.qualify);
    let in_range = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(val.clone()),
            op: BinOp::Ge,
            right: Box::new(low.clone()),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(val.clone()),
            op: BinOp::Le,
            right: Box::new(high.clone()),
        }),
    };
    let below_low = Expr::Binary {
        left: Box::new(val.clone()),
        op: BinOp::Lt,
        right: Box::new(low.clone()),
    };
    let above_high = Expr::Binary {
        left: Box::new(val.clone()),
        op: BinOp::Gt,
        right: Box::new(high.clone()),
    };
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "in_range",
        frag.clone(),
        format!("predicate `{frag}` is in range (low <= x <= high)"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(in_range)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "below_low",
        frag.clone(),
        format!("predicate `{frag}` is below lower bound (x < low)"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(below_low)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, pred_kind),
        "above_high",
        frag.clone(),
        format!("predicate `{frag}` is above upper bound (x > high)"),
        ProbeBool::guarded(guards, ProbeBool::IsTrue(above_high)),
    );
    if expr_can_be_null(between_expr, ctx.env) {
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, pred_kind),
            "unknown",
            frag.clone(),
            format!("predicate `{frag}` is UNKNOWN (NULL)"),
            ProbeBool::guarded(guards, ProbeBool::IsNull(between_expr.clone())),
        );
    }
    extract_expr_branches(between_expr, guards, ctx);
}

/// Extract `CASE`, `COALESCE`, `NULLIF`, `FILTER (WHERE ...)`, and uncorrelated subquery branches.
pub(crate) fn extract_expr_branches(
    expr: &Expr,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    if ctx.env.is_group_by_expr(expr) {
        return;
    }
    match expr {
        Expr::Case { whens, else_expr } => {
            extract_case_branches(whens, else_expr.as_deref(), guards, ctx);
        }
        Expr::Func(f) => extract_func_branches(f, guards, ctx),
        Expr::Binary { left, op, right } => {
            extract_expr_branches(left, guards, ctx);
            match op {
                BinOp::And => {
                    let mut right_guards = guards.to_vec();
                    right_guards.push(ProbeBool::IsNotFalse((**left).clone()));
                    extract_expr_branches(right, &right_guards, ctx);
                }
                BinOp::Or => {
                    let mut right_guards = guards.to_vec();
                    right_guards.push(ProbeBool::IsNotTrue((**left).clone()));
                    extract_expr_branches(right, &right_guards, ctx);
                }
                _ => extract_expr_branches(right, guards, ctx),
            }
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            extract_expr_branches(expr, guards, ctx);
            extract_expr_branches(low, guards, ctx);
            extract_expr_branches(high, guards, ctx);
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            extract_expr_branches(expr, guards, ctx);
            extract_expr_branches(pattern, guards, ctx);
            extract_expr_branches(escape, guards, ctx);
        }
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            record_subquery_expr(subquery, guards, ctx);
        }
        Expr::InSubquery { expr, subquery, .. } => {
            extract_expr_branches(expr, guards, ctx);
            record_subquery_expr(subquery, guards, ctx);
        }
        Expr::AtTimeZone { expr, tz } => {
            extract_expr_branches(expr, guards, ctx);
            extract_expr_branches(tz, guards, ctx);
        }
        Expr::InList { .. } | Expr::EqAny { .. } | Expr::NeAll { .. } | Expr::EqAnySlot { .. } => {
            extract_array_or_in_list_branches(expr, guards, ctx)
        }
        Expr::IsBool { expr, .. }
        | Expr::Collate { expr, .. }
        | Expr::IsNull(expr)
        | Expr::IsNotNull(expr)
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. } => extract_expr_branches(expr, guards, ctx),
        Expr::Tuple(items) => {
            for item in items {
                extract_expr_branches(item, guards, ctx);
            }
        }
        Expr::Annotated {
            expr: inner,
            origin,
        } => {
            if matches!(origin, ExprOrigin::TableFilter { .. }) {
                ctx.with_provenance(
                    Some(origin.as_str().to_owned()),
                    origin.rollup_key(),
                    |ctx| extract_expr_branches(inner, guards, ctx),
                );
            }
        }
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_)
        | Expr::Currval { .. } => {}
    }
}

fn extract_array_or_in_list_branches(
    expr: &Expr,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match expr {
        Expr::InList {
            expr: lhs,
            list,
            negated,
        } => {
            if *negated && ctx.env.schema.strict {
                extract_strict_not_in_branches(expr, list, guards, ctx);
            }
            extract_expr_branches(lhs, guards, ctx);
            for item in list {
                extract_expr_branches(item, guards, ctx);
            }
        }
        Expr::EqAny {
            expr: lhs,
            elem_type,
            values,
        }
        | Expr::NeAll {
            expr: lhs,
            elem_type,
            values,
        } => {
            if ctx.env.schema.strict {
                extract_strict_array_pred_branches(expr, elem_type, values, None, guards, ctx);
            }
            extract_expr_branches(lhs, guards, ctx);
        }
        Expr::EqAnySlot {
            expr: lhs,
            name,
            elem_type,
        } => {
            if ctx.env.schema.strict {
                extract_strict_array_pred_branches(expr, elem_type, &[], Some(name), guards, ctx);
            }
            extract_expr_branches(lhs, guards, ctx);
        }
        _ => {}
    }
}

fn record_subquery_expr(subquery: &SelectStmt, guards: &[ProbeBool], ctx: &mut ExtractCtx<'_, '_>) {
    if is_subquery_correlated(subquery, ctx.env) {
        ctx.stage.correlated.push(CorrelatedSubquery {
            ast: QueryAst::Select(Box::new(subquery.clone())),
            guards: guards.to_vec(),
        });
    } else {
        record_uncorrelated_subquery(subquery, guards, ctx.stage);
    }
}

fn record_uncorrelated_subquery(
    subquery: &SelectStmt,
    guards: &[ProbeBool],
    stage: &mut StageProbes,
) {
    let gate_idx = if guards.is_empty() {
        None
    } else {
        let idx = stage.gates.len();
        let gate = if guards.len() == 1 {
            guards[0].clone()
        } else {
            ProbeBool::guarded(guards, ProbeBool::True)
        };
        stage.gates.push(gate);
        Some(idx)
    };
    stage.subqueries.push((subquery.clone(), gate_idx));
}

/// Extract row-level branches inside aggregate `FILTER` and arguments into a pre-`GROUP BY` stage.
pub(crate) fn extract_agg_inner_branches(
    expr: &Expr,
    where_guard: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    match expr {
        Expr::Func(f) if is_aggregate_func_in_schema(f, Some(ctx.env.schema)) => {
            extract_func_branches(f, where_guard, ctx)
        }
        Expr::Func(f) => {
            for arg in &f.args {
                extract_agg_inner_branches(arg, where_guard, ctx);
            }
            if let Some(win) = &f.over {
                for pe in &win.partition_by {
                    extract_agg_inner_branches(pe, where_guard, ctx);
                }
                for ob in &win.order_by {
                    if let Some(e) = &ob.expr {
                        extract_agg_inner_branches(e, where_guard, ctx);
                    }
                }
            }
        }
        Expr::Binary { left, right, .. } => {
            extract_agg_inner_branches(left, where_guard, ctx);
            extract_agg_inner_branches(right, where_guard, ctx);
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            extract_agg_inner_branches(low, where_guard, ctx);
            extract_agg_inner_branches(high, where_guard, ctx);
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            extract_agg_inner_branches(pattern, where_guard, ctx);
            extract_agg_inner_branches(escape, where_guard, ctx);
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                extract_agg_inner_branches(c, where_guard, ctx);
                extract_agg_inner_branches(r, where_guard, ctx);
            }
            if let Some(el) = else_expr.as_deref() {
                extract_agg_inner_branches(el, where_guard, ctx);
            }
        }
        Expr::AtTimeZone { expr, tz } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            extract_agg_inner_branches(tz, where_guard, ctx);
        }
        Expr::InList { expr, list, .. } => {
            extract_agg_inner_branches(expr, where_guard, ctx);
            for item in list {
                extract_agg_inner_branches(item, where_guard, ctx);
            }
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
        | Expr::Extract { source: expr, .. }
        | Expr::Annotated { expr, .. } => extract_agg_inner_branches(expr, where_guard, ctx),
        Expr::Tuple(items) => {
            for item in items {
                extract_agg_inner_branches(item, where_guard, ctx);
            }
        }
        _ => {}
    }
}

fn extract_case_branches(
    whens: &[(Expr, Expr)],
    else_expr: Option<&Expr>,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let mut fallthrough = guards.to_vec();
    for (i, (cond, res)) in whens.iter().enumerate() {
        let frag = render_expr_fragment(cond, ctx.qualify);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::CaseArm),
            format!("when[{i}]"),
            frag.clone(),
            format!("CASE WHEN[{i}] `{frag}` taken"),
            ProbeBool::guarded(&fallthrough, ProbeBool::IsTrue(cond.clone())),
        );
        if is_compound_logic(cond) || matches!(cond, Expr::Between { .. }) {
            extract_pred_tree(cond, SqlBranchKind::CasePredicate, &fallthrough, ctx);
        } else {
            extract_expr_branches(cond, &fallthrough, ctx);
        }
        let mut res_guards = fallthrough.clone();
        res_guards.push(ProbeBool::IsTrue(cond.clone()));
        extract_expr_branches(res, &res_guards, ctx);
        fallthrough.push(ProbeBool::IsNotTrue(cond.clone()));
    }
    let else_frag = else_expr.map_or_else(
        || "ELSE NULL".to_owned(),
        |el| format!("ELSE {}", render_expr_fragment(el, ctx.qualify)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::CaseArm),
        "else",
        else_frag,
        "CASE ELSE arm taken".to_owned(),
        ProbeBool::guarded(&fallthrough, ProbeBool::True),
    );
    if let Some(el) = else_expr {
        extract_expr_branches(el, &fallthrough, ctx);
    }
}

fn extract_func_branches(func: &FuncExpr, guards: &[ProbeBool], ctx: &mut ExtractCtx<'_, '_>) {
    if ctx.skip_agg_internals && is_aggregate_func_in_schema(func, Some(ctx.env.schema)) {
        return;
    }
    let lower = func.name.as_str().to_ascii_lowercase();
    let base = lower.strip_prefix("pg_catalog.").unwrap_or(&lower);
    if base == "coalesce" && !func.args.is_empty() {
        extract_coalesce_branches(&func.args, guards, ctx);
        return;
    }
    if matches!(base, "greatest" | "least") && !func.args.is_empty() {
        extract_greatest_least_branches(func, base, guards, ctx);
        return;
    }
    if base == "nullif" && func.args.len() == 2 {
        let decision_id = ctx.catalog.next_decision_id();
        let (a, b) = (&func.args[0], &func.args[1]);
        let frag = format!(
            "nullif({}, {})",
            render_expr_fragment(a, ctx.qualify),
            render_expr_fragment(b, ctx.qualify)
        );
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::NullifOutcome),
            "equal",
            frag.clone(),
            format!("`{frag}` arguments equal (returns NULL)"),
            ProbeBool::guarded(guards, ProbeBool::EqIsTrue(a.clone(), b.clone())),
        );
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::NullifOutcome),
            "not_equal",
            frag.clone(),
            format!("`{frag}` arguments distinct (returns first arg)"),
            ProbeBool::guarded(guards, ProbeBool::EqIsNotTrue(a.clone(), b.clone())),
        );
        extract_expr_branches(a, guards, ctx);
        extract_expr_branches(b, guards, ctx);
        return;
    }
    let mut arg_guards = guards.to_vec();
    if let Some(filter_expr) = func.filter.as_deref() {
        extract_clause_branches(
            filter_expr,
            (
                SqlBranchKind::AggFilterClause,
                SqlBranchKind::AggFilterPredicate,
            ),
            guards,
            ctx,
        );
        arg_guards.push(ProbeBool::IsTrue(filter_expr.clone()));
    }
    for arg in &func.args {
        extract_expr_branches(arg, &arg_guards, ctx);
    }
    if let Some(win) = &func.over {
        for pe in &win.partition_by {
            extract_expr_branches(pe, guards, ctx);
        }
        for ob in &win.order_by {
            if let Some(e) = &ob.expr {
                extract_expr_branches(e, guards, ctx);
            }
        }
    }
}

fn extract_coalesce_branches(args: &[Expr], guards: &[ProbeBool], ctx: &mut ExtractCtx<'_, '_>) {
    let decision_id = ctx.catalog.next_decision_id();
    let mut prior_nulls = guards.to_vec();
    let mut all_nullable = true;
    for (i, arg) in args.iter().enumerate() {
        let frag = render_expr_fragment(arg, ctx.qualify);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::CoalesceArg),
            format!("arg[{i}]"),
            frag.clone(),
            format!("coalesce arg[{i}] `{frag}` selected (non-null)"),
            ProbeBool::guarded(&prior_nulls, ProbeBool::IsNotNull(arg.clone())),
        );
        extract_expr_branches(arg, &prior_nulls, ctx);
        if !expr_can_be_null(arg, ctx.env) {
            all_nullable = false;
            break;
        }
        prior_nulls.push(ProbeBool::IsNull(arg.clone()));
    }
    if all_nullable {
        if let Some(last) = args.last() {
            let frag = render_expr_fragment(last, ctx.qualify);
            ctx.catalog.push_sql(
                &mut ctx.stage.probes,
                (decision_id, SqlBranchKind::CoalesceArg),
                "all_null",
                frag,
                "all coalesce arguments evaluated to NULL".to_owned(),
                ProbeBool::guarded(&prior_nulls, ProbeBool::True),
            );
        }
    }
}

fn extract_greatest_least_branches(
    func: &FuncExpr,
    base: &str,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let full_expr = Expr::Func(Box::new(func.clone()));
    let mut all_nullable = true;
    for (i, arg) in func.args.iter().enumerate() {
        let frag = render_expr_fragment(arg, ctx.qualify);
        let probe = ProbeBool::And(vec![
            ProbeBool::IsNotNull(arg.clone()),
            ProbeBool::EqIsTrue(arg.clone(), full_expr.clone()),
        ]);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::GreatestLeastArg),
            format!("arg[{i}]"),
            frag.clone(),
            format!("{base} arg[{i}] `{frag}` selected"),
            ProbeBool::guarded(guards, probe),
        );
        extract_expr_branches(arg, guards, ctx);
        if !expr_can_be_null(arg, ctx.env) {
            all_nullable = false;
        }
    }
    if all_nullable {
        let frag = render_expr_fragment(&full_expr, ctx.qualify);
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::GreatestLeastArg),
            "all_null",
            frag,
            format!("all {base} arguments evaluated to NULL"),
            ProbeBool::guarded(guards, ProbeBool::IsNull(full_expr)),
        );
    }
}

fn extract_strict_array_pred_branches(
    full_expr: &Expr,
    elem_type: &PgType,
    values: &[Value],
    slot_name: Option<&str>,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let frag = render_expr_fragment(full_expr, ctx.qualify);
    let make_check = |check: ArrayCheckKind| ProbeBool::ArrayCheck {
        elem_type: elem_type.clone(),
        values: values.to_vec(),
        slot_name: slot_name.map(str::to_owned),
        check,
    };
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::ArrayPredOutcome),
        "empty_array",
        frag.clone(),
        format!("array predicate `{frag}` bound empty array"),
        ProbeBool::guarded(guards, make_check(ArrayCheckKind::Empty)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::ArrayPredOutcome),
        "has_null",
        frag.clone(),
        format!("array predicate `{frag}` bound array containing NULL"),
        ProbeBool::guarded(guards, make_check(ArrayCheckKind::HasNull)),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::ArrayPredOutcome),
        "non_empty",
        frag.clone(),
        format!("array predicate `{frag}` bound non-empty non-NULL array"),
        ProbeBool::guarded(guards, make_check(ArrayCheckKind::NonEmptyNoNull)),
    );
}

fn extract_strict_not_in_branches(
    full_expr: &Expr,
    list: &[Expr],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let decision_id = ctx.catalog.next_decision_id();
    let frag = render_expr_fragment(full_expr, ctx.qualify);
    if list.is_empty() {
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::ArrayPredOutcome),
            "empty_array",
            frag.clone(),
            format!("`{frag}` has empty list"),
            ProbeBool::guarded(guards, ProbeBool::True),
        );
        ctx.catalog.push_sql(
            &mut ctx.stage.probes,
            (decision_id, SqlBranchKind::ArrayPredOutcome),
            "non_empty",
            frag.clone(),
            format!("`{frag}` has non-empty list"),
            ProbeBool::guarded(guards, ProbeBool::Not(Box::new(ProbeBool::True))),
        );
        return;
    }
    let has_null = ProbeBool::Or(list.iter().map(|e| ProbeBool::IsNull(e.clone())).collect());
    let no_null = ProbeBool::And(
        list.iter()
            .map(|e| ProbeBool::IsNotNull(e.clone()))
            .collect(),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::ArrayPredOutcome),
        "has_null",
        frag.clone(),
        format!("`{frag}` list contains NULL"),
        ProbeBool::guarded(guards, has_null),
    );
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::ArrayPredOutcome),
        "non_empty",
        frag.clone(),
        format!("`{frag}` list has no NULLs"),
        ProbeBool::guarded(guards, no_null),
    );
}

pub(crate) fn is_aggregate_func_in_schema(
    f: &FuncExpr,
    schema: Option<&SchemaNullability>,
) -> bool {
    f.over.is_none()
        && (f.filter.is_some()
            || !f.within_group.is_empty()
            || is_aggregate_func_name(f.name.as_str(), schema))
}

/// Returns `true` if `expr` contains any SQL aggregate function (without an `OVER` window).
pub fn expr_contains_aggregate(expr: &Expr) -> bool {
    expr_contains_aggregate_in_schema(expr, None)
}

/// Returns `true` if `expr` contains any built-in or dynamically registered aggregate function.
pub(crate) fn expr_contains_aggregate_in_schema(
    expr: &Expr,
    schema: Option<&SchemaNullability>,
) -> bool {
    struct AggFinder<'a>(Option<&'a SchemaNullability>);
    impl crate::visit::AstVisitor for AggFinder<'_> {
        type Break = ();
        fn visit_expr(&mut self, expr: &Expr) -> crate::visit::WalkAction {
            if let Expr::Func(f) = expr {
                if is_aggregate_func_in_schema(f, self.0) {
                    return crate::visit::WalkAction::Break(());
                }
            }
            crate::visit::WalkAction::Continue
        }
    }
    crate::visit::walk_expr(expr, &mut AggFinder(schema)).is_break()
}

fn is_aggregate_func_name(raw: &str, schema: Option<&SchemaNullability>) -> bool {
    lookup_builtin(raw).is_some_and(|m| m.kind == BuiltinKind::Aggregate)
        || schema.is_some_and(|s| s.lookup_safe_function(raw) == Some(BuiltinKind::Aggregate))
}

/// Returns `true` if `expr` contains any window function (`OVER (...)`).
pub fn expr_contains_window(expr: &Expr) -> bool {
    struct WinFinder;
    impl crate::visit::AstVisitor for WinFinder {
        type Break = ();
        fn visit_expr(&mut self, expr: &Expr) -> crate::visit::WalkAction {
            if matches!(expr, Expr::Func(f) if f.over.is_some()) {
                crate::visit::WalkAction::Break(())
            } else {
                crate::visit::WalkAction::Continue
            }
        }
    }
    crate::visit::walk_expr(expr, &mut WinFinder).is_break()
}

struct OuterRefScope<'a> {
    outer: &'a NullabilityEnv<'a>,
    outer_has_rels: bool,
    inner_rels: HashSet<&'a str>,
    inner_phys: Vec<(Option<&'a str>, &'a str)>,
    inner_unnest_cols: HashSet<&'a str>,
    inner_aliases: HashSet<&'a str>,
}

impl<'a> OuterRefScope<'a> {
    fn from_select(subquery: &'a SelectStmt, outer: &'a NullabilityEnv<'a>) -> Self {
        let mut inner_rels = HashSet::new();
        let mut inner_phys = Vec::new();
        let mut inner_unnest_cols = HashSet::new();
        if let Some(u) = &subquery.unnest_from {
            inner_rels.insert(u.alias.as_str());
            inner_unnest_cols.extend(u.columns.iter().map(String::as_str));
            inner_unnest_cols.insert("ord");
        } else if let Some(FromSource::Function { alias, .. }) = &subquery.from_source {
            inner_rels.insert(alias.as_str());
        } else if !subquery.table.is_empty() {
            inner_rels.insert(subquery.table_alias.as_deref().unwrap_or(&subquery.table));
            if !subquery.is_cte_ref {
                inner_phys.push((subquery.schema.as_deref(), subquery.table.as_str()));
            }
        }
        for j in &subquery.joins {
            if let Some(u) = &j.unnest {
                inner_rels.insert(j.alias.as_deref().unwrap_or(&u.alias));
                inner_unnest_cols.extend(u.columns.iter().map(String::as_str));
                inner_unnest_cols.insert("ord");
            } else if !j.table.is_empty() {
                inner_rels.insert(j.alias.as_deref().unwrap_or(&j.table));
                if j.lateral_subquery.is_none() {
                    inner_phys.push((j.schema.as_deref(), j.table.as_str()));
                }
            }
        }
        let inner_aliases = subquery
            .items
            .iter()
            .filter_map(|item| match item {
                SelectItem::Expr { alias: Some(a), .. } => Some(a.as_str()),
                _ => None,
            })
            .collect();
        let outer_has_rels =
            !outer.alias_to_table.is_empty() || !outer.shadowed_relations.is_empty();
        Self {
            outer,
            outer_has_rels,
            inner_rels,
            inner_phys,
            inner_unnest_cols,
            inner_aliases,
        }
    }

    fn is_outer_table(&self, tbl: &str) -> bool {
        !self.inner_rels.contains(tbl)
            && (self.outer.alias_to_table.contains_key(tbl)
                || self.outer.shadowed_relations.contains(tbl))
    }

    fn is_unqualified_outer(&self, col: &str, allow_alias: bool) -> bool {
        if !self.outer_has_rels {
            return false;
        }
        if allow_alias && self.inner_aliases.contains(col) {
            return false;
        }
        if self.inner_unnest_cols.contains(col) {
            return false;
        }
        !self
            .inner_phys
            .iter()
            .any(|(sch, tbl)| self.outer.schema.is_col_not_null(*sch, tbl, col))
    }
}

/// Conservatively check whether `subquery` references any table/alias from the outer `env`.
pub(crate) fn is_subquery_correlated(subquery: &SelectStmt, outer: &NullabilityEnv<'_>) -> bool {
    let scope = OuterRefScope::from_select(subquery, outer);
    select_refs_outer(subquery, &scope)
}

/// Conservatively check whether any `QueryAst` (e.g. `JOIN LATERAL`) references the outer `env`.
pub(crate) fn is_ast_correlated(ast: &QueryAst, outer: &NullabilityEnv<'_>) -> bool {
    match ast {
        QueryAst::Select(s) => is_subquery_correlated(s, outer),
        QueryAst::SetOp(s) => {
            is_ast_correlated(&s.left, outer) || is_ast_correlated(&s.right, outer)
        }
        QueryAst::With(w) => {
            w.ctes.iter().any(|c| {
                is_ast_correlated(&c.base, outer)
                    || c.recursive_step
                        .as_ref()
                        .is_some_and(|(_, st)| is_ast_correlated(st, outer))
            }) || is_ast_correlated(&w.main, outer)
        }
        _ => false,
    }
}

fn ast_refs_outer(ast: &QueryAst, scope: &OuterRefScope<'_>) -> bool {
    match ast {
        QueryAst::Select(s) => select_refs_outer(s, scope),
        QueryAst::SetOp(s) => ast_refs_outer(&s.left, scope) || ast_refs_outer(&s.right, scope),
        QueryAst::With(w) => {
            w.ctes.iter().any(|c| {
                ast_refs_outer(&c.base, scope)
                    || c.recursive_step
                        .as_ref()
                        .is_some_and(|(_, st)| ast_refs_outer(st, scope))
            }) || ast_refs_outer(&w.main, scope)
        }
        _ => false,
    }
}

fn select_refs_outer(subquery: &SelectStmt, scope: &OuterRefScope<'_>) -> bool {
    subquery
        .filter
        .as_ref()
        .is_some_and(|e| expr_refs_outer(e, scope, false))
        || subquery
            .having
            .as_ref()
            .is_some_and(|e| expr_refs_outer(e, scope, false))
        || order_bys_ref_outer(&subquery.order_by, scope, true)
        || group_bys_ref_outer(&subquery.group_by, scope)
        || subquery.items.iter().any(|item| match item {
            SelectItem::Expr { expr, .. } => expr_refs_outer(expr, scope, false),
            SelectItem::Column(c) => match c.table.as_deref() {
                Some(t) => scope.is_outer_table(t),
                None => scope.is_unqualified_outer(&c.name, false),
            },
            SelectItem::Distinct(es) => es.iter().any(|e| expr_refs_outer(e, scope, false)),
        })
        || match &subquery.from_source {
            Some(FromSource::Function { func, .. }) => {
                func.args.iter().any(|a| expr_refs_outer(a, scope, false))
            }
            None => false,
        }
        || subquery.joins.iter().any(|j| {
            let cond_outer = match &j.condition {
                JoinCondition::On(pairs) => pairs
                    .iter()
                    .any(|(lt, _, rt, _)| scope.is_outer_table(lt) || scope.is_outer_table(rt)),
                JoinCondition::OnExpr(e) => expr_refs_outer(e, scope, false),
                JoinCondition::Using(_) | JoinCondition::None => false,
            };
            cond_outer
                || j.extra_filter
                    .as_ref()
                    .is_some_and(|e| expr_refs_outer(e, scope, false))
                || j.lateral_subquery
                    .as_deref()
                    .is_some_and(|ast| ast_refs_outer(ast, scope))
        })
}

fn order_bys_ref_outer(items: &[OrderBy], scope: &OuterRefScope<'_>, allow_alias: bool) -> bool {
    items.iter().any(|ob| {
        let col_ref = match ob.table.as_deref() {
            Some(t) => scope.is_outer_table(t),
            None if !ob.column.is_empty() => scope.is_unqualified_outer(&ob.column, allow_alias),
            None => false,
        };
        col_ref
            || ob
                .expr
                .as_ref()
                .is_some_and(|e| expr_refs_outer(e, scope, allow_alias))
    })
}

fn group_bys_ref_outer(items: &[GroupByItem], scope: &OuterRefScope<'_>) -> bool {
    items.iter().any(|gb| match gb {
        GroupByItem::Expr(e) => expr_refs_outer(e, scope, true),
        GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
            es.iter().any(|e| expr_refs_outer(e, scope, true))
        }
        GroupByItem::GroupingSets(sets) => sets
            .iter()
            .any(|s| s.iter().any(|e| expr_refs_outer(e, scope, true))),
    })
}

fn expr_refs_outer(expr: &Expr, scope: &OuterRefScope<'_>, allow_alias: bool) -> bool {
    struct OuterFinder<'a, 'b> {
        scope: &'a OuterRefScope<'b>,
        allow_alias: bool,
    }
    impl crate::visit::AstVisitor for OuterFinder<'_, '_> {
        type Break = ();
        fn visit_expr(&mut self, expr: &Expr) -> crate::visit::WalkAction {
            match expr {
                Expr::Column { table: Some(t), .. }
                | Expr::TableRow(t)
                | Expr::QualifiedStar(t)
                    if self.scope.is_outer_table(t) =>
                {
                    crate::visit::WalkAction::Break(())
                }
                Expr::Column { table: None, name }
                    if self.scope.is_unqualified_outer(name, self.allow_alias) =>
                {
                    crate::visit::WalkAction::Break(())
                }
                Expr::Excluded(_) => crate::visit::WalkAction::Break(()),
                Expr::Func(f) => {
                    let hit = f
                        .args
                        .iter()
                        .any(|a| expr_refs_outer(a, self.scope, self.allow_alias))
                        || f.filter
                            .as_deref()
                            .is_some_and(|e| expr_refs_outer(e, self.scope, self.allow_alias))
                        || order_bys_ref_outer(&f.order_by, self.scope, false)
                        || order_bys_ref_outer(&f.within_group, self.scope, false)
                        || f.over.as_ref().is_some_and(|w| {
                            w.partition_by
                                .iter()
                                .any(|p| expr_refs_outer(p, self.scope, false))
                                || order_bys_ref_outer(&w.order_by, self.scope, false)
                        });
                    if hit {
                        crate::visit::WalkAction::Break(())
                    } else {
                        crate::visit::WalkAction::Skip
                    }
                }
                _ => crate::visit::WalkAction::Continue,
            }
        }
        fn visit_subquery(&mut self, sub: &SelectStmt) -> crate::visit::WalkAction {
            if is_subquery_correlated(sub, self.scope.outer) {
                crate::visit::WalkAction::Break(())
            } else {
                crate::visit::WalkAction::Skip
            }
        }
    }
    crate::visit::walk_expr(expr, &mut OuterFinder { scope, allow_alias }).is_break()
}

/// Rewrite `Expr::Excluded(col)` -> `Expr::Column { table: Some(src_alias), name: col }` for `ON CONFLICT` probes.
pub(crate) fn rewrite_excluded_in_expr(expr: &Expr, src_alias: &str) -> Expr {
    struct ExcludedRewriter<'a>(&'a str);
    impl crate::visit::AstMapper for ExcludedRewriter<'_> {
        fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
            match expr {
                Expr::Excluded(col) => Some(Expr::Column {
                    table: Some(self.0.to_owned()),
                    name: col.clone(),
                }),
                _ => None,
            }
        }
    }
    crate::visit::map_expr(expr, &mut ExcludedRewriter(src_alias))
}

/// Rewrite column references and optional `merge_action()` inside a `ProbeBool` for post-image `RETURNING` probes.
pub(crate) fn rewrite_probe_bool_post_image(
    pb: &ProbeBool,
    target_rels: &[&str],
    col_map: &HashMap<String, Expr>,
    merge_action_val: Option<&str>,
) -> ProbeBool {
    let rewrite = |e: &Expr| -> Expr {
        map_expr_leaves(e, &|leaf| match leaf {
            Expr::Column { table, name }
                if table.as_deref().is_none_or(|t| target_rels.contains(&t)) =>
            {
                col_map.get(name).cloned()
            }
            Expr::Func(f)
                if merge_action_val.is_some()
                    && f.name.as_str().eq_ignore_ascii_case("merge_action") =>
            {
                merge_action_val.map(|act| Expr::Param {
                    value: Value::Text(act.to_owned()),
                    pg_type: pgdorm_ir::PgType::Text,
                })
            }
            _ => None,
        })
    };
    map_probe_bool_exprs(pb, &rewrite)
}

fn map_probe_bool_exprs(pb: &ProbeBool, f: &impl Fn(&Expr) -> Expr) -> ProbeBool {
    match pb {
        ProbeBool::IsTrue(e) => ProbeBool::IsTrue(f(e)),
        ProbeBool::IsFalse(e) => ProbeBool::IsFalse(f(e)),
        ProbeBool::IsNotTrue(e) => ProbeBool::IsNotTrue(f(e)),
        ProbeBool::IsNotFalse(e) => ProbeBool::IsNotFalse(f(e)),
        ProbeBool::IsNull(e) => ProbeBool::IsNull(f(e)),
        ProbeBool::IsNotNull(e) => ProbeBool::IsNotNull(f(e)),
        ProbeBool::EqIsTrue(a, b) => ProbeBool::EqIsTrue(f(a), f(b)),
        ProbeBool::EqIsNotTrue(a, b) => ProbeBool::EqIsNotTrue(f(a), f(b)),
        ProbeBool::And(parts) => {
            ProbeBool::And(parts.iter().map(|p| map_probe_bool_exprs(p, f)).collect())
        }
        ProbeBool::Or(parts) => {
            ProbeBool::Or(parts.iter().map(|p| map_probe_bool_exprs(p, f)).collect())
        }
        ProbeBool::Not(inner) => ProbeBool::Not(Box::new(map_probe_bool_exprs(inner, f))),
        ProbeBool::Guarded { guards, check } => ProbeBool::Guarded {
            guards: guards.iter().map(|g| map_probe_bool_exprs(g, f)).collect(),
            check: Box::new(map_probe_bool_exprs(check, f)),
        },
        other => other.clone(),
    }
}

/// Top-down non-recursive leaf replacement over `Expr` (does not re-walk returned replacements).
pub fn map_expr_leaves(expr: &Expr, f: &impl Fn(&Expr) -> Option<Expr>) -> Expr {
    struct LeafMapper<'a, F>(&'a F);
    impl<F: Fn(&Expr) -> Option<Expr>> crate::visit::AstMapper for LeafMapper<'_, F> {
        fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
            (self.0)(expr)
        }
        fn map_subquery(&mut self, sub: &SelectStmt) -> SelectStmt {
            sub.clone()
        }
    }
    crate::visit::map_expr(expr, &mut LeafMapper(f))
}

/// Substitute `ParamSlot` / `EqAnySlot` / `InsertValue::ParamSlot` with concrete bound values.
pub(crate) fn substitute_slots_in_ast(ast: &QueryAst, slots: &HashMap<String, Value>) -> QueryAst {
    struct SlotSubst<'a>(&'a HashMap<String, Value>);
    impl crate::visit::AstMapper for SlotSubst<'_> {
        fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
            match expr {
                Expr::ParamSlot { name, pg_type } => self.0.get(name).map(|val| Expr::Param {
                    value: val.clone(),
                    pg_type: pg_type.clone(),
                }),
                Expr::EqAnySlot {
                    expr: inner,
                    name,
                    elem_type,
                } => {
                    let inner = Box::new(crate::visit::map_expr(inner, self));
                    Some(match self.0.get(name) {
                        Some(Value::Array(_, vals)) => Expr::EqAny {
                            expr: inner,
                            elem_type: elem_type.clone(),
                            values: vals.clone(),
                        },
                        _ => Expr::EqAnySlot {
                            expr: inner,
                            name: name.clone(),
                            elem_type: elem_type.clone(),
                        },
                    })
                }
                _ => None,
            }
        }
        fn map_insert_value(&mut self, val: &InsertValue) -> InsertValue {
            match val {
                InsertValue::ParamSlot(name, ty) => match self.0.get(name) {
                    Some(v) => InsertValue::Param(v.clone(), ty.clone()),
                    None => InsertValue::ParamSlot(name.clone(), ty.clone()),
                },
                InsertValue::Expr(e) => InsertValue::Expr(crate::visit::map_expr(e, self)),
                other => other.clone(),
            }
        }
    }
    crate::visit::map_query(ast, &mut SlotSubst(slots))
}
