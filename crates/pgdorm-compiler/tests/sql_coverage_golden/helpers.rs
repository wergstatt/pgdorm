//! Shared AST builders and snapshot helpers for SQL coverage golden tests.

use pgdorm_compiler::{
    Expr, FuncExpr, FuncName, SchemaNullability, SelectColumn, SelectItem, SelectStmt,
};

pub(crate) fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

pub(crate) fn func(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse(name).unwrap(),
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    }))
}

pub(crate) fn base_select(table: &str) -> SelectStmt {
    SelectStmt {
        schema: Some("dorm".into()),
        table: table.into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: format!("{table}_id"),
            }),
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: "name".into(),
            }),
        ],
        joins: Vec::new(),
        filter: None,
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: Some("dorm.op".into()),
    }
}

pub(crate) fn dorm_schema() -> SchemaNullability {
    SchemaNullability::from_not_null([
        (
            "dorm.room".into(),
            vec!["room_id".into(), "capacity".into(), "name".into()],
        ),
        ("room".into(), vec!["room_id".into(), "capacity".into()]),
        (
            "dorm.booking".into(),
            vec!["booking_id".into(), "room_id".into()],
        ),
        ("dorm.resident".into(), vec!["resident_id".into()]),
    ])
}

macro_rules! assert_golden_snapshot {
    ($name:expr, $value:expr $(,)?) => {
        insta::with_settings!({
            snapshot_path => "../snapshots",
            prepend_module_to_snapshot => false,
        }, {
            insta::assert_snapshot!(format!("sql_coverage_golden__{}", $name), $value);
        });
    };
}
