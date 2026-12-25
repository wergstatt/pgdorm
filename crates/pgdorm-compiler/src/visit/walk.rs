//! Recursive read-only traversal helpers over `Expr`, `SelectStmt`, and `QueryAst`.

use std::ops::ControlFlow;

use crate::ast::{
    Expr, FromSource, FuncExpr, GroupByItem, InsertValue, JoinCondition, MergeAction, MergeSource,
    MergeStmt, MergeValue, OnConflict, OnConflictAction, OrderBy, ReturningItem, SelectItem,
    SelectStmt, UpdateValue,
};
use crate::compose::QueryAst;

use super::{AstVisitor, WalkAction};

pub(crate) fn walk_expr<V: AstVisitor + ?Sized>(expr: &Expr, v: &mut V) -> ControlFlow<V::Break> {
    match v.visit_expr(expr) {
        WalkAction::Break(b) => return ControlFlow::Break(b),
        WalkAction::Skip => return ControlFlow::Continue(()),
        WalkAction::Continue => {}
    }
    walk_expr_children(expr, v)
}

pub(crate) fn walk_expr_children<V: AstVisitor + ?Sized>(
    expr: &Expr,
    v: &mut V,
) -> ControlFlow<V::Break> {
    match expr {
        Expr::Binary { left, right, .. }
        | Expr::AtTimeZone {
            expr: left,
            tz: right,
        } => {
            walk_expr(left, v)?;
            walk_expr(right, v)
        }
        Expr::Between {
            expr: a,
            low: b,
            high: c,
            ..
        }
        | Expr::LikeEscape {
            expr: a,
            pattern: b,
            escape: c,
            ..
        } => {
            walk_expr(a, v)?;
            walk_expr(b, v)?;
            walk_expr(c, v)
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                walk_expr(c, v)?;
                walk_expr(r, v)?;
            }
            walk_opt_expr(else_expr.as_deref(), v)
        }
        Expr::InList { expr: e, list, .. } => {
            walk_expr(e, v)?;
            walk_exprs(list, v)
        }
        Expr::Tuple(items) => walk_exprs(items, v),
        Expr::Func(f) => walk_func(f, v),
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            walk_subquery(subquery, v)
        }
        Expr::InSubquery {
            expr: e, subquery, ..
        }
        | Expr::EqAnyArraySubquery { expr: e, subquery } => {
            walk_expr(e, v)?;
            walk_subquery(subquery, v)
        }
        Expr::EqAny { expr: e, .. }
        | Expr::EqAnySlot { expr: e, .. }
        | Expr::NeAll { expr: e, .. }
        | Expr::IsBool { expr: e, .. }
        | Expr::Collate { expr: e, .. }
        | Expr::IsNull(e)
        | Expr::IsNotNull(e)
        | Expr::Not(e)
        | Expr::UnaryMinus(e)
        | Expr::Cast { expr: e, .. }
        | Expr::Extract { source: e, .. }
        | Expr::Annotated { expr: e, .. } => walk_expr(e, v),
        Expr::SqlKeyword(kw) => v.visit_func_name(kw.as_key()),
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_)
        | Expr::Currval { .. } => ControlFlow::Continue(()),
    }
}

pub(crate) fn walk_exprs<V: AstVisitor + ?Sized>(
    exprs: &[Expr],
    v: &mut V,
) -> ControlFlow<V::Break> {
    for e in exprs {
        walk_expr(e, v)?;
    }
    ControlFlow::Continue(())
}

pub(crate) fn walk_opt_expr<V: AstVisitor + ?Sized>(
    expr: Option<&Expr>,
    v: &mut V,
) -> ControlFlow<V::Break> {
    if let Some(e) = expr {
        walk_expr(e, v)?;
    }
    ControlFlow::Continue(())
}

