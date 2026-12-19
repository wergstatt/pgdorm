//! Top-down AST rewriting helpers over `Expr`, `SelectStmt`, and `QueryAst`.

use crate::ast::{
    DeleteStmt, Expr, FromSource, FuncExpr, GroupByItem, InsertFromSelectStmt, InsertStmt,
    InsertValue, JoinClause, JoinCondition, MergeAction, MergeClause, MergeReturningItem,
    MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction, OrderBy, ReturningItem,
    SelectItem, SelectStmt, UpdateStmt, UpdateValue, WindowSpec,
};
use crate::compose::{CteDef, QueryAst, SetOpStmt, WithStmt};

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
