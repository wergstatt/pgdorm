//! Outer-column correlation detection for subqueries and lateral sources.

use std::collections::HashSet;

use crate::ast::{Expr, FromSource, GroupByItem, JoinCondition, OrderBy, SelectItem, SelectStmt};
use crate::compose::QueryAst;
use crate::coverage::nullability::NullabilityEnv;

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
