//! Function, `COALESCE`, `GREATEST`/`LEAST`, array, `NOT IN`, and aggregate/window classifiers.

use pgdorm_ir::{PgType, Value};

use super::exprs::extract_expr_branches;
use super::predicates::extract_clause_branches;
use super::writer::render_expr_fragment;
use super::{ArrayCheckKind, ExtractCtx, ProbeBool};
use crate::ast::{Expr, FuncExpr};
use crate::coverage::builtins::{lookup_builtin, BuiltinKind};
use crate::coverage::nullability::expr_can_be_null;
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

pub(super) fn extract_func_branches(
    func: &FuncExpr,
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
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

pub(super) fn extract_strict_array_pred_branches(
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

pub(super) fn extract_strict_not_in_branches(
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
