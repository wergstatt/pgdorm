//! Expression-level 3-valued nullability and range-type checks.

use super::NullabilityEnv;
use crate::ast::{BinOp, Expr};
use crate::coverage::builtins::{lookup_builtin, NullabilityRule};

/// Returns `true` if `expr` can statically evaluate to SQL `NULL` (requiring an `unknown` outcome).
///
/// Strictly value-invariant: `Param` and `ParamSlot` always return `false`.
pub fn expr_can_be_null(expr: &Expr, env: &NullabilityEnv<'_>) -> bool {
    match expr {
        // Always 2-valued predicates (never NULL).
        Expr::IsNull(_)
        | Expr::IsNotNull(_)
        | Expr::IsBool { .. }
        | Expr::Exists { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::TableRow(_)
        | Expr::Currval { .. } => false,

        Expr::Null => true,
        Expr::SqlKeyword(kw) => kw.can_be_null(),

        Expr::Column { table, name } => env.is_column_nullable(table.as_deref(), name),
        Expr::Excluded(name) => env.is_column_nullable(None, name),

        Expr::Binary { left, op, right } => match op {
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => false,
            BinOp::JsonGet | BinOp::JsonGetText => true,
            _ => expr_can_be_null(left, env) || expr_can_be_null(right, env),
        },

        Expr::EqAny { expr, .. } | Expr::EqAnySlot { expr, .. } | Expr::NeAll { expr, .. } => {
            expr_can_be_null(expr, env)
        }

        Expr::Between {
            expr, low, high, ..
        } => {
            expr_can_be_null(expr, env) || expr_can_be_null(low, env) || expr_can_be_null(high, env)
        }

        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            expr_can_be_null(expr, env)
                || expr_can_be_null(pattern, env)
                || expr_can_be_null(escape, env)
        }

        Expr::Case { whens, else_expr } => {
            else_expr
                .as_deref()
                .is_none_or(|el| expr_can_be_null(el, env))
                || whens.iter().any(|(_, res)| expr_can_be_null(res, env))
        }

        Expr::InSubquery { .. } | Expr::EqAnyArraySubquery { .. } | Expr::ScalarSubquery(_) => true,

        Expr::AtTimeZone { expr, tz } => expr_can_be_null(expr, env) || expr_can_be_null(tz, env),

        Expr::InList { expr, list, .. } => {
            expr_can_be_null(expr, env) || list.iter().any(|e| expr_can_be_null(e, env))
        }

        Expr::Collate { expr, .. }
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. }
        | Expr::Annotated { expr, .. } => expr_can_be_null(expr, env),

        Expr::Tuple(items) => items.iter().any(|e| expr_can_be_null(e, env)),

        Expr::Func(f) => func_can_be_null(f.name.as_str(), &f.args, env),
    }
}

fn func_can_be_null(raw_name: &str, args: &[Expr], env: &NullabilityEnv<'_>) -> bool {
    if let Some(meta) = lookup_builtin(raw_name) {
        if matches!(meta.name, "lower" | "upper") && args.len() == 1 && is_range_expr(&args[0], env)
        {
            return true;
        }
        return match meta.nullability {
            NullabilityRule::NeverNull => false,
            NullabilityRule::AlwaysCanBeNull => true,
            NullabilityRule::AllArgsNullable => args.iter().all(|a| expr_can_be_null(a, env)),
            NullabilityRule::FirstArgNullable => {
                args.first().is_none_or(|a| expr_can_be_null(a, env))
            }
            NullabilityRule::Strict => args.iter().any(|a| expr_can_be_null(a, env)),
        };
    }
    // External / dynamic safe functions default to AlwaysCanBeNull.
    true
}

pub fn is_cte_relation(schema: Option<&str>, table: &str, cte_names: &[String]) -> bool {
    schema.is_none() && cte_names.iter().any(|c| c == table)
}

fn is_range_pg_type(pg_type: &pgdorm_ir::PgType) -> bool {
    match pg_type {
        pgdorm_ir::PgType::Range(_) => true,
        pgdorm_ir::PgType::Custom(name) => {
            let lower = name.to_ascii_lowercase();
            let base = lower.rsplit('.').next().unwrap_or(&lower);
            matches!(
                base,
                "int4multirange"
                    | "int8multirange"
                    | "nummultirange"
                    | "datemultirange"
                    | "tsmultirange"
                    | "tstzmultirange"
            )
        }
        _ => false,
    }
}

fn is_range_expr(expr: &Expr, env: &NullabilityEnv<'_>) -> bool {
    match expr.peel() {
        Expr::Column { table, name } => env.is_column_range(table.as_deref(), name),
        Expr::Excluded(name) => env.is_column_range(None, name),
        Expr::Cast { pg_type, .. }
        | Expr::Param { pg_type, .. }
        | Expr::ParamSlot { pg_type, .. } => is_range_pg_type(pg_type),
        Expr::Func(f) => {
            let lower = f.name.as_str().to_ascii_lowercase();
            let base = lower.strip_prefix("pg_catalog.").unwrap_or(&lower);
            matches!(
                base,
                "int4range"
                    | "int8range"
                    | "numrange"
                    | "daterange"
                    | "tsrange"
                    | "tstzrange"
                    | "int4multirange"
                    | "int8multirange"
                    | "nummultirange"
                    | "datemultirange"
                    | "tsmultirange"
                    | "tstzmultirange"
                    | "multirange"
                    | "range_merge"
            )
        }
        _ => false,
    }
}
