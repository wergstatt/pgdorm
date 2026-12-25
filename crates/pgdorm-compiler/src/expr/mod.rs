//! Expression, window-function, and window-frame SQL emission for `SqlWriter`.

use crate::ast::Expr;
use crate::ddl::quote_ident;
use crate::writer::SqlWriter;
use pgdorm_ir::Value;

mod ops_funcs;
#[cfg(test)]
mod tests;

impl SqlWriter {
    fn try_write_cached_group_expr(
        &mut self,
        expr: &Expr,
        parent_prec: u8,
        qualify_tables: bool,
    ) -> bool {
        let Some(pos) = self
            .group_by_cache
            .iter()
            .position(|(ge, _)| ge.peel() == expr)
        else {
            return false;
        };
        if let Some(rendered) = self.group_by_cache[pos].1.clone() {
            self.with_parens(parent_prec > 0, |w| w.push_str(&rendered));
            return true;
        }
        let saved = std::mem::take(&mut self.group_by_cache);
        let start = self.sql.len();
        self.write_expr(expr, 0, qualify_tables);
        let rendered = self.sql[start..].to_owned();
        self.group_by_cache = saved;
        self.group_by_cache[pos].1 = Some(rendered);
        if parent_prec > 0 {
            self.sql.insert(start, '(');
            self.sql.push(')');
        }
        true
    }

    fn reject_inline(&mut self, ddl_msg: &str, policy_msg: &str) -> bool {
        if !self.inline_literals {
            return false;
        }
        self.record_inline_err(crate::ddl_expr::ddl_err(if self.strict_ddl {
            ddl_msg
        } else {
            policy_msg
        }));
        true
    }

    fn reject_ddl_root(&mut self, msg: &str) -> bool {
        if !self.ddl_expr_root {
            return false;
        }
        self.record_inline_err(crate::ddl_expr::ddl_err(msg));
        true
    }

