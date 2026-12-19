//! Expression, window-function, and window-frame SQL emission for `SqlWriter`.

use crate::ast::{BinOp, Expr, FrameBound, FuncExpr, WindowFrame, WindowSpec};
use crate::ddl::{qualify_table, quote_ident};
use crate::writer::{OrderQualify, SqlWriter};
use pgdorm_ir::Value;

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
            Expr::Exists { .. } | Expr::InSubquery { .. } | Expr::ScalarSubquery(_) => {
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

    fn write_between_expr(
        &mut self,
        parts: (&Expr, &Expr, &Expr),
        negated: bool,
        parent_prec: u8,
        qualify_tables: bool,
    ) {
        let (expr, low, high) = parts;
        self.with_parens(5 < parent_prec, |w| {
            w.write_expr(expr, 6, qualify_tables);
            w.sql.push_str(if negated {
                " NOT BETWEEN "
            } else {
                " BETWEEN "
            });
            w.write_expr(low, 6, qualify_tables);
            w.sql.push_str(" AND ");
            w.write_expr(high, 6, qualify_tables);
        });
    }

    fn write_like_escape_expr(
        &mut self,
        parts: (&Expr, &Expr, &Expr),
        flags: (bool, bool),
        parent_prec: u8,
        qualify_tables: bool,
    ) {
        let (expr, pattern, escape) = parts;
        let (negated, case_insensitive) = flags;
        self.with_parens(5 < parent_prec, |w| {
            w.write_expr(expr, 6, qualify_tables);
            w.sql.push_str(match (case_insensitive, negated) {
                (false, false) => " LIKE ",
                (false, true) => " NOT LIKE ",
                (true, false) => " ILIKE ",
                (true, true) => " NOT ILIKE ",
            });
            w.write_expr(pattern, 6, qualify_tables);
            w.sql.push_str(" ESCAPE ");
            w.write_expr(escape, 6, qualify_tables);
        });
    }

    fn write_eq_any_expr(
        &mut self,
        expr: &Expr,
        elem_type: &pgdorm_ir::PgType,
        values: &[Value],
        is_ne_all: bool,
        parent_prec: u8,
        qualify_tables: bool,
    ) {
        let op = match (is_ne_all, self.ddl_expr_root) {
            (true, true) => " <> ALL (",
            (true, false) => " <> ALL(",
            (false, true) => " = ANY (",
            (false, false) => " = ANY(",
        };
        self.with_parens(4 < parent_prec, |w| {
            w.write_expr(expr, 5, qualify_tables);
            w.sql.push_str(op);
            w.push_array_bind(
                Value::Array(elem_type.clone(), values.to_vec()),
                elem_type,
                None,
            );
            w.sql.push(')');
        });
    }

    fn write_in_list_expr(
        &mut self,
        expr: &Expr,
        list: &[Expr],
        negated: bool,
        parent_prec: u8,
        qualify_tables: bool,
    ) {
        self.with_parens(4 < parent_prec, |w| {
            w.write_expr(expr, 5, qualify_tables);
            w.sql.push_str(if negated { " NOT IN (" } else { " IN (" });
            w.write_sep(list, ", ", |w, item| w.write_expr(item, 0, qualify_tables));
            w.sql.push(')');
        });
    }

    fn write_binary_expr(
        &mut self,
        left: &Expr,
        op: &BinOp,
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
        let ddl_bool = self.ddl_expr_root && matches!(op, BinOp::And | BinOp::Or);
        let need_bool_parens = |e: &Expr| {
            !matches!(
                e.peel(),
                Expr::Column { .. } | Expr::Param { .. } | Expr::Func(_) | Expr::Exists { .. }
            )
        };
        self.with_parens(prec < parent_prec, |w| {
            if ddl_bool {
                w.with_parens(need_bool_parens(left), |w| {
                    w.write_expr(left, 0, qualify_tables)
                });
            } else {
                w.write_expr(left, left_prec, qualify_tables);
            }
            w.sql.push(' ');
            w.sql.push_str(op.as_sql());
            w.sql.push(' ');
            if ddl_bool {
                w.with_parens(need_bool_parens(right), |w| {
                    w.write_expr(right, 0, qualify_tables)
                });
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

    pub(crate) fn write_func_expr(&mut self, func: &FuncExpr, qualify_tables: bool) {
        if self.ddl_expr_root
            && (func.distinct
                || !func.order_by.is_empty()
                || !func.within_group.is_empty()
                || func.filter.is_some()
                || func.over.is_some())
        {
            self.record_inline_err(crate::ddl_expr::ddl_err(
                "window and aggregate clauses are not valid in DDL expressions",
            ));
            return;
        }
        let q = if qualify_tables {
            OrderQualify::Table
        } else {
            OrderQualify::None
        };
        self.sql.push_str(func.name.as_str());
        self.with_parens(true, |w| {
            if func.distinct {
                w.sql.push_str("DISTINCT ");
            }
            w.write_sep(&func.args, ", ", |w, arg| {
                w.write_expr(arg, 0, qualify_tables)
            });
            if !func.order_by.is_empty() {
                w.sql.push_str(" ORDER BY ");
                w.write_window_order_by(&func.order_by, q);
            }
        });
        if !func.within_group.is_empty() {
            self.sql.push_str(" WITHIN GROUP (ORDER BY ");
            self.write_window_order_by(&func.within_group, q);
            self.sql.push(')');
        }
        if let Some(pred) = func.filter.as_deref() {
            self.sql.push_str(" FILTER (WHERE ");
            self.write_expr(pred, 0, qualify_tables);
            self.sql.push(')');
        }
        if let Some(win) = func.over.as_ref() {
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

    fn write_frame_bound(&mut self, bound: &FrameBound) {
        match bound {
            FrameBound::UnboundedPreceding => self.sql.push_str("UNBOUNDED PRECEDING"),
            FrameBound::CurrentRow => self.sql.push_str("CURRENT ROW"),
            FrameBound::UnboundedFollowing => self.sql.push_str("UNBOUNDED FOLLOWING"),
            FrameBound::Preceding(n) => {
                self.sql.push_str(self.itoa_buf.format(*n));
                self.sql.push_str(" PRECEDING");
            }
            FrameBound::PrecedingValue(val, ty) => {
                self.push_param(val.clone(), ty.clone());
                self.sql.push_str(" PRECEDING");
            }
            FrameBound::Following(n) => {
                self.sql.push_str(self.itoa_buf.format(*n));
                self.sql.push_str(" FOLLOWING");
            }
            FrameBound::FollowingValue(val, ty) => {
                self.push_param(val.clone(), ty.clone());
                self.sql.push_str(" FOLLOWING");
            }
        }
    }

    pub(crate) fn write_currval(&mut self, schema: Option<&str>, table: &str, column: &str) {
        let rel = qualify_table(schema, table).replace('\'', "''");
        let col = column.replace('\'', "''");
        self.sql.push_str("currval(pg_get_serial_sequence('");
        self.sql.push_str(&rel);
        self.sql.push_str("', '");
        self.sql.push_str(&col);
        self.sql.push_str("'))");
    }

    fn write_window_frame(&mut self, frame: &WindowFrame) {
        self.sql.push_str(frame.units.as_sql());
        self.sql.push_str(match frame.end {
            Some(_) => " BETWEEN ",
            None => " ",
        });
        self.write_frame_bound(&frame.start);
        if let Some(end) = &frame.end {
            self.sql.push_str(" AND ");
            self.write_frame_bound(end);
        }
    }
}

#[cfg(test)]
mod currval_expr_tests {
    use crate::ast::{
        Expr, MergeAction, MergeClause, MergeMatchKind, MergeSource, MergeStmt, MergeValue,
        UpdateStmt, UpdateValue,
    };
    use crate::compose::QueryAst;
    use crate::coverage::nullability::{expr_can_be_null, NullabilityEnv};
    use crate::coverage::volatility::check_probe_safety;
    use crate::coverage::{compile_coverage_probe, ProbeSkipReason, SchemaNullability};
    use crate::ddl_expr::compile_ddl_expr;
    use crate::emit::{compile_merge, compile_update};

    #[test]
    fn currval_expr_emits_in_update_and_merge_and_rejects_ddl_and_probes() {
        let cv = Expr::Currval {
            schema: Some("core".to_owned()),
            table: "dormitory".to_owned(),
            column: "dormitory_id".to_owned(),
        };
        assert!(cv.referenced_tables().is_empty());
        assert!(compile_ddl_expr(&cv).is_err());

        let schema = SchemaNullability::default();
        let env = NullabilityEnv::for_table(&schema, Some("core"), "room", None);
        assert!(!expr_can_be_null(&cv, &env));

        let upd = UpdateStmt {
            schema: Some("core".to_owned()),
            table: "room".to_owned(),
            table_alias: None,
            sets: vec![("dormitory_id".to_owned(), UpdateValue::Expr(cv.clone()))],
            from: vec![],
            filter: Some(Expr::IsNotNull(Box::new(cv.clone()))),
            returning: vec![],
            tag: None,
            origin: None,
        };
        let compiled_upd = compile_update(&upd);
        assert!(compiled_upd.sql.contains(
            "SET dormitory_id = currval(pg_get_serial_sequence('core.dormitory', 'dormitory_id'))"
        ));
        assert!(compiled_upd.params.is_empty());

        let upd_ast = QueryAst::Update(Box::new(upd));
        assert_eq!(
            check_probe_safety(&upd_ast),
            Err(ProbeSkipReason::VolatileFunction("currval".to_owned()))
        );
        let probe = compile_coverage_probe(&upd_ast, &schema);
        assert!(probe.is_err());

        let mrg = MergeStmt {
            target_schema: Some("core".to_owned()),
            target_table: "room".to_owned(),
            source: MergeSource::Table {
                schema: Some("core".to_owned()),
                table: "room_feed".to_owned(),
                is_temp: false,
            },
            on: vec![("room_id".to_owned(), "room_id".to_owned())],
            on_never: false,
            clauses: vec![MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![("dormitory_id".to_owned(), MergeValue::Expr(cv))],
                },
            }],
            returning: vec![],
            target_filter: None,
            tag: None,
        };
        let compiled_mrg = compile_merge(&mrg);
        assert!(compiled_mrg.sql.contains(
            "dormitory_id = currval(pg_get_serial_sequence('core.dormitory', 'dormitory_id'))"
        ));
    }
}
