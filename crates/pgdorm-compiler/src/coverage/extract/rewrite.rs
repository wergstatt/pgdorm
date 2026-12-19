//! Origin-annotation stripping, `EXCLUDED` rewriting, and prepared-slot substitution.

use std::collections::HashMap;

use pgdorm_ir::Value;

use super::ProbeBool;
use crate::ast::{BinOp, Expr, ExprOrigin, InsertValue, SelectStmt};
use crate::compose::QueryAst;

/// Split top-level `AND`-chained `SemiJoinCorrelation` expressions into `ProbeBool` guards,
/// returning any remaining non-correlation predicate expression.
pub(crate) fn strip_correlation_guards(expr: &Expr) -> (Vec<ProbeBool>, Option<Expr>) {
    let mut guards = Vec::new();
    let rem = split_correlation_inner(expr, &mut guards);
    (guards, rem)
}

fn split_correlation_inner(expr: &Expr, guards: &mut Vec<ProbeBool>) -> Option<Expr> {
    match expr {
        Expr::Annotated {
            expr: inner,
            origin: ExprOrigin::SemiJoinCorrelation,
        } => {
            guards.push(ProbeBool::IsTrue((**inner).clone()));
            None
        }
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => {
            let l = split_correlation_inner(left, guards);
            let r = split_correlation_inner(right, guards);
            match (l, r) {
                (None, None) => None,
                (Some(e), None) | (None, Some(e)) => Some(e),
                (Some(l_expr), Some(r_expr)) => Some(Expr::Binary {
                    left: Box::new(l_expr),
                    op: BinOp::And,
                    right: Box::new(r_expr),
                }),
            }
        }
        other => Some(other.clone()),
    }
}

/// Remove top-level `AND`-chained `Expr::Annotated` nodes whose origin matches `drop_pred`.
pub(crate) fn strip_annotated_origin(
    expr: &Expr,
    drop_pred: &impl Fn(&ExprOrigin) -> bool,
) -> Option<Expr> {
    match expr {
        Expr::Annotated { origin, .. } if drop_pred(origin) => None,
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => {
            let l = strip_annotated_origin(left, drop_pred);
            let r = strip_annotated_origin(right, drop_pred);
            match (l, r) {
                (None, None) => None,
                (Some(e), None) | (None, Some(e)) => Some(e),
                (Some(l_expr), Some(r_expr)) => Some(Expr::Binary {
                    left: Box::new(l_expr),
                    op: BinOp::And,
                    right: Box::new(r_expr),
                }),
            }
        }
        other => Some(other.clone()),
    }
}

/// Check whether a top-level `AND`-tree contains an `Expr::Annotated` node matching `pred`.
pub(crate) fn expr_has_origin(expr: &Expr, pred: &impl Fn(&ExprOrigin) -> bool) -> bool {
    match expr {
        Expr::Annotated {
            expr: inner,
            origin,
        } => pred(origin) || expr_has_origin(inner, pred),
        Expr::Binary {
            left,
            op: BinOp::And,
            right,
        } => expr_has_origin(left, pred) || expr_has_origin(right, pred),
        _ => false,
    }
}

/// Rewrite `Expr::Excluded(col)` -> `Expr::Column { table: Some(src_alias), name: col }` for `ON CONFLICT` probes.
pub(crate) fn rewrite_excluded_in_expr(expr: &Expr, src_alias: &str) -> Expr {
    struct ExcludedRewriter<'a>(&'a str);
    impl crate::visit::AstMapper for ExcludedRewriter<'_> {
        fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
            match expr {
                Expr::Excluded(col) => Some(Expr::Column {
                    table: Some(self.0.to_owned()),
                    name: col.clone(),
                }),
                _ => None,
            }
        }
    }
    crate::visit::map_expr(expr, &mut ExcludedRewriter(src_alias))
}

/// Rewrite column references and optional `merge_action()` inside a `ProbeBool` for post-image `RETURNING` probes.
pub(crate) fn rewrite_probe_bool_post_image(
    pb: &ProbeBool,
    target_rels: &[&str],
    col_map: &HashMap<String, Expr>,
    merge_action_val: Option<&str>,
) -> ProbeBool {
    let rewrite = |e: &Expr| -> Expr {
        map_expr_leaves(e, &|leaf| match leaf {
            Expr::Column { table, name }
                if table.as_deref().is_none_or(|t| target_rels.contains(&t)) =>
            {
                col_map.get(name).cloned()
            }
            Expr::Func(f)
                if merge_action_val.is_some()
                    && f.name.as_str().eq_ignore_ascii_case("merge_action") =>
            {
                merge_action_val.map(|act| Expr::Param {
                    value: Value::Text(act.to_owned()),
                    pg_type: pgdorm_ir::PgType::Text,
                })
            }
            _ => None,
        })
    };
    map_probe_bool_exprs(pb, &rewrite)
}

