//! Shared AST builders and snapshot macro preserving `ddl_expr__*` snapshot names.

use pgdorm_compiler::{Expr, FuncExpr, FuncName, SelectStmt};
use pgdorm_ir::{PgType, Value};

pub(crate) fn col(table: &str, name: &str) -> Expr {
    Expr::Column {
        table: Some(table.to_string()),
        name: name.to_string(),
    }
}

pub(crate) fn int8(n: i64) -> Expr {
    Expr::Param {
        value: Value::Int8(n),
        pg_type: PgType::Int8,
    }
}

pub(crate) fn text(s: &str) -> Expr {
    Expr::Param {
        value: Value::Text(s.to_string()),
        pg_type: PgType::Text,
    }
}

pub(crate) fn empty_select(schema: Option<&str>, table: &str) -> SelectStmt {
    SelectStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![],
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

pub(crate) fn call(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse(name).unwrap(),
        args,
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }))
}

macro_rules! assert_ddl_expr_snapshot {
    ($name:expr, $value:expr $(,)?) => {
        insta::with_settings!({
            snapshot_path => "../snapshots",
            prepend_module_to_snapshot => false,
        }, {
            insta::assert_snapshot!(format!("ddl_expr__{}", $name), $value);
        });
    };
}
