//! Side-effect and volatility safety gate for structural SQL coverage probes.

use crate::ast::{
    DeleteStmt, Expr, GroupByItem, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue,
    JoinClause, JoinCondition, MergeAction, MergeReturningItem, MergeSource, MergeStmt, MergeValue,
    OnConflict, OnConflictAction, OrderBy, ReturningItem, RowLockWait, SelectItem, SelectStmt,
    UpdateStmt, UpdateValue,
};
use crate::compose::{LateralJsonbStmt, QueryAst, SetOpStmt, WithStmt};
use crate::coverage::builtins::{lookup_builtin, BuiltinKind};
use crate::coverage::types::{ProbeSkipReason, SchemaNullability};

fn check_func_safety(raw_name: &str, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let Some(meta) = lookup_builtin(raw_name) {
        if meta.kind == BuiltinKind::SetReturning {
            return Err(ProbeSkipReason::SetReturningExpr(raw_name.to_owned()));
        }
        return Ok(());
    }
    if schema.is_user_safe_func(raw_name) {
        return Ok(());
    }
    Err(ProbeSkipReason::VolatileFunction(raw_name.to_owned()))
}

/// Verify that `ast` can be safely shadow-probed without side effects or non-deterministic divergence.
pub fn check_probe_safety(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    match ast {
        QueryAst::Select(s) => check_select(s, schema),
        QueryAst::SetOp(s) => check_set_op(s, schema),
        QueryAst::With(s) => check_with(s, schema),
        QueryAst::Insert(s) => check_insert(s, schema),
        QueryAst::InsertMany(s) => check_insert_many(s, schema),
        QueryAst::InsertFromSelect(s) => check_insert_from_select(s, schema),
        QueryAst::Update(s) => check_update(s, schema),
        QueryAst::Delete(s) => check_delete(s, schema),
        QueryAst::Merge(s) => check_merge(s, schema),
        QueryAst::LateralJsonb(s) => check_lateral_jsonb(s, schema),
    }
}

fn is_dml_ast(ast: &QueryAst) -> bool {
    matches!(
        ast,
        QueryAst::Insert(_)
            | QueryAst::InsertMany(_)
            | QueryAst::InsertFromSelect(_)
            | QueryAst::Update(_)
            | QueryAst::Delete(_)
            | QueryAst::Merge(_)
    )
}

fn check_with(stmt: &WithStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for cte in &stmt.ctes {
        if is_dml_ast(&cte.base) {
            return Err(ProbeSkipReason::WritableCte);
        }
        check_probe_safety(&cte.base, schema)?;
        if let Some((_, step)) = &cte.recursive_step {
            if is_dml_ast(step) {
                return Err(ProbeSkipReason::WritableCte);
            }
            check_probe_safety(step, schema)?;
        }
    }
    check_probe_safety(&stmt.main, schema)
}

fn check_set_op(stmt: &SetOpStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    check_probe_safety(&stmt.left, schema)?;
    check_probe_safety(&stmt.right, schema)?;
    check_order_bys(&stmt.order_by, schema)
}

fn check_select(stmt: &SelectStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if stmt
        .for_lock
        .as_ref()
        .is_some_and(|l| l.wait == RowLockWait::SkipLocked)
    {
        return Err(ProbeSkipReason::SkipLocked);
    }
    for item in &stmt.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Expr { expr, .. } => check_expr(expr, schema)?,
            SelectItem::Distinct(exprs) => check_exprs(exprs, schema)?,
        }
    }
    for join in &stmt.joins {
        check_join(join, schema)?;
    }
    check_opt_expr(stmt.filter.as_ref(), schema)?;
    for gb in &stmt.group_by {
        match gb {
            GroupByItem::Expr(e) => check_expr(e, schema)?,
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => check_exprs(es, schema)?,
            GroupByItem::GroupingSets(sets) => {
                for set in sets {
                    check_exprs(set, schema)?;
                }
            }
        }
    }
    check_opt_expr(stmt.having.as_ref(), schema)?;
    check_opt_expr(stmt.qualify.as_ref(), schema)?;
    check_order_bys(&stmt.order_by, schema)
}

fn check_join(join: &JoinClause, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let JoinCondition::OnExpr(e) = &join.condition {
        check_expr(e, schema)?;
    }
    check_opt_expr(join.extra_filter.as_ref(), schema)?;
    if let Some(sub) = &join.lateral_subquery {
        check_probe_safety(sub, schema)?;
    }
    Ok(())
}