pub(crate) fn walk_order_bys<V: AstVisitor + ?Sized>(
    items: &[OrderBy],
    v: &mut V,
) -> ControlFlow<V::Break> {
    for ob in items {
        v.visit_order_by(ob)?;
    }
    ControlFlow::Continue(())
}

pub(crate) fn walk_func<V: AstVisitor + ?Sized>(f: &FuncExpr, v: &mut V) -> ControlFlow<V::Break> {
    v.visit_func_name(f.name.as_str())?;
    walk_exprs(&f.args, v)?;
    walk_opt_expr(f.filter.as_deref(), v)?;
    walk_order_bys(&f.order_by, v)?;
    walk_order_bys(&f.within_group, v)?;
    if let Some(w) = &f.over {
        walk_exprs(&w.partition_by, v)?;
        walk_order_bys(&w.order_by, v)?;
    }
    ControlFlow::Continue(())
}

fn walk_subquery<V: AstVisitor + ?Sized>(sub: &SelectStmt, v: &mut V) -> ControlFlow<V::Break> {
    match v.visit_subquery(sub) {
        WalkAction::Break(b) => ControlFlow::Break(b),
        WalkAction::Skip => ControlFlow::Continue(()),
        WalkAction::Continue => walk_select(sub, v),
    }
}

pub(crate) fn walk_group_bys<V: AstVisitor + ?Sized>(
    items: &[GroupByItem],
    v: &mut V,
) -> ControlFlow<V::Break> {
    for gb in items {
        match gb {
            GroupByItem::Expr(e) => walk_expr(e, v)?,
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => walk_exprs(es, v)?,
            GroupByItem::GroupingSets(sets) => {
                for set in sets {
                    walk_exprs(set, v)?;
                }
            }
        }
    }
    ControlFlow::Continue(())
}

pub(crate) fn walk_select<V: AstVisitor + ?Sized>(
    stmt: &SelectStmt,
    v: &mut V,
) -> ControlFlow<V::Break> {
    match v.visit_select(stmt) {
        WalkAction::Break(b) => return ControlFlow::Break(b),
        WalkAction::Skip => return ControlFlow::Continue(()),
        WalkAction::Continue => {}
    }
    walk_select_children(stmt, v)
}

pub(crate) fn walk_select_children<V: AstVisitor + ?Sized>(
    stmt: &SelectStmt,
    v: &mut V,
) -> ControlFlow<V::Break> {
    if let Some(FromSource::Function { func, .. }) = &stmt.from_source {
        walk_func(func, v)?;
    }
    walk_select_clauses(stmt, v)
}

pub(crate) fn walk_select_clauses<V: AstVisitor + ?Sized>(
    stmt: &SelectStmt,
    v: &mut V,
) -> ControlFlow<V::Break> {
    for item in &stmt.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Expr { expr, .. } => walk_expr(expr, v)?,
            SelectItem::Distinct(es) => walk_exprs(es, v)?,
        }
    }
    for j in &stmt.joins {
        if let JoinCondition::OnExpr(e) = &j.condition {
            walk_expr(e, v)?;
        }
        walk_opt_expr(j.extra_filter.as_ref(), v)?;
        if let Some(sub) = j.lateral_subquery.as_deref() {
            walk_query(sub, v)?;
        }
    }
    walk_opt_expr(stmt.filter.as_ref(), v)?;
    walk_group_bys(&stmt.group_by, v)?;
    walk_opt_expr(stmt.having.as_ref(), v)?;
    walk_order_bys(&stmt.order_by, v)
}

fn walk_on_conflict<V: AstVisitor + ?Sized>(
    oc: Option<&OnConflict>,
    v: &mut V,
) -> ControlFlow<V::Break> {
    if let Some(OnConflict {
        action: OnConflictAction::DoUpdate { sets, where_clause },
        ..
    }) = oc
    {
        walk_update_values(sets, v)?;
        walk_opt_expr(where_clause.as_deref(), v)?;
    }
    ControlFlow::Continue(())
}

