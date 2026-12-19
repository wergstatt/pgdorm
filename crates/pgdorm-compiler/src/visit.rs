//! Shared recursive traversal and mapping over `Expr`, `SelectStmt`, and `QueryAst`.

use std::ops::ControlFlow;

use crate::ast::{
    DeleteStmt, Expr, FromSource, FuncExpr, GroupByItem, InsertFromSelectStmt, InsertStmt,
    InsertValue, JoinClause, JoinCondition, MergeAction, MergeClause, MergeReturningItem,
    MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction, OrderBy, ReturningItem,
    SelectItem, SelectStmt, UpdateStmt, UpdateValue, WindowSpec,
};
use crate::compose::{CteDef, QueryAst, SetOpStmt, WithStmt};

/// Control decision returned by AST visitor callbacks.
pub(crate) enum WalkAction<B = ()> {
    /// Descend into the current node's children.
    Continue,
    /// Skip descending into the current node's children, but continue siblings.
    Skip,
    /// Halt the entire traversal immediately with `B`.
    Break(B),
}

/// Visitor over `Expr`, `SelectStmt`, and `QueryAst` nodes.
pub(crate) trait AstVisitor {
    type Break;

    fn visit_expr(&mut self, _expr: &Expr) -> WalkAction<Self::Break> {
        WalkAction::Continue
    }

    fn visit_subquery(&mut self, _sub: &SelectStmt) -> WalkAction<Self::Break> {
        WalkAction::Skip
    }

    fn visit_order_by(&mut self, ob: &OrderBy) -> ControlFlow<Self::Break> {
        if let Some(e) = &ob.expr {
            walk_expr(e, self)?;
        }
        ControlFlow::Continue(())
    }

    fn visit_select(&mut self, stmt: &SelectStmt) -> WalkAction<Self::Break> {
        let _ = stmt;
        WalkAction::Continue
    }

    fn visit_query(&mut self, ast: &QueryAst) -> WalkAction<Self::Break> {
        let _ = ast;
        WalkAction::Continue
    }

    fn visit_func_name(&mut self, _name: &str) -> ControlFlow<Self::Break> {
        ControlFlow::Continue(())
    }

    fn visit_insert_many_defaults(
        &mut self,
        _defaults: &[Option<(Vec<bool>, Option<String>)>],
    ) -> ControlFlow<Self::Break> {
        ControlFlow::Continue(())
    }
}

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
        } => {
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

/// Top-down mapper over `Expr`, `SelectStmt`, and `QueryAst`.
pub(crate) trait AstMapper {
    fn replace_expr(&mut self, _expr: &Expr) -> Option<Expr> {
        None
    }

    fn map_subquery(&mut self, sub: &SelectStmt) -> SelectStmt {
        map_select(sub, self)
    }

    fn map_select_override(&mut self, s: &SelectStmt) -> SelectStmt {
        map_select(s, self)
    }

    fn map_query_override(&mut self, ast: &QueryAst) -> Option<QueryAst> {
        let _ = ast;
        None
    }

    fn map_insert_value(&mut self, val: &InsertValue) -> InsertValue {
        match val {
            InsertValue::Expr(e) => InsertValue::Expr(map_expr(e, self)),
            other => other.clone(),
        }
    }
}

pub(crate) fn map_expr<M: AstMapper + ?Sized>(expr: &Expr, m: &mut M) -> Expr {
    if let Some(repl) = m.replace_expr(expr) {
        return repl;
    }
    match expr {
        Expr::Binary { left, op, right } => Expr::Binary {
            left: Box::new(map_expr(left, m)),
            op: op.clone(),
            right: Box::new(map_expr(right, m)),
        },
        Expr::Between {
            expr,
            low,
            high,
            negated,
        } => Expr::Between {
            expr: Box::new(map_expr(expr, m)),
            low: Box::new(map_expr(low, m)),
            high: Box::new(map_expr(high, m)),
            negated: *negated,
        },
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            negated,
            case_insensitive,
        } => Expr::LikeEscape {
            expr: Box::new(map_expr(expr, m)),
            pattern: Box::new(map_expr(pattern, m)),
            escape: Box::new(map_expr(escape, m)),
            negated: *negated,
            case_insensitive: *case_insensitive,
        },
        Expr::Case { whens, else_expr } => Expr::Case {
            whens: whens
                .iter()
                .map(|(c, r)| (map_expr(c, m), map_expr(r, m)))
                .collect(),
            else_expr: else_expr.as_deref().map(|e| Box::new(map_expr(e, m))),
        },
        Expr::Exists { subquery, negated } => Expr::Exists {
            subquery: Box::new(m.map_subquery(subquery)),
            negated: *negated,
        },
        Expr::InSubquery {
            expr,
            subquery,
            negated,
        } => Expr::InSubquery {
            expr: Box::new(map_expr(expr, m)),
            subquery: Box::new(m.map_subquery(subquery)),
            negated: *negated,
        },
        Expr::ScalarSubquery(sub) => Expr::ScalarSubquery(Box::new(m.map_subquery(sub))),
        Expr::Func(f) => Expr::Func(Box::new(map_func(f, m))),
        other => map_expr_unary(other, m),
    }
}

