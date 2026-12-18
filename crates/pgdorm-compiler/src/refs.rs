//! Typed AST reference collectors (function names and column identifiers).

use crate::ast::{Expr, FromSource, GroupByItem, JoinCondition, OrderBy, SelectItem, SelectStmt};
use crate::compose::QueryAst;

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
    fn all<'a>(&mut self, it: impl IntoIterator<Item = &'a Expr>) {
        it.into_iter().for_each(|e| self.expr(e));
    }
    fn orders(&mut self, orders: &[OrderBy]) {
        self.all(orders.iter().filter_map(|o| o.expr.as_ref()));
    }
    fn select(&mut self, sel: &SelectStmt) {
        if let Some(FromSource::Function { func, .. }) = &sel.from_source {
            if self.funcs {
                self.push(func.name.as_str().to_ascii_lowercase());
            }
            self.all(func.args.iter().chain(func.filter.as_deref()));
            self.orders(&func.order_by);
            self.orders(&func.within_group);
            if let Some(w) = &func.over {
                self.all(&w.partition_by);
                self.orders(&w.order_by);
            }
        }
        sel.items.iter().for_each(|i| match i {
            SelectItem::Expr { expr, .. } => self.expr(expr),
            SelectItem::Distinct(es) => self.all(es),
            SelectItem::Column(_) => {}
        });
        for j in &sel.joins {
            if let JoinCondition::OnExpr(e) = &j.condition {
                self.expr(e);
            }
            self.all(&j.extra_filter);
            if let Some(sub) = j.lateral_subquery.as_deref() {
                self.query(sub);
            }
        }
        self.all(sel.filter.iter().chain(&sel.having));
        sel.group_by.iter().for_each(|g| match g {
            GroupByItem::Expr(e) => self.expr(e),
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => self.all(es),
            GroupByItem::GroupingSets(sets) => self.all(sets.iter().flatten()),
        });
        self.orders(&sel.order_by);
    }
    fn query(&mut self, ast: &QueryAst) {
        match ast {
            QueryAst::Select(sel) => self.select(sel),
            QueryAst::SetOp(op) => {
                self.query(&op.left);
                self.query(&op.right);
                self.orders(&op.order_by);
            }
            QueryAst::With(w) => {
                for cte in &w.ctes {
                    self.query(&cte.base);
                    if let Some((_, step)) = &cte.recursive_step {
                        self.query(step);
                    }
                }
                self.query(&w.main);
            }
            _ => {}
        }
    }
    fn expr(&mut self, expr: &Expr) {
        match expr {
            Expr::Column { name, .. } if !self.funcs => {
                self.push(name.clone());
            }
            Expr::Binary { left, right, .. }
            | Expr::AtTimeZone {
                expr: left,
                tz: right,
            } => {
                self.all([left.as_ref(), right.as_ref()]);
            }
            Expr::UnaryMinus(e)
            | Expr::EqAny { expr: e, .. }
            | Expr::EqAnySlot { expr: e, .. }
            | Expr::NeAll { expr: e, .. }
            | Expr::IsBool { expr: e, .. }
            | Expr::Collate { expr: e, .. }
            | Expr::IsNull(e)
            | Expr::IsNotNull(e)
            | Expr::Not(e)
            | Expr::Cast { expr: e, .. }
            | Expr::Extract { source: e, .. }
            | Expr::Annotated { expr: e, .. } => self.expr(e),
            Expr::InList { expr, list, .. } => self.all(std::iter::once(expr.as_ref()).chain(list)),
            Expr::Between {
                expr, low, high, ..
            }
            | Expr::LikeEscape {
                expr,
                pattern: low,
                escape: high,
                ..
            } => self.all([expr.as_ref(), low, high]),
            Expr::Case { whens, else_expr } => {
                self.all(
                    whens
                        .iter()
                        .flat_map(|(c, r)| [c, r])
                        .chain(else_expr.as_deref()),
                );
            }
            Expr::Tuple(items) => self.all(items),
            Expr::Func(f) => {
                if self.funcs {
                    self.push(f.name.as_str().to_ascii_lowercase());
                }
                self.all(f.args.iter().chain(f.filter.as_deref()));
                self.orders(&f.order_by);
                self.orders(&f.within_group);
                if let Some(w) = &f.over {
                    self.all(&w.partition_by);
                    self.orders(&w.order_by);
                }
            }
            Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) if self.funcs => {
                self.select(subquery);
            }
            Expr::InSubquery { expr, subquery, .. } => {
                self.expr(expr);
                if self.funcs {
                    self.select(subquery);
                }
            }
            _ => {}
        }
    }
}

pub fn referenced_functions(expr: &Expr) -> Vec<String> {
    let mut c = Collector {
        out: Vec::new(),
        funcs: true,
    };
    c.expr(expr);
    c.out
}
pub fn query_referenced_functions(ast: &QueryAst) -> Vec<String> {
    let mut c = Collector {
        out: Vec::new(),
        funcs: true,
    };
    c.query(ast);
    c.out
}
pub fn referenced_columns(expr: &Expr) -> Vec<String> {
    let mut c = Collector {
        out: Vec::new(),
        funcs: false,
    };
    c.expr(expr);
    c.out
}
