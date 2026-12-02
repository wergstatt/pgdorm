//! Expression, window-function, and window-frame SQL emission for `SqlWriter`.

use crate::ast::{validate_func_name, BinOp, Expr, FrameBound, OrderBy, WindowFrame, WindowSpec};
use crate::ddl::quote_ident;
use crate::writer::{OrderQualify, SqlWriter};
use pgdorm_ir::Value;

impl SqlWriter {
    pub(crate) fn write_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        match expr {
            Expr::Column { table, name } => {
                if let (true, Some(t)) = (qualify_tables, table) {
                    self.sql.push_str(&quote_ident(t));
                    self.sql.push('.');
                }
                self.sql.push_str(&quote_ident(name));
            }
            Expr::Param { value, pg_type } => self.push_param(value.clone(), pg_type.clone()),
            Expr::ParamSlot { name, pg_type } => {
                self.push_param_slot(name.clone(), pg_type.clone())
            }
            Expr::Binary { left, op, right } => {
                self.write_binary_expr(left, *op, right, parent_prec, qualify_tables);
            }
            Expr::EqAny {
                expr: e,
                elem_type,
                values,
            }
            | Expr::NeAll {
                expr: e,
                elem_type,
                values,
            } => {
                let op = if matches!(expr, Expr::NeAll { .. }) {
                    " <> ALL("
                } else {
                    " = ANY("
                };
                self.with_parens(4 < parent_prec, |w| {
                    w.write_expr(e, 5, qualify_tables);
                    w.sql.push_str(op);
                    w.push_array_bind(
                        Value::Array(elem_type.clone(), values.clone()),
                        elem_type,
                        None,
                    );
                    w.sql.push(')');
                });
            }
            Expr::EqAnySlot {
                expr: e,
                name,
                elem_type,
            } => self.with_parens(4 < parent_prec, |w| {
                w.write_expr(e, 5, qualify_tables);
                w.sql.push_str(" = ANY(");
                w.push_array_bind(Value::Null, elem_type, Some(name.clone()));
                w.sql.push(')');
            }),
            Expr::Case { whens, else_expr } => {
                self.write_case_expr(whens, else_expr.as_deref(), qualify_tables);
            }
            Expr::Star => self.sql.push('*'),
            Expr::Tuple(items) => self.with_parens(true, |w| {
                w.write_sep(items, ", ", |w, item| w.write_expr(item, 0, qualify_tables));
            }),
            Expr::Excluded(col) => {
                self.push_str("EXCLUDED.");
                self.sql.push_str(&quote_ident(col));
            }
            Expr::TableRow(table) => self.sql.push_str(&quote_ident(table)),
            Expr::Func {
                name,
                args,
                distinct,
                order_by,
                within_group,
                filter,
                over,
            } => self.write_func_expr(
                name,
                args,
                *distinct,
                (order_by, within_group),
                (filter.as_deref(), over.as_ref()),
                qualify_tables,
            ),
            Expr::Between { .. }
            | Expr::IsBool { .. }
            | Expr::Exists { .. }
            | Expr::InSubquery { .. }
            | Expr::ScalarSubquery(_)
            | Expr::Collate { .. }
            | Expr::AtTimeZone { .. }
            | Expr::IsNull(_)
            | Expr::IsNotNull(_)
            | Expr::Not(_)
            | Expr::Cast { .. }
            | Expr::Extract { .. } => self.write_predicate_expr(expr, parent_prec, qualify_tables),
        }
    }

    fn write_predicate_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        match expr {
            Expr::Between {
                expr,
                low,
                high,
                negated,
            } => self.with_parens(5 < parent_prec, |w| {
                w.write_expr(expr, 6, qualify_tables);
                w.sql.push_str(if *negated {
                    " NOT BETWEEN "
                } else {
                    " BETWEEN "
                });
                w.write_expr(low, 6, qualify_tables);
                w.sql.push_str(" AND ");
                w.write_expr(high, 6, qualify_tables);
            }),
            Expr::IsBool {
                expr,
                expected,
                negated,
            } => self.with_parens(3 < parent_prec, |w| {
                w.write_expr(expr, 4, qualify_tables);
                w.sql.push_str(match (expected, negated) {
                    (true, false) => " IS TRUE",
                    (false, false) => " IS FALSE",
                    (true, true) => " IS NOT TRUE",
                    (false, true) => " IS NOT FALSE",
                });
            }),
            Expr::Exists { subquery, negated } => {
                self.sql
                    .push_str(if *negated { "NOT EXISTS (" } else { "EXISTS (" });
                crate::emit::write_select_subquery(self, subquery, true);
                self.sql.push(')');
            }
            Expr::InSubquery {
                expr,
                subquery,
                negated,
            } => self.with_parens(4 < parent_prec, |w| {
                w.write_expr(expr, 5, qualify_tables);
                w.sql.push_str(if *negated { " NOT IN (" } else { " IN (" });
                crate::emit::write_select_subquery(w, subquery, false);
                w.sql.push(')');
            }),
            Expr::ScalarSubquery(subquery) => {
                self.with_parens(true, |w| {
                    crate::emit::write_select_subquery(w, subquery, false)
                });
            }
            Expr::Collate { expr, collation } => self.with_parens(9 < parent_prec, |w| {
                w.write_expr(expr, 9, qualify_tables);
                w.sql.push_str(" COLLATE ");
                w.sql.push_str(&quote_ident(collation));
            }),
            Expr::AtTimeZone { expr, tz } => self.with_parens(9 < parent_prec, |w| {
                w.write_expr(expr, 9, qualify_tables);
                w.sql.push_str(" AT TIME ZONE ");
                w.write_expr(tz, 9, qualify_tables);
            }),
            Expr::IsNull(inner) | Expr::IsNotNull(inner) => {
                self.write_expr(inner, 4, qualify_tables);
                self.sql.push_str(if matches!(expr, Expr::IsNull(_)) {
                    " IS NULL"
                } else {
                    " IS NOT NULL"
                });
            }
            Expr::Not(inner) => {
                self.sql.push_str("NOT ");
                self.with_parens(true, |w| w.write_expr(inner, 0, qualify_tables));
            }
            Expr::Cast { expr, pg_type } => {
                self.sql.push_str("CAST(");
                self.write_expr(expr, 0, qualify_tables);
                self.sql.push_str(" AS ");
                self.sql.push_str(&pg_type.sql_name());
                self.sql.push(')');
            }
            Expr::Extract { field, source } => {
                self.sql.push_str("EXTRACT(");
                self.sql.push_str(field);
                self.sql.push_str(" FROM ");
                self.write_expr(source, 0, qualify_tables);
                self.sql.push(')');
            }
            _ => unreachable!("non-predicate Expr routed to write_predicate_expr"),
        }
    }

    fn write_binary_expr(
        &mut self,
        left: &Expr,
        op: BinOp,
        right: &Expr,
        parent_prec: u8,
        qualify_tables: bool,
    ) {
        let prec = op.precedence();
        let left_prec = if op.is_non_associative() {
            prec + 1
        } else {
            prec
        };
        self.with_parens(prec < parent_prec, |w| {
            w.write_expr(left, left_prec, qualify_tables);
            w.sql.push(' ');
            w.sql.push_str(op.as_sql());
            w.sql.push(' ');
            if matches!(op, BinOp::JsonPathExists) {
                w.sql.push_str("CAST(");
                w.write_expr(right, 0, qualify_tables);
                w.sql.push_str(" AS JSONPATH)");
            } else {
                w.write_expr(right, prec + 1, qualify_tables);
            }
        });
    }

    fn write_case_expr(
        &mut self,
        whens: &[(Expr, Expr)],
        else_expr: Option<&Expr>,
        qualify_tables: bool,
    ) {
        self.sql.push_str("CASE");
        for (cond, res) in whens {
            self.sql.push_str(" WHEN ");
            self.write_expr(cond, 0, qualify_tables);
            self.sql.push_str(" THEN ");
            self.write_expr(res, 0, qualify_tables);
        }
        if let Some(el) = else_expr {
            self.sql.push_str(" ELSE ");
            self.write_expr(el, 0, qualify_tables);
        }
        self.sql.push_str(" END");
    }

    fn write_func_expr(
        &mut self,
        name: &str,
        args: &[Expr],
        distinct: bool,
        ordering: (&[OrderBy], &[OrderBy]),
        clauses: (Option<&Expr>, Option<&WindowSpec>),
        qualify_tables: bool,
    ) {
        if let Err(err) = validate_func_name(name) {
            panic!("invalid func name {name:?}: {err}");
        }
        let (order_by, within_group) = ordering;
        let (filter, over) = clauses;
        let q = if qualify_tables {
            OrderQualify::Table
        } else {
            OrderQualify::None
        };
        self.sql.push_str(name);
        self.with_parens(true, |w| {
            if distinct {
                w.sql.push_str("DISTINCT ");
            }
            w.write_sep(args, ", ", |w, arg| w.write_expr(arg, 0, qualify_tables));
            if !order_by.is_empty() {
                w.sql.push_str(" ORDER BY ");
                w.write_window_order_by(order_by, q);
            }
        });
        if !within_group.is_empty() {
            self.sql.push_str(" WITHIN GROUP (ORDER BY ");
            self.write_window_order_by(within_group, q);
            self.sql.push(')');
        }
        if let Some(pred) = filter {
            self.sql.push_str(" FILTER (WHERE ");
            self.write_expr(pred, 0, qualify_tables);
            self.sql.push(')');
        }
        if let Some(win) = over {
            self.write_window_spec(win, qualify_tables);
        }
    }

    fn write_window_spec(&mut self, win: &WindowSpec, qualify_tables: bool) {
        self.sql.push_str(" OVER (");
        let mut need_space = false;
        if !win.partition_by.is_empty() {
            self.sql.push_str("PARTITION BY ");
            self.write_sep(&win.partition_by, ", ", |w, pe| {
                w.write_expr(pe, 0, qualify_tables)
            });
            need_space = true;
        }
        if !win.order_by.is_empty() {
            if need_space {
                self.sql.push(' ');
            }
            self.sql.push_str("ORDER BY ");
            let q = if qualify_tables {
                OrderQualify::Table
            } else {
                OrderQualify::None
            };
            self.write_window_order_by(&win.order_by, q);
            need_space = true;
        }
        if let Some(frame) = &win.frame {
            if need_space {
                self.sql.push(' ');
            }
            self.write_window_frame(frame);
        }
        self.sql.push(')');
    }

    fn write_frame_bound(&mut self, bound: FrameBound) {
        match bound {
            FrameBound::UnboundedPreceding => self.sql.push_str("UNBOUNDED PRECEDING"),
            FrameBound::CurrentRow => self.sql.push_str("CURRENT ROW"),
            FrameBound::UnboundedFollowing => self.sql.push_str("UNBOUNDED FOLLOWING"),
            FrameBound::Preceding(n) | FrameBound::Following(n) => {
                self.sql.push_str(self.itoa_buf.format(n));
                let suf = if matches!(bound, FrameBound::Preceding(_)) {
                    " PRECEDING"
                } else {
                    " FOLLOWING"
                };
                self.sql.push_str(suf);
            }
        }
    }

    fn write_window_frame(&mut self, frame: &WindowFrame) {
        self.sql.push_str(frame.units.as_sql());
        self.sql.push_str(if frame.end.is_some() {
            " BETWEEN "
        } else {
            " "
        });
        self.write_frame_bound(frame.start);
        if let Some(end) = frame.end {
            self.sql.push_str(" AND ");
            self.write_frame_bound(end);
        }
    }
}