    pub(crate) fn write_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        if let Expr::Annotated { expr: inner, .. } = expr {
            self.write_expr(inner, parent_prec, qualify_tables);
            return;
        }
        if self.try_write_cached_group_expr(expr, parent_prec, qualify_tables) {
            return;
        }
        match expr {
            Expr::Column { table, name } => {
                if self.ddl_expr_root {
                    self.sql.push_str(&quote_ident(name));
                } else {
                    self.write_column_expr(table.as_deref(), name, qualify_tables);
                }
            }
            Expr::Param { value, pg_type } => self.push_param(value.clone(), pg_type.clone()),
            Expr::ParamSlot { name, pg_type } => {
                if !self.reject_slot_inline() {
                    self.push_param_slot(name.clone(), pg_type.clone());
                }
            }
            Expr::Null => self.sql.push_str("NULL"),
            Expr::SqlKeyword(kw) => self.sql.push_str(kw.as_sql()),
            Expr::QualifiedStar(tbl) => self.write_whole_row_or_star(Some(tbl), true),
            Expr::Binary { left, op, right } => {
                self.write_binary_expr(left, op, right, parent_prec, qualify_tables);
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
            } => self.write_eq_any_expr(
                e,
                elem_type,
                values,
                matches!(expr, Expr::NeAll { .. }),
                parent_prec,
                qualify_tables,
            ),
            Expr::EqAnySlot {
                expr: e,
                name,
                elem_type,
            } => {
                if !self.reject_slot_inline() {
                    self.with_parens(4 < parent_prec, |w| {
                        w.write_expr(e, 5, qualify_tables);
                        w.sql.push_str(" = ANY(");
                        w.push_array_bind(Value::Null, elem_type, Some(name.clone()));
                        w.sql.push(')');
                    });
                }
            }
            Expr::Case { whens, else_expr } => {
                self.write_case_expr(whens, else_expr.as_deref(), qualify_tables);
            }
            Expr::Star => self.write_whole_row_or_star(None, false),
            Expr::Tuple(items) => self.with_parens(true, |w| {
                w.write_sep(items, ", ", |w, item| w.write_expr(item, 0, qualify_tables));
            }),
            Expr::Excluded(col) => {
                if !self.reject_inline(
                    "EXCLUDED references are not valid in DDL expressions",
                    "EXCLUDED references are not valid in RLS policy expressions",
                ) {
                    self.push_str("EXCLUDED.");
                    self.sql.push_str(&quote_ident(col));
                }
            }
            Expr::TableRow(table) => self.write_whole_row_or_star(Some(table), false),
            Expr::Func(func) => self.write_func_expr(func, qualify_tables),
            Expr::Annotated { .. } => unreachable!("Expr::Annotated unwrapped at write_expr entry"),
            _ => self.write_predicate_expr(expr, parent_prec, qualify_tables),
        }
    }

    fn reject_slot_inline(&mut self) -> bool {
        self.reject_inline(
            "parameter slots ($N) are not valid in DDL expressions",
            "parameter slots ($N) are not valid in RLS policy expressions",
        )
    }

    fn write_whole_row_or_star(&mut self, table: Option<&str>, with_dot_star: bool) {
        if self.reject_ddl_root("whole-row or * references are not valid in DDL expressions") {
            return;
        }
        match (table, with_dot_star) {
            (Some(tbl), true) => {
                self.sql.push_str(&quote_ident(tbl));
                self.sql.push_str(".*");
            }
            (Some(tbl), false) => self.sql.push_str(&quote_ident(tbl)),
            (None, _) => self.sql.push('*'),
        }
    }

    fn write_column_expr(&mut self, table: Option<&str>, name: &str, qualify_tables: bool) {
        if let (true, Some(t)) = (qualify_tables, table) {
            let eff = self
                .table_aliases
                .iter()
                .find_map(|(orig, alias)| (orig == t).then_some(*alias))
                .unwrap_or(t);
            if self.inline_literals {
                crate::ddl_expr::push_table_qualifier(&mut self.sql, eff);
            } else {
                self.sql.push_str(&quote_ident(eff));
            }
            self.sql.push('.');
        }
        self.sql.push_str(&quote_ident(name));
    }

    fn write_predicate_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        match expr {
            Expr::Between {
                expr,
                low,
                high,
                negated,
            } => self.write_between_expr((expr, low, high), *negated, parent_prec, qualify_tables),
            Expr::LikeEscape {
                expr,
                pattern,
                escape,
                negated,
                case_insensitive,
            } => self.write_like_escape_expr(
                (expr, pattern, escape),
                (*negated, *case_insensitive),
                parent_prec,
                qualify_tables,
            ),
            Expr::IsBool {
                expr,
                expected,
                negated,
            } => self.with_parens(3 < parent_prec, |w| {
                w.write_expr(expr, 4, qualify_tables);
                w.sql.push_str(match (*expected, *negated) {
                    (true, false) => " IS TRUE",
                    (false, false) => " IS FALSE",
                    (true, true) => " IS NOT TRUE",
                    (false, true) => " IS NOT FALSE",
                });
            }),
            Expr::Exists { .. }
            | Expr::InSubquery { .. }
            | Expr::EqAnyArraySubquery { .. }
            | Expr::ScalarSubquery(_) => {
                self.write_subquery_expr(expr, parent_prec, qualify_tables);
            }
            Expr::Collate { .. } | Expr::AtTimeZone { .. } => {
                self.write_postfix_expr(expr, parent_prec, qualify_tables);
            }
            Expr::IsNull(inner) | Expr::IsNotNull(inner) => {
                let suffix = if matches!(expr, Expr::IsNull(_)) {
                    " IS NULL"
                } else {
                    " IS NOT NULL"
                };
                self.with_parens(!self.ddl_expr_root && 3 < parent_prec, |w| {
                    w.write_expr(inner, 4, qualify_tables);
                    w.sql.push_str(suffix);
                });
            }
            Expr::Not(inner) => self.with_parens(!self.ddl_expr_root && 2 < parent_prec, |w| {
                w.sql.push_str("NOT ");
                w.with_parens(true, |w| w.write_expr(inner, 0, qualify_tables));
            }),
            Expr::UnaryMinus(inner) => self.with_parens(9 < parent_prec, |w| {
                w.sql.push('-');
                w.write_expr(inner, 10, qualify_tables);
            }),
            Expr::InList {
                expr: e,
                list,
                negated,
            } => self.write_in_list_expr(e, list, *negated, parent_prec, qualify_tables),
            Expr::Cast { expr, pg_type } => {
                self.sql.push_str("cast(");
                self.write_expr(expr, 0, qualify_tables);
                self.sql.push_str(" AS ");
                self.sql.push_str(&pg_type.sql_name());
                self.sql.push(')');
            }
            Expr::Extract { field, source } => {
                self.sql.push_str("extract(");
                self.sql.push_str(field.as_sql());
                self.sql.push_str(" FROM ");
                self.write_expr(source, 0, qualify_tables);
                self.sql.push(')');
            }
            Expr::Currval {
                schema,
                table,
                column,
            } => {
                if !self.reject_inline(
                    "currval(...) is not valid in DDL expressions",
                    "currval(...) is not valid in RLS policy expressions",
                ) {
                    self.write_currval(schema.as_deref(), table, column);
                }
            }
            _ => unreachable!("non-predicate Expr routed to write_predicate_expr"),
        }
    }

    fn write_postfix_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        let min_prec = if self.ddl_expr_root { 9 } else { 5 };
        self.with_parens(min_prec < parent_prec, |w| match expr {
            Expr::Collate { expr, collation } => {
                w.write_expr(expr, 9, qualify_tables);
                w.sql.push_str(" COLLATE ");
                w.sql.push_str(&quote_ident(collation));
            }
            Expr::AtTimeZone { expr, tz } => {
                w.write_expr(expr, 9, qualify_tables);
                w.sql.push_str(" AT TIME ZONE ");
                w.write_expr(tz, 9, qualify_tables);
            }
            _ => unreachable!("non-postfix Expr routed to write_postfix_expr"),
        });
    }

    fn write_subquery_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        if self.strict_ddl {
            self.record_inline_err(crate::ddl_expr::ddl_err(
                "subqueries are not valid in DDL expressions",
            ));
            return;
        }
        let prev_root = std::mem::replace(&mut self.ddl_expr_root, false);
        match expr {
            Expr::Exists { subquery, negated } => {
                let prev_schema = if self.inline_literals {
                    self.replace_default_schema(subquery.schema.clone())
                } else {
                    self.default_schema.clone()
                };
                self.push_str(if *negated { "NOT EXISTS " } else { "EXISTS " });
                self.with_indented_parens(|w| {
                    crate::emit::write_select_subquery(w, subquery, true)
                });
                if self.inline_literals {
                    self.default_schema = prev_schema;
                }
            }
            Expr::InSubquery {
                expr,
                subquery,
                negated,
            } => self.with_parens(4 < parent_prec, |w| {
                w.ddl_expr_root = prev_root;
                w.write_expr(expr, 5, qualify_tables);
                w.ddl_expr_root = false;
                let prev_schema = if w.inline_literals {
                    w.replace_default_schema(subquery.schema.clone())
                } else {
                    w.default_schema.clone()
                };
                w.push_str(if *negated { " NOT IN " } else { " IN " });
                w.with_indented_parens(|w| crate::emit::write_select_subquery(w, subquery, false));
                if w.inline_literals {
                    w.default_schema = prev_schema;
                }
            }),
            Expr::EqAnyArraySubquery { expr, subquery } => self.with_parens(4 < parent_prec, |w| {
                w.ddl_expr_root = prev_root;
                w.write_expr(expr, 5, qualify_tables);
                w.ddl_expr_root = false;
                let prev_schema = if w.inline_literals {
                    w.replace_default_schema(subquery.schema.clone())
                } else {
                    w.default_schema.clone()
                };
                w.push_str(" = ANY (ARRAY ");
                w.with_indented_parens(|w| crate::emit::write_select_subquery(w, subquery, false));
                w.push_str(")");
                if w.inline_literals {
                    w.default_schema = prev_schema;
                }
            }),
            Expr::ScalarSubquery(subquery) => {
                let prev_schema = if self.inline_literals {
                    self.replace_default_schema(subquery.schema.clone())
                } else {
                    self.default_schema.clone()
                };
                self.with_indented_parens(|w| {
                    crate::emit::write_select_subquery(w, subquery, false)
                });
                if self.inline_literals {
                    self.default_schema = prev_schema;
                }
            }
            _ => unreachable!("non-subquery Expr routed to write_subquery_expr"),
        }
        self.ddl_expr_root = prev_root;
    }
}