fn map_expr_unary<M: AstMapper + ?Sized>(expr: &Expr, m: &mut M) -> Expr {
    match expr {
        Expr::EqAny {
            expr,
            elem_type,
            values,
        } => Expr::EqAny {
            expr: Box::new(map_expr(expr, m)),
            elem_type: elem_type.clone(),
            values: values.clone(),
        },
        Expr::EqAnySlot {
            expr,
            name,
            elem_type,
        } => Expr::EqAnySlot {
            expr: Box::new(map_expr(expr, m)),
            name: name.clone(),
            elem_type: elem_type.clone(),
        },
        Expr::NeAll {
            expr,
            elem_type,
            values,
        } => Expr::NeAll {
            expr: Box::new(map_expr(expr, m)),
            elem_type: elem_type.clone(),
            values: values.clone(),
        },
        Expr::IsBool {
            expr,
            expected,
            negated,
        } => Expr::IsBool {
            expr: Box::new(map_expr(expr, m)),
            expected: *expected,
            negated: *negated,
        },
        Expr::Collate { expr, collation } => Expr::Collate {
            expr: Box::new(map_expr(expr, m)),
            collation: collation.clone(),
        },
        Expr::AtTimeZone { expr, tz } => Expr::AtTimeZone {
            expr: Box::new(map_expr(expr, m)),
            tz: Box::new(map_expr(tz, m)),
        },
        Expr::IsNull(e) => Expr::IsNull(Box::new(map_expr(e, m))),
        Expr::IsNotNull(e) => Expr::IsNotNull(Box::new(map_expr(e, m))),
        Expr::Not(e) => Expr::Not(Box::new(map_expr(e, m))),
        Expr::UnaryMinus(e) => Expr::UnaryMinus(Box::new(map_expr(e, m))),
        Expr::InList {
            expr,
            list,
            negated,
        } => Expr::InList {
            expr: Box::new(map_expr(expr, m)),
            list: list.iter().map(|e| map_expr(e, m)).collect(),
            negated: *negated,
        },
        Expr::Tuple(items) => Expr::Tuple(items.iter().map(|e| map_expr(e, m)).collect()),
        Expr::Cast { expr, pg_type } => Expr::Cast {
            expr: Box::new(map_expr(expr, m)),
            pg_type: pg_type.clone(),
        },
        Expr::Extract { field, source } => Expr::Extract {
            field: *field,
            source: Box::new(map_expr(source, m)),
        },
        Expr::Annotated { expr, origin } => Expr::Annotated {
            expr: Box::new(map_expr(expr, m)),
            origin: origin.clone(),
        },
        other => other.clone(),
    }
}

pub(crate) fn map_func<M: AstMapper + ?Sized>(f: &FuncExpr, m: &mut M) -> FuncExpr {
    FuncExpr {
        name: f.name.clone(),
        args: f.args.iter().map(|a| map_expr(a, m)).collect(),
        distinct: f.distinct,
        order_by: map_order_bys(&f.order_by, m),
        within_group: map_order_bys(&f.within_group, m),
        filter: f.filter.as_deref().map(|e| Box::new(map_expr(e, m))),
        over: f.over.as_ref().map(|w| WindowSpec {
            partition_by: w.partition_by.iter().map(|p| map_expr(p, m)).collect(),
            order_by: map_order_bys(&w.order_by, m),
            frame: w.frame.clone(),
        }),
    }
}