fn walk_update_values<V: AstVisitor + ?Sized>(
    sets: &[(String, UpdateValue)],
    v: &mut V,
) -> ControlFlow<V::Break> {
    for (_, val) in sets {
        if let UpdateValue::Expr(e) = val {
            walk_expr(e, v)?;
        }
    }
    ControlFlow::Continue(())
}

fn walk_merge_values<V: AstVisitor + ?Sized>(
    items: &[(String, MergeValue)],
    v: &mut V,
) -> ControlFlow<V::Break> {
    for (_, val) in items {
        if let MergeValue::Expr(e) = val {
            walk_expr(e, v)?;
        }
    }
    ControlFlow::Continue(())
}

fn walk_returning<V: AstVisitor + ?Sized>(
    items: &[ReturningItem],
    v: &mut V,
) -> ControlFlow<V::Break> {
    for r in items {
        if let Some(expr) = r.expr() {
            walk_expr(expr, v)?;
        }
    }
    ControlFlow::Continue(())
}

pub(crate) fn walk_query<V: AstVisitor + ?Sized>(
    ast: &QueryAst,
    v: &mut V,
) -> ControlFlow<V::Break> {
    match v.visit_query(ast) {
        WalkAction::Break(b) => return ControlFlow::Break(b),
        WalkAction::Skip => return ControlFlow::Continue(()),
        WalkAction::Continue => {}
    }
    match ast {
        QueryAst::Select(s) => walk_select(s, v),
        QueryAst::SetOp(s) => {
            walk_query(&s.left, v)?;
            walk_query(&s.right, v)?;
            walk_order_bys(&s.order_by, v)
        }
        QueryAst::With(w) => {
            for cte in &w.ctes {
                walk_query(&cte.base, v)?;
                if let Some((_, step)) = &cte.recursive_step {
                    walk_query(step, v)?;
                }
            }
            walk_query(&w.main, v)
        }
        QueryAst::Insert(s) => {
            for val in &s.values {
                if let InsertValue::Expr(e) = val {
                    walk_expr(e, v)?;
                }
            }
            walk_on_conflict(s.on_conflict.as_ref(), v)?;
            walk_returning(&s.returning, v)
        }
        QueryAst::InsertMany(s) => {
            v.visit_insert_many_defaults(&s.column_defaults)?;
            walk_on_conflict(s.on_conflict.as_ref(), v)?;
            walk_returning(&s.returning, v)
        }
        QueryAst::InsertFromSelect(s) => {
            walk_query(&s.source, v)?;
            walk_on_conflict(s.on_conflict.as_ref(), v)?;
            walk_returning(&s.returning, v)
        }
        QueryAst::Update(s) => {
            walk_update_values(&s.sets, v)?;
            walk_opt_expr(s.filter.as_ref(), v)?;
            walk_returning(&s.returning, v)
        }
        QueryAst::Delete(s) => {
            walk_opt_expr(s.filter.as_ref(), v)?;
            walk_returning(&s.returning, v)
        }
        QueryAst::Merge(s) => walk_merge(s, v),
        QueryAst::Truncate(_) => ControlFlow::Continue(()),
    }
}

fn walk_merge<V: AstVisitor + ?Sized>(s: &MergeStmt, v: &mut V) -> ControlFlow<V::Break> {
    if let MergeSource::Select(sub) = &s.source {
        walk_select(sub, v)?;
    }
    walk_opt_expr(s.target_filter.as_ref(), v)?;
    for clause in &s.clauses {
        walk_opt_expr(clause.condition.as_ref(), v)?;
        match &clause.action {
            MergeAction::Update { sets } => walk_merge_values(sets, v)?,
            MergeAction::Insert { columns } => walk_merge_values(columns, v)?,
            MergeAction::Delete | MergeAction::DoNothing => {}
        }
    }
    for r in &s.returning {
        if let Some(expr) = r.expr() {
            walk_expr(expr, v)?;
        }
    }
    ControlFlow::Continue(())
}