fn check_insert(stmt: &InsertStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for val in &stmt.values {
        match val {
            InsertValue::Currval { .. } => {
                return Err(ProbeSkipReason::VolatileFunction("currval".to_owned()));
            }
            InsertValue::Expr(e) => check_expr(e, schema)?,
            InsertValue::Param(_, _) | InsertValue::ParamSlot(_, _) => {}
        }
    }
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_insert_many(
    stmt: &InsertManyStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_insert_from_select(
    stmt: &InsertFromSelectStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_probe_safety(&stmt.source, schema)?;
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_update(stmt: &UpdateStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for (_, val) in &stmt.sets {
        if let UpdateValue::Expr(e) = val {
            check_expr(e, schema)?;
        }
    }
    check_opt_expr(stmt.filter.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_delete(stmt: &DeleteStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    check_opt_expr(stmt.filter.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_merge(stmt: &MergeStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let MergeSource::Select(sub) = &stmt.source {
        check_select(sub, schema)?;
    }
    check_opt_expr(stmt.target_filter.as_ref(), schema)?;
    for clause in &stmt.clauses {
        check_opt_expr(clause.condition.as_ref(), schema)?;
        match &clause.action {
            MergeAction::Update { sets } => check_merge_vals(sets, schema)?,
            MergeAction::Insert { columns } => check_merge_vals(columns, schema)?,
            MergeAction::Delete | MergeAction::DoNothing => {}
        }
    }
    for ret in &stmt.returning {
        if let MergeReturningItem::Expr { expr, .. } = ret {
            check_expr(expr, schema)?;
        }
    }
    Ok(())
}

fn check_merge_vals(
    items: &[(String, MergeValue)],
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    for (_, val) in items {
        if let MergeValue::Expr(e) = val {
            check_expr(e, schema)?;
        }
    }
    Ok(())
}

fn check_lateral_jsonb(
    stmt: &LateralJsonbStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_opt_expr(stmt.parent_filter.as_ref(), schema)?;
    check_opt_expr(stmt.child_filter.as_ref(), schema)?;
    check_order_bys(&stmt.child_order_by, schema)?;
    check_order_bys(&stmt.order_by, schema)
}

fn check_on_conflict(
    oc: Option<&OnConflict>,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    let Some(oc) = oc else {
        return Ok(());
    };
    if let OnConflictAction::DoUpdate { sets, where_clause } = &oc.action {
        for (_, val) in sets {
            if let UpdateValue::Expr(e) = val {
                check_expr(e, schema)?;
            }
        }
        check_opt_expr(where_clause.as_deref(), schema)?;
    }
    Ok(())
}

fn check_returning(
    items: &[ReturningItem],
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    for item in items {
        if let ReturningItem::Expr { expr, .. } = item {
            check_expr(expr, schema)?;
        }
    }
    Ok(())
}

fn check_order_bys(items: &[OrderBy], schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for ob in items {
        check_opt_expr(ob.expr.as_ref(), schema)?;
    }
    Ok(())
}

fn check_opt_expr(expr: Option<&Expr>, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let Some(e) = expr {
        check_expr(e, schema)?;
    }
    Ok(())
}

fn check_exprs(exprs: &[Expr], schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for e in exprs {
        check_expr(e, schema)?;
    }
    Ok(())
}

fn check_expr(expr: &Expr, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    match expr {
        Expr::Func(f) => {
            check_func_safety(f.name.as_str(), schema)?;
            check_exprs(&f.args, schema)?;
            check_order_bys(&f.order_by, schema)?;
            check_order_bys(&f.within_group, schema)?;
            check_opt_expr(f.filter.as_deref(), schema)?;
            if let Some(win) = &f.over {
                check_exprs(&win.partition_by, schema)?;
                check_order_bys(&win.order_by, schema)?;
            }
            Ok(())
        }
        Expr::Binary { left, right, .. } => {
            check_expr(left, schema)?;
            check_expr(right, schema)
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            check_expr(expr, schema)?;
            check_expr(low, schema)?;
            check_expr(high, schema)
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            check_expr(expr, schema)?;
            check_expr(pattern, schema)?;
            check_expr(escape, schema)
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                check_expr(c, schema)?;
                check_expr(r, schema)?;
            }
            check_opt_expr(else_expr.as_deref(), schema)
        }
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            check_select(subquery, schema)
        }
        Expr::InSubquery { expr, subquery, .. } => {
            check_expr(expr, schema)?;
            check_select(subquery, schema)
        }
        Expr::AtTimeZone { expr, tz } => {
            check_expr(expr, schema)?;
            check_expr(tz, schema)
        }
        Expr::InList { expr, list, .. } => {
            check_expr(expr, schema)?;
            check_exprs(list, schema)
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
        | Expr::Extract { source: expr, .. } => check_expr(expr, schema),
        Expr::Tuple(items) => check_exprs(items, schema),
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_) => Ok(()),
    }
}