pub(crate) fn map_probe_bool_exprs(pb: &ProbeBool, f: &impl Fn(&Expr) -> Expr) -> ProbeBool {
    match pb {
        ProbeBool::IsTrue(e) => ProbeBool::IsTrue(f(e)),
        ProbeBool::IsFalse(e) => ProbeBool::IsFalse(f(e)),
        ProbeBool::IsNotTrue(e) => ProbeBool::IsNotTrue(f(e)),
        ProbeBool::IsNotFalse(e) => ProbeBool::IsNotFalse(f(e)),
        ProbeBool::IsNull(e) => ProbeBool::IsNull(f(e)),
        ProbeBool::IsNotNull(e) => ProbeBool::IsNotNull(f(e)),
        ProbeBool::EqIsTrue(a, b) => ProbeBool::EqIsTrue(f(a), f(b)),
        ProbeBool::EqIsNotTrue(a, b) => ProbeBool::EqIsNotTrue(f(a), f(b)),
        ProbeBool::And(parts) => {
            ProbeBool::And(parts.iter().map(|p| map_probe_bool_exprs(p, f)).collect())
        }
        ProbeBool::Or(parts) => {
            ProbeBool::Or(parts.iter().map(|p| map_probe_bool_exprs(p, f)).collect())
        }
        ProbeBool::Not(inner) => ProbeBool::Not(Box::new(map_probe_bool_exprs(inner, f))),
        ProbeBool::Guarded { guards, check } => ProbeBool::Guarded {
            guards: guards.iter().map(|g| map_probe_bool_exprs(g, f)).collect(),
            check: Box::new(map_probe_bool_exprs(check, f)),
        },
        other => other.clone(),
    }
}

/// Top-down non-recursive leaf replacement over `Expr` (does not re-walk returned replacements).
pub fn map_expr_leaves(expr: &Expr, f: &impl Fn(&Expr) -> Option<Expr>) -> Expr {
    struct LeafMapper<'a, F>(&'a F);
    impl<F: Fn(&Expr) -> Option<Expr>> crate::visit::AstMapper for LeafMapper<'_, F> {
        fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
            (self.0)(expr)
        }
        fn map_subquery(&mut self, sub: &SelectStmt) -> SelectStmt {
            sub.clone()
        }
    }
    crate::visit::map_expr(expr, &mut LeafMapper(f))
}

/// Substitute `ParamSlot` / `EqAnySlot` / `InsertValue::ParamSlot` with concrete bound values.
pub(crate) fn substitute_slots_in_ast(ast: &QueryAst, slots: &HashMap<String, Value>) -> QueryAst {
    struct SlotSubst<'a>(&'a HashMap<String, Value>);
    impl crate::visit::AstMapper for SlotSubst<'_> {
        fn replace_expr(&mut self, expr: &Expr) -> Option<Expr> {
            match expr {
                Expr::ParamSlot { name, pg_type } => self.0.get(name).map(|val| Expr::Param {
                    value: val.clone(),
                    pg_type: pg_type.clone(),
                }),
                Expr::EqAnySlot {
                    expr: inner,
                    name,
                    elem_type,
                } => {
                    let inner = Box::new(crate::visit::map_expr(inner, self));
                    Some(match self.0.get(name) {
                        Some(Value::Array(_, vals)) => Expr::EqAny {
                            expr: inner,
                            elem_type: elem_type.clone(),
                            values: vals.clone(),
                        },
                        _ => Expr::EqAnySlot {
                            expr: inner,
                            name: name.clone(),
                            elem_type: elem_type.clone(),
                        },
                    })
                }
                _ => None,
            }
        }
        fn map_insert_value(&mut self, val: &InsertValue) -> InsertValue {
            match val {
                InsertValue::ParamSlot(name, ty) => match self.0.get(name) {
                    Some(v) => InsertValue::Param(v.clone(), ty.clone()),
                    None => InsertValue::ParamSlot(name.clone(), ty.clone()),
                },
                InsertValue::Expr(e) => InsertValue::Expr(crate::visit::map_expr(e, self)),
                other => other.clone(),
            }
        }
    }
    crate::visit::map_query(ast, &mut SlotSubst(slots))
}
