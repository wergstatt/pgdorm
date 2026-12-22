//! Typed AST reference collectors (function names and column identifiers).

use std::ops::ControlFlow;

use crate::ast::{BinOp, Expr, SelectStmt};
use crate::compose::{QueryAst, SetOpStmt, WithStmt};
use crate::coverage::builtins::lookup_builtin;
use crate::coverage::volatility::extract_sql_default_callees;
use crate::visit::{walk_expr, walk_order_bys, walk_query, walk_select, AstVisitor, WalkAction};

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

struct RetrySafetyChecker;

impl AstVisitor for RetrySafetyChecker {
    type Break = ();

    fn visit_query(&mut self, ast: &QueryAst) -> WalkAction<()> {
        match ast {
            QueryAst::Select(_) | QueryAst::SetOp(_) | QueryAst::With(_) => WalkAction::Continue,
            _ => WalkAction::Break(()),
        }
    }

    fn visit_select(&mut self, stmt: &SelectStmt) -> WalkAction<()> {
        if stmt.for_lock.is_some() {
            return WalkAction::Break(());
        }
        WalkAction::Continue
    }

    fn visit_subquery(&mut self, _sub: &SelectStmt) -> WalkAction<()> {
        WalkAction::Continue
    }

    fn visit_func_name(&mut self, name: &str) -> ControlFlow<()> {
        if lookup_builtin(name).is_some() {
            ControlFlow::Continue(())
        } else {
            ControlFlow::Break(())
        }
    }
}

/// Return `true` iff `ast` is a pure read-only query with no row locking, no writable CTEs,
/// and no volatile, session-mutating, or unknown functions — safe to auto-retry on a dead socket.
pub fn is_query_ast_retry_safe(ast: &QueryAst) -> bool {
    walk_query(ast, &mut RetrySafetyChecker).is_continue()
}

pub(crate) fn is_select_retry_safe(stmt: &SelectStmt) -> bool {
    walk_select(stmt, &mut RetrySafetyChecker).is_continue()
}

pub(crate) fn is_set_op_retry_safe(stmt: &SetOpStmt) -> bool {
    let mut c = RetrySafetyChecker;
    walk_query(&stmt.left, &mut c).is_continue()
        && walk_query(&stmt.right, &mut c).is_continue()
        && walk_order_bys(&stmt.order_by, &mut c).is_continue()
}

pub(crate) fn is_with_retry_safe(stmt: &WithStmt) -> bool {
    let mut c = RetrySafetyChecker;
    for cte in &stmt.ctes {
        if walk_query(&cte.base, &mut c).is_break() {
            return false;
        }
        if let Some((_, step)) = &cte.recursive_step {
            if walk_query(step, &mut c).is_break() {
                return false;
            }
        }
    }
    walk_query(&stmt.main, &mut c).is_continue()
}

fn is_scalar_eq_rhs(expr: &Expr) -> bool {
    match expr {
        Expr::Param { value, .. } => !matches!(value, pgdorm_ir::Value::Null),
        Expr::ParamSlot { .. } => true,
        Expr::SqlKeyword(kw) => !kw.can_be_null(),
        Expr::Cast { expr, .. } | Expr::Annotated { expr, .. } => is_scalar_eq_rhs(expr),
        _ => false,
    }
}

fn col_matching_table<'a>(expr: &'a Expr, table: &str) -> Option<&'a str> {
    match expr {
        Expr::Column {
            table: col_tbl,
            name,
        } if col_tbl.is_none() || col_tbl.as_deref() == Some(table) => Some(name.as_str()),
        Expr::Annotated { expr, .. } => col_matching_table(expr, table),
        _ => None,
    }
}

