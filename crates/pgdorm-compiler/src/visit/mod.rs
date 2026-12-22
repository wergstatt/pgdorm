//! Shared recursive traversal and mapping over `Expr`, `SelectStmt`, and `QueryAst`.

use std::ops::ControlFlow;

use crate::ast::{Expr, OrderBy, SelectStmt};
use crate::compose::QueryAst;

mod map;
mod walk;

#[cfg(test)]
mod tests;

pub(crate) use map::{map_expr, map_query, map_select, AstMapper};
pub(crate) use walk::{
    walk_expr, walk_exprs, walk_opt_expr, walk_order_bys, walk_query, walk_select,
    walk_select_clauses,
};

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
