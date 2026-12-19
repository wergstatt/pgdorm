//! Typed AST reference collectors (function names and column identifiers).

use std::ops::ControlFlow;

use crate::ast::{Expr, SelectStmt};
use crate::compose::QueryAst;
use crate::coverage::builtins::lookup_builtin;
use crate::coverage::volatility::extract_sql_default_callees;
use crate::visit::{walk_expr, walk_query, AstVisitor, WalkAction};

struct Collector {
    out: Vec<String>,
    funcs: bool,
}

impl Collector {
    fn push(&mut self, item: String) {
        if !self.out.contains(&item) {
            self.out.push(item);
        }
    }
}

impl AstVisitor for Collector {
    type Break = ();

    fn visit_expr(&mut self, expr: &Expr) -> WalkAction {
        if let Expr::Column { name, .. } = expr {
            if !self.funcs {
                self.push(name.clone());
            }
        }
        WalkAction::Continue
    }

    fn visit_subquery(&mut self, _sub: &SelectStmt) -> WalkAction {
        if self.funcs {
            WalkAction::Continue
        } else {
            WalkAction::Skip
        }
    }

    fn visit_func_name(&mut self, name: &str) -> ControlFlow<()> {
        if self.funcs {
            self.push(name.to_ascii_lowercase());
        }
        ControlFlow::Continue(())
    }

    fn visit_insert_many_defaults(
        &mut self,
        defaults: &[Option<(Vec<bool>, Option<String>)>],
    ) -> ControlFlow<()> {
        if self.funcs {
            for (_, def_sql) in defaults.iter().flatten() {
                if let Some(sql) = def_sql {
                    for callee in extract_sql_default_callees(sql) {
                        self.push(callee);
                    }
                }
            }
        }
        ControlFlow::Continue(())
    }
}

pub fn referenced_functions(expr: &Expr) -> Vec<String> {
    let mut c = Collector {
        out: Vec::new(),
        funcs: true,
    };
    let _ = walk_expr(expr, &mut c);
    c.out
}
pub fn query_referenced_functions(ast: &QueryAst) -> Vec<String> {
    let mut c = Collector {
        out: Vec::new(),
        funcs: true,
    };
    let _ = walk_query(ast, &mut c);
    c.out
}

/// Return sorted, deduplicated non-builtin function names referenced anywhere in `ast`.
pub fn query_unknown_func_names(ast: &QueryAst) -> Vec<String> {
    let mut names: Vec<String> = query_referenced_functions(ast)
        .into_iter()
        .filter(|name| lookup_builtin(name).is_none())
        .collect();
    names.sort();
    names.dedup();
    names
}
pub fn referenced_columns(expr: &Expr) -> Vec<String> {
    let mut c = Collector {
        out: Vec::new(),
        funcs: false,
    };
    let _ = walk_expr(expr, &mut c);
    c.out
}