fn map_order_bys<M: AstMapper + ?Sized>(items: &[OrderBy], m: &mut M) -> Vec<OrderBy> {
    items
        .iter()
        .map(|ob| OrderBy {
            expr: ob.expr.as_ref().map(|e| map_expr(e, m)),
            ..ob.clone()
        })
        .collect()
}

fn map_group_bys<M: AstMapper + ?Sized>(items: &[GroupByItem], m: &mut M) -> Vec<GroupByItem> {
    items
        .iter()
        .map(|g| match g {
            GroupByItem::Expr(e) => GroupByItem::Expr(map_expr(e, m)),
            GroupByItem::Rollup(es) => {
                GroupByItem::Rollup(es.iter().map(|e| map_expr(e, m)).collect())
            }
            GroupByItem::Cube(es) => GroupByItem::Cube(es.iter().map(|e| map_expr(e, m)).collect()),
            GroupByItem::GroupingSets(sets) => GroupByItem::GroupingSets(
                sets.iter()
                    .map(|set| set.iter().map(|e| map_expr(e, m)).collect())
                    .collect(),
            ),
        })
        .collect()
}

fn map_join<M: AstMapper + ?Sized>(j: &JoinClause, m: &mut M) -> JoinClause {
    JoinClause {
        kind: j.kind,
        schema: j.schema.clone(),
        table: j.table.clone(),
        alias: j.alias.clone(),
        condition: match &j.condition {
            JoinCondition::OnExpr(e) => JoinCondition::OnExpr(map_expr(e, m)),
            other => other.clone(),
        },
        extra_filter: j.extra_filter.as_ref().map(|e| map_expr(e, m)),
        lateral_subquery: j
            .lateral_subquery
            .as_deref()
            .map(|ast| Box::new(map_query(ast, m))),
        unnest: j.unnest.clone(),
        origin: j.origin,
    }
}

pub(crate) fn map_select<M: AstMapper + ?Sized>(s: &SelectStmt, m: &mut M) -> SelectStmt {
    SelectStmt {
        schema: s.schema.clone(),
        table: s.table.clone(),
        table_alias: s.table_alias.clone(),
        is_cte_ref: s.is_cte_ref,
        unnest_from: s.unnest_from.clone(),
        from_source: s.from_source.as_ref().map(|src| match src {
            FromSource::Function { func, alias } => FromSource::Function {
                func: map_func(func, m),
                alias: alias.clone(),
            },
        }),
        items: s
            .items
            .iter()
            .map(|item| match item {
                SelectItem::Column(c) => SelectItem::Column(c.clone()),
                SelectItem::Expr { expr, alias } => SelectItem::Expr {
                    expr: map_expr(expr, m),
                    alias: alias.clone(),
                },
                SelectItem::Distinct(es) => {
                    SelectItem::Distinct(es.iter().map(|e| map_expr(e, m)).collect())
                }
            })
            .collect(),
        joins: s.joins.iter().map(|j| map_join(j, m)).collect(),
        filter: s.filter.as_ref().map(|e| map_expr(e, m)),
        group_by: map_group_bys(&s.group_by, m),
        having: s.having.as_ref().map(|e| map_expr(e, m)),
        order_by: map_order_bys(&s.order_by, m),
        limit: s.limit,
        offset: s.offset,
        for_lock: s.for_lock.clone(),
        tag: s.tag.clone(),
    }
}

fn map_on_conflict<M: AstMapper + ?Sized>(oc: &OnConflict, m: &mut M) -> OnConflict {
    OnConflict {
        target_columns: oc.target_columns.clone(),
        action: match &oc.action {
            OnConflictAction::DoUpdate { sets, where_clause } => OnConflictAction::DoUpdate {
                sets: map_update_sets(sets, m),
                where_clause: where_clause.as_deref().map(|e| Box::new(map_expr(e, m))),
            },
            other => other.clone(),
        },
    }
}

fn map_update_sets<M: AstMapper + ?Sized>(
    sets: &[(String, UpdateValue)],
    m: &mut M,
) -> Vec<(String, UpdateValue)> {
    sets.iter()
        .map(|(c, v)| {
            let nv = match v {
                UpdateValue::Expr(e) => UpdateValue::Expr(map_expr(e, m)),
                other => other.clone(),
            };
            (c.clone(), nv)
        })
        .collect()
}