/// Collect columns of `table` constrained by a top-level `AND`-conjunction of `col = <non-null scalar>`
/// predicates (safe for proving single-row `UPDATE`/`DELETE` cardinality against unique keys).
pub fn expr_equality_bound_columns(expr: &Expr, table: &str) -> Vec<String> {
    fn walk(e: &Expr, table: &str, out: &mut Vec<String>) {
        match e {
            Expr::Annotated { expr, .. } => walk(expr, table, out),
            Expr::Binary {
                op: BinOp::And,
                left,
                right,
            } => {
                walk(left, table, out);
                walk(right, table, out);
            }
            Expr::Binary {
                op: BinOp::Eq,
                left,
                right,
            } => {
                if let Some(c) = col_matching_table(left, table).filter(|_| is_scalar_eq_rhs(right))
                {
                    out.push(c.to_owned());
                } else if let Some(c) =
                    col_matching_table(right, table).filter(|_| is_scalar_eq_rhs(left))
                {
                    out.push(c.to_owned());
                }
            }
            _ => {}
        }
    }
    let mut out = Vec::new();
    walk(expr, table, &mut out);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::{
        FuncExpr, FuncName, InsertStmt, LockMode, OnConflict, OnConflictAction, RowLock,
        RowLockWait, SelectColumn, SelectItem,
    };
    use crate::compose::{compile_set_op, compile_with_ctes, CteDef, SetOpKind};
    use crate::emit::{compile_insert, compile_select, validate_on_conflict, wrap_server_json};
    use pgdorm_ir::{PgType, Value};

    fn base_select() -> SelectStmt {
        SelectStmt {
            schema: None,
            table: "guest".into(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![SelectItem::Column(SelectColumn {
                table: None,
                name: "guest_id".into(),
            })],
            joins: vec![],
            filter: None,
            group_by: vec![],
            having: None,
            order_by: vec![],
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        }
    }

    #[test]
    fn retry_safety_classifies_reads_locks_volatile_and_dml() {
        let pure = base_select();
        let compiled = compile_select(&pure);
        assert!(compiled.is_retry_safe);
        assert!(wrap_server_json(&compiled, false).unwrap().is_retry_safe);
        assert!(is_query_ast_retry_safe(&QueryAst::Select(Box::new(
            pure.clone()
        ))));

        let mut locked = pure.clone();
        locked.for_lock = Some(RowLock {
            mode: LockMode::ForUpdate,
            of_tables: vec![],
            wait: RowLockWait::Wait,
        });
        assert!(!compile_select(&locked).is_retry_safe);

        let mut volatile = pure.clone();
        volatile.items.push(SelectItem::Expr {
            expr: Expr::Func(Box::new(FuncExpr {
                name: FuncName::parse("nextval").unwrap(),
                args: vec![Expr::Param {
                    value: Value::Text("seq".into()),
                    pg_type: PgType::Text,
                }],
                distinct: false,
                order_by: vec![],
                within_group: vec![],
                filter: None,
                over: None,
            })),
            alias: None,
        });
        assert!(!compile_select(&volatile).is_retry_safe);

        let set_op = SetOpStmt {
            op: SetOpKind::UnionAll,
            left: QueryAst::Select(Box::new(pure.clone())),
            right: QueryAst::Select(Box::new(pure.clone())),
            order_by: vec![],
            limit: None,
            tag: None,
        };
        assert!(compile_set_op(&set_op).is_retry_safe);

        let ins = InsertStmt {
            schema: None,
            table: "guest".into(),
            columns: vec![],
            values: vec![],
            on_conflict: None,
            returning: vec![],
            tag: None,
        };
        assert!(!compile_insert(&ins).is_retry_safe);

        let writable_with = WithStmt {
            ctes: vec![CteDef {
                name: "w".into(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Insert(Box::new(ins)),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(pure.clone())),
            tag: None,
        };
        assert!(!compile_with_ctes(&writable_with).is_retry_safe);

        let eq_pred = Expr::Binary {
            op: BinOp::And,
            left: Box::new(Expr::Binary {
                op: BinOp::Eq,
                left: Box::new(Expr::Column {
                    table: Some("guest".into()),
                    name: "guest_id".into(),
                }),
                right: Box::new(Expr::Param {
                    value: Value::Int8(1),
                    pg_type: PgType::Int8,
                }),
            }),
            right: Box::new(Expr::Binary {
                op: BinOp::Eq,
                left: Box::new(Expr::ParamSlot {
                    name: "email".into(),
                    pg_type: PgType::Text,
                }),
                right: Box::new(Expr::Column {
                    table: None,
                    name: "email".into(),
                }),
            }),
        };
        assert_eq!(
            expr_equality_bound_columns(&eq_pred, "guest"),
            vec!["guest_id", "email"]
        );
        let or_pred = Expr::Binary {
            op: BinOp::Or,
            left: Box::new(eq_pred),
            right: Box::new(Expr::Param {
                value: Value::Bool(true),
                pg_type: PgType::Bool,
            }),
        };
        assert!(expr_equality_bound_columns(&or_pred, "guest").is_empty());

        let rec_with = WithStmt {
            ctes: vec![CteDef {
                name: "r".into(),
                columns: vec![],
                recursive: true,
                materialized: None,
                base: QueryAst::Select(Box::new(pure.clone())),
                recursive_step: Some((true, QueryAst::Select(Box::new(volatile)))),
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(pure)),
            tag: None,
        };
        assert!(!compile_with_ctes(&rec_with).is_retry_safe);
    }

    #[test]
    fn validate_on_conflict_rejects_incomplete_do_select() {
        let no_target = OnConflict {
            target_columns: vec![],
            action: OnConflictAction::DoSelect { lock: None },
        };
        assert!(validate_on_conflict(&no_target, true).is_err());

        let no_ret = OnConflict {
            target_columns: vec!["email".into()],
            action: OnConflictAction::DoSelect { lock: None },
        };
        assert!(validate_on_conflict(&no_ret, false).is_err());
        assert!(validate_on_conflict(&no_ret, true).is_ok());

        let do_nothing = OnConflict {
            target_columns: vec![],
            action: OnConflictAction::DoNothing,
        };
        assert!(validate_on_conflict(&do_nothing, false).is_ok());
    }
}
