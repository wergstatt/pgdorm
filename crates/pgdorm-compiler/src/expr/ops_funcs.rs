//! Operators, predicates, function calls, and window specifications for `SqlWriter`.

use crate::ast::{BinOp, Expr, FrameBound, FuncExpr, WindowFrame, WindowSpec};
use crate::ddl::qualify_table;
use crate::writer::{OrderQualify, SqlWriter};
use pgdorm_ir::Value;

impl SqlWriter {
    pub(super) fn write_between_expr(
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

    pub(super) fn write_like_escape_expr(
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

    pub(super) fn write_eq_any_expr(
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

    pub(super) fn write_in_list_expr(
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

    pub(super) fn write_binary_expr(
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
                Expr::Column { .. }
                    | Expr::Param { .. }
                    | Expr::Func(_)
                    | Expr::SqlKeyword(_)
                    | Expr::Exists { .. }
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

    pub(super) fn write_case_expr(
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