fn map_merge_vals<M: AstMapper + ?Sized>(
    items: &[(String, MergeValue)],
    m: &mut M,
) -> Vec<(String, MergeValue)> {
    items
        .iter()
        .map(|(k, v)| {
            let nv = match v {
                MergeValue::SourceCol(sc) => MergeValue::SourceCol(sc.clone()),
                MergeValue::Expr(e) => MergeValue::Expr(map_expr(e, m)),
            };
            (k.clone(), nv)
        })
        .collect()
}

fn map_returning_item<M: AstMapper + ?Sized>(r: &ReturningItem, m: &mut M) -> ReturningItem {
    match r {
        ReturningItem::Expr { expr, alias } => ReturningItem::Expr {
            expr: map_expr(expr, m),
            alias: alias.clone(),
        },
        ReturningItem::Aliased { item, alias } => ReturningItem::Aliased {
            item: Box::new(map_returning_item(item, m)),
            alias: alias.clone(),
        },
        other => other.clone(),
    }
}

fn map_returning<M: AstMapper + ?Sized>(items: &[ReturningItem], m: &mut M) -> Vec<ReturningItem> {
    items.iter().map(|r| map_returning_item(r, m)).collect()
}

fn map_merge_returning_item<M: AstMapper + ?Sized>(
    r: &MergeReturningItem,
    m: &mut M,
) -> MergeReturningItem {
    match r {
        MergeReturningItem::Expr { expr, alias } => MergeReturningItem::Expr {
            expr: map_expr(expr, m),
            alias: alias.clone(),
        },
        MergeReturningItem::Aliased { item, alias } => MergeReturningItem::Aliased {
            item: Box::new(map_merge_returning_item(item, m)),
            alias: alias.clone(),
        },
        other => other.clone(),
    }
}

fn map_merge<M: AstMapper + ?Sized>(s: &MergeStmt, m: &mut M) -> MergeStmt {
    MergeStmt {
        target_schema: s.target_schema.clone(),
        target_table: s.target_table.clone(),
        source: match &s.source {
            MergeSource::Select(sub) => MergeSource::Select(Box::new(m.map_select_override(sub))),
            other => other.clone(),
        },
        on: s.on.clone(),
        on_never: s.on_never,
        target_filter: s.target_filter.as_ref().map(|e| map_expr(e, m)),
        clauses: s
            .clauses
            .iter()
            .map(|c| MergeClause {
                kind: c.kind,
                condition: c.condition.as_ref().map(|e| map_expr(e, m)),
                action: match &c.action {
                    MergeAction::Update { sets } => MergeAction::Update {
                        sets: map_merge_vals(sets, m),
                    },
                    MergeAction::Insert { columns } => MergeAction::Insert {
                        columns: map_merge_vals(columns, m),
                    },
                    MergeAction::Delete => MergeAction::Delete,
                    MergeAction::DoNothing => MergeAction::DoNothing,
                },
            })
            .collect(),
        returning: s
            .returning
            .iter()
            .map(|r| map_merge_returning_item(r, m))
            .collect(),
        tag: s.tag.clone(),
    }
}

pub(crate) fn map_query<M: AstMapper + ?Sized>(ast: &QueryAst, m: &mut M) -> QueryAst {
    if let Some(replaced) = m.map_query_override(ast) {
        return replaced;
    }
    match ast {
        QueryAst::Select(s) => QueryAst::Select(Box::new(m.map_select_override(s))),
        QueryAst::SetOp(s) => QueryAst::SetOp(Box::new(SetOpStmt {
            op: s.op,
            left: map_query(&s.left, m),
            right: map_query(&s.right, m),
            order_by: map_order_bys(&s.order_by, m),
            limit: s.limit,
            tag: s.tag.clone(),
        })),
        QueryAst::With(s) => QueryAst::With(Box::new(WithStmt {
            ctes: s
                .ctes
                .iter()
                .map(|c| CteDef {
                    base: map_query(&c.base, m),
                    recursive_step: c
                        .recursive_step
                        .as_ref()
                        .map(|(ua, st)| (*ua, map_query(st, m))),
                    ..c.clone()
                })
                .collect(),
            main: map_query(&s.main, m),
            tag: s.tag.clone(),
        })),
        QueryAst::Insert(s) => QueryAst::Insert(Box::new(InsertStmt {
            values: s.values.iter().map(|v| m.map_insert_value(v)).collect(),
            on_conflict: s.on_conflict.as_ref().map(|oc| map_on_conflict(oc, m)),
            returning: map_returning(&s.returning, m),
            ..(**s).clone()
        })),
        QueryAst::InsertMany(s) => QueryAst::InsertMany(s.clone()),
        QueryAst::InsertFromSelect(s) => {
            QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
                source: map_query(&s.source, m),
                on_conflict: s.on_conflict.as_ref().map(|oc| map_on_conflict(oc, m)),
                returning: map_returning(&s.returning, m),
                ..(**s).clone()
            }))
        }
        QueryAst::Update(s) => QueryAst::Update(Box::new(UpdateStmt {
            sets: map_update_sets(&s.sets, m),
            filter: s.filter.as_ref().map(|e| map_expr(e, m)),
            returning: map_returning(&s.returning, m),
            ..(**s).clone()
        })),
        QueryAst::Delete(s) => QueryAst::Delete(Box::new(DeleteStmt {
            filter: s.filter.as_ref().map(|e| map_expr(e, m)),
            returning: map_returning(&s.returning, m),
            ..(**s).clone()
        })),
        QueryAst::Merge(s) => QueryAst::Merge(Box::new(map_merge(s, m))),
        QueryAst::Truncate(s) => QueryAst::Truncate(s.clone()),
    }
}

