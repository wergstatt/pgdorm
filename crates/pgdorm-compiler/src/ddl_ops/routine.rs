//! SQL-standard PostgreSQL 18+ `CREATE FUNCTION` / `DROP FUNCTION` DDL compilation.

use crate::ddl::{qualify_table, quote_ident};
use crate::ddl_ops::ast::DdlStmt;
use crate::ddl_ops::format_pg_type_sql;
use crate::layout::indent_continuations;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FunctionArg {
    pub name: String,
    pub pg_type: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FunctionVolatility {
    Immutable,
    Stable,
    Volatile,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FunctionParallel {
    Safe,
    Restricted,
    Unsafe,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FunctionBody {
    ReturnExpr(String),
    BeginAtomic(String),
}

fn format_args(args: &[FunctionArg]) -> String {
    args.iter()
        .map(|arg| {
            format!(
                "{} {}",
                quote_ident(&arg.name),
                format_pg_type_sql(&arg.pg_type)
            )
        })
        .collect::<Vec<_>>()
        .join(", ")
}

pub(super) fn format_arg_types(arg_types: &[String]) -> String {
    arg_types
        .iter()
        .map(|ty| format_pg_type_sql(ty))
        .collect::<Vec<_>>()
        .join(", ")
}

fn format_volatility(volatility: FunctionVolatility) -> &'static str {
    match volatility {
        FunctionVolatility::Immutable => "IMMUTABLE",
        FunctionVolatility::Stable => "STABLE",
        FunctionVolatility::Volatile => "VOLATILE",
    }
}

fn format_parallel(parallel: FunctionParallel) -> &'static str {
    match parallel {
        FunctionParallel::Safe => "PARALLEL SAFE",
        FunctionParallel::Restricted => "PARALLEL RESTRICTED",
        FunctionParallel::Unsafe => "PARALLEL UNSAFE",
    }
}

pub(super) fn compile_routine_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateFunction {
            schema,
            name,
            args,
            returns,
            volatility,
            parallel,
            strict,
            body,
            or_replace,
        } => {
            let replace = if *or_replace { "OR REPLACE " } else { "" };
            let qualified = qualify_table(Some(schema), name);
            let args_sql = format_args(args);
            let ret_sql = format_pg_type_sql(returns);
            let vol_sql = format_volatility(*volatility);
            let par_sql = format_parallel(*parallel);
            let strict_line = if *strict { "STRICT\n" } else { "" };
            let body_sql = match body {
                FunctionBody::ReturnExpr(expr) => format!("RETURN {expr}"),
                FunctionBody::BeginAtomic(sql) => {
                    let trimmed = sql.trim_end_matches(';');
                    let indented = indent_continuations(trimmed, "  ");
                    format!("BEGIN ATOMIC\n  {indented};\nEND")
                }
            };
            format!(
                "CREATE {replace}FUNCTION {qualified}({args_sql})\nRETURNS {ret_sql}\nLANGUAGE sql\n{vol_sql}\n{par_sql}\n{strict_line}{body_sql}"
            )
        }
        DdlStmt::DropFunction {
            schema,
            name,
            arg_types,
            if_exists,
            cascade,
        } => {
            let exists = if *if_exists { "IF EXISTS " } else { "" };
            let qualified = qualify_table(Some(schema), name);
            let types_sql = format_arg_types(arg_types);
            let cascade_sql = if *cascade { " CASCADE" } else { "" };
            format!("DROP FUNCTION {exists}{qualified}({types_sql}){cascade_sql}")
        }
        _ => unreachable!("compile_routine_ddl only handles CreateFunction / DropFunction"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ddl_ops::compile_ddl;

    #[test]
    fn emits_return_expr_function() {
        let stmt = DdlStmt::CreateFunction {
            schema: "front_desk".to_string(),
            name: "immutable_unaccent".to_string(),
            args: vec![FunctionArg {
                name: "value".to_string(),
                pg_type: "text".to_string(),
            }],
            returns: "text".to_string(),
            volatility: FunctionVolatility::Immutable,
            parallel: FunctionParallel::Safe,
            strict: true,
            body: FunctionBody::ReturnExpr(
                "public.unaccent('public.unaccent', \"value\")".to_string(),
            ),
            or_replace: true,
        };
        let sql = compile_ddl(&stmt);
        assert_eq!(
            sql,
            "CREATE OR REPLACE FUNCTION front_desk.immutable_unaccent(value TEXT)\nRETURNS TEXT\nLANGUAGE sql\nIMMUTABLE\nPARALLEL SAFE\nSTRICT\nRETURN public.unaccent('public.unaccent', \"value\")"
        );
    }

    #[test]
    fn emits_begin_atomic_function_and_drop() {
        let create = DdlStmt::CreateFunction {
            schema: "front_desk".to_string(),
            name: "nightly_price".to_string(),
            args: vec![
                FunctionArg {
                    name: "dorm_id".to_string(),
                    pg_type: "int8".to_string(),
                },
                FunctionArg {
                    name: "stay_date".to_string(),
                    pg_type: "date".to_string(),
                },
            ],
            returns: "numeric".to_string(),
            volatility: FunctionVolatility::Stable,
            parallel: FunctionParallel::Safe,
            strict: false,
            body: FunctionBody::BeginAtomic(
                "SELECT r.\"nightly_price\"\nFROM \"front_desk\".\"rate\" AS r".to_string(),
            ),
            or_replace: false,
        };
        assert_eq!(
            compile_ddl(&create),
            "CREATE FUNCTION front_desk.nightly_price(dorm_id INT8, stay_date DATE)\nRETURNS NUMERIC\nLANGUAGE sql\nSTABLE\nPARALLEL SAFE\nBEGIN ATOMIC\n  SELECT r.\"nightly_price\"\n  FROM \"front_desk\".\"rate\" AS r;\nEND"
        );

        let drop = DdlStmt::DropFunction {
            schema: "front_desk".to_string(),
            name: "nightly_price".to_string(),
            arg_types: vec!["int8".to_string(), "date".to_string()],
            if_exists: true,
            cascade: true,
        };
        assert_eq!(
            compile_ddl(&drop),
            "DROP FUNCTION IF EXISTS front_desk.nightly_price(INT8, DATE) CASCADE"
        );
    }
}