#[cfg(test)]
mod tests {
    use pgdorm_ir::{PgType, Value};

    use crate::ast::{
        Expr, FuncExpr, FuncName, InsertManyStmt, OrderBy, ReturningItem, SelectColumn, SelectItem,
        SelectStmt, WindowSpec,
    };
    use crate::compose::QueryAst;
    use crate::coverage::extract::{
        expr_contains_aggregate, expr_contains_window, map_expr_leaves,
    };
    use crate::coverage::volatility::check_probe_safety;
    use crate::coverage::ProbeSkipReason;
    use crate::ddl_expr::collect_policy_subqueries;

    fn col(table: Option<&str>, name: &str) -> Expr {
        Expr::Column {
            table: table.map(str::to_owned),
            name: name.to_owned(),
        }
    }

    fn ob(expr: Expr) -> OrderBy {
        OrderBy {
            table: None,
            column: String::new(),
            descending: false,
            nulls_first: false,
            nulls_last: false,
            expr: Some(expr),
        }
    }

    fn simple_sub(table: &str, filter: Option<Expr>) -> SelectStmt {
        SelectStmt {
            schema: None,
            table: table.to_owned(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![SelectItem::Column(SelectColumn {
                table: None,
                name: "id".to_owned(),
            })],
            joins: Vec::new(),
            filter,
            group_by: Vec::new(),
            having: None,
            order_by: Vec::new(),
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        }
    }

    fn fn_expr(name: &str, args: Vec<Expr>) -> FuncExpr {
        FuncExpr {
            name: FuncName::known_builtin(Box::leak(name.to_owned().into_boxed_str())),
            args,
            distinct: false,
            order_by: Vec::new(),
            within_group: Vec::new(),
            filter: None,
            over: None,
        }
    }

    #[test]
    fn aggregate_and_window_finders_visit_all_func_clauses_and_skip_subqueries() {
        let count_star = Expr::Func(Box::new(fn_expr("count", vec![Expr::Star])));
        let mut row_num = fn_expr("row_number", Vec::new());
        row_num.over = Some(WindowSpec {
            partition_by: Vec::new(),
            order_by: vec![ob(count_star.clone())],
            frame: None,
        });
        assert!(expr_contains_aggregate(&Expr::Func(Box::new(row_num))));

        let sub_agg = Expr::ScalarSubquery(Box::new(SelectStmt {
            items: vec![SelectItem::Expr {
                expr: count_star,
                alias: None,
            }],
            ..simple_sub("t", None)
        }));
        assert!(!expr_contains_aggregate(&sub_agg));

        let mut win_fn = fn_expr("row_number", Vec::new());
        win_fn.over = Some(WindowSpec {
            partition_by: Vec::new(),
            order_by: Vec::new(),
            frame: None,
        });
        let mut agg_with_win_order = fn_expr("array_agg", vec![col(None, "x")]);
        agg_with_win_order.order_by = vec![ob(Expr::Func(Box::new(win_fn)))];
        assert!(expr_contains_window(&Expr::Func(Box::new(
            agg_with_win_order
        ))));
    }

    #[test]
    fn probe_safety_catches_omitted_default_in_order_by_and_returning_subquery() {
        let mut agg = fn_expr("array_agg", vec![col(None, "a")]);
        agg.order_by = vec![ob(col(None, "secret_id"))];
        let mk_stmt = |ret_expr: Expr| {
            QueryAst::InsertMany(Box::new(InsertManyStmt {
                schema: None,
                table: "item".to_owned(),
                columns: vec!["a".to_owned(), "secret_id".to_owned()],
                column_types: vec![PgType::Int4, PgType::Int4],
                column_arrays: vec![vec![Value::Int4(1)], vec![Value::Null]],
                column_defaults: vec![None, Some((vec![false], None))],
                on_conflict: None,
                returning: vec![ReturningItem::Expr {
                    expr: ret_expr,
                    alias: None,
                }],
                tag: None,
            }))
        };
        assert_eq!(
            check_probe_safety(&mk_stmt(Expr::Func(Box::new(agg)))),
            Err(ProbeSkipReason::UnsupportedSql(
                "insert_many_server_default:secret_id".to_owned()
            ))
        );
        let sub_expr = Expr::Exists {
            subquery: Box::new(simple_sub("other", Some(col(Some("item"), "secret_id")))),
            negated: false,
        };
        assert_eq!(
            check_probe_safety(&mk_stmt(sub_expr)),
            Err(ProbeSkipReason::UnsupportedSql(
                "insert_many_server_default:secret_id".to_owned()
            ))
        );
    }

    #[test]
    fn mapper_and_collectors_cover_eq_any_slot_and_func_order_by_and_over() {
        let slot_expr = Expr::EqAnySlot {
            expr: Box::new(col(None, "a")),
            name: "ids".to_owned(),
            elem_type: PgType::Int4,
        };
        let mapped_slot = map_expr_leaves(&slot_expr, &|e| match e {
            Expr::Column { name, .. } if name == "a" => Some(col(None, "b")),
            _ => None,
        });
        assert!(matches!(
            mapped_slot,
            Expr::EqAnySlot { expr, .. } if matches!(*expr, Expr::Column { ref name, .. } if name == "b")
        ));

        let mut f = fn_expr("array_agg", vec![col(Some("t1"), "a")]);
        f.order_by = vec![ob(col(Some("t2"), "b"))];
        f.within_group = vec![ob(col(Some("t3"), "c"))];
        f.over = Some(WindowSpec {
            partition_by: vec![col(Some("t4"), "d")],
            order_by: vec![ob(Expr::Exists {
                subquery: Box::new(simple_sub("audit_log", None)),
                negated: false,
            })],
            frame: None,
        });
        let f_expr = Expr::Func(Box::new(f));
        assert_eq!(f_expr.referenced_tables(), vec!["t1", "t2", "t3", "t4"]);

        let subs = collect_policy_subqueries(&f_expr);
        assert_eq!(subs.len(), 1);
        assert_eq!(subs[0].table, "audit_log");

        let mapped_f = map_expr_leaves(&f_expr, &|e| match e {
            Expr::Column { table, name } if name == "b" => Some(col(table.as_deref(), "b_renamed")),
            Expr::Column { table, name } if name == "d" => Some(col(table.as_deref(), "d_renamed")),
            _ => None,
        });
        assert_eq!(mapped_f.referenced_tables(), vec!["t1", "t2", "t3", "t4"]);
        if let Expr::Func(mf) = mapped_f {
            assert!(matches!(
                mf.order_by[0].expr.as_ref(),
                Some(Expr::Column { name, .. }) if name == "b_renamed"
            ));
            assert!(matches!(
                mf.over.as_ref().map(|w| &w.partition_by[0]),
                Some(Expr::Column { name, .. }) if name == "d_renamed"
            ));
        } else {
            panic!("expected Func");
        }
    }

    #[test]
    fn map_query_preserves_truncate() {
        struct IdentityMapper;
        impl crate::visit::AstMapper for IdentityMapper {}

        let ast = QueryAst::Truncate(Box::new(crate::ast::TruncateStmt {
            schema: Some("pg_temp".into()),
            table: "stage_buf".into(),
            tag: None,
        }));
        assert_eq!(crate::visit::map_query(&ast, &mut IdentityMapper), ast);
    }
}
