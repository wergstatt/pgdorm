use pgdorm_compiler::{
    compile_insert, compile_insert_many, compile_select, Expr, InsertManyStmt, InsertStmt,
    InsertValue, ReturningItem, SelectColumn, SelectItem, SelectStmt, UnnestTable,
};
use pgdorm_ir::{PgType, Value};

#[test]
fn insert_many_with_array_column_uses_values_fallback() {
    let q = compile_insert_many(&InsertManyStmt {
        schema: None,
        table: "items".into(),
        columns: vec!["name".into(), "tags".into()],
        column_types: vec![PgType::Text, PgType::Array(Box::new(PgType::Text))],
        column_arrays: vec![
            vec![Value::Text("a".into()), Value::Text("b".into())],
            vec![
                Value::Array(PgType::Text, vec![]),
                Value::Array(PgType::Text, vec![Value::Text("x".into()), Value::Null]),
            ],
        ],
        column_defaults: vec![],
        on_conflict: None,
        returning: vec![],
        tag: None,
    });
    assert!(q.sql.contains("VALUES ($1, $2), ($3, $4)"));
    assert!(!q.sql.contains("unnest("));
    assert!(!q.is_safe_to_cache_prepared);
}

#[test]
fn emits_unnest_from_offset_and_returning_expr() {
    let q = compile_select(&SelectStmt {
        schema: None,
        table: String::new(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: Some(UnnestTable {
            alias: "u".into(),
            columns: vec!["id".into(), "label".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![
                vec![Value::Int8(1), Value::Int8(2)],
                vec![Value::Text("a".into()), Value::Text("b".into())],
            ],
        }),
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("u".into()),
                name: "id".into(),
            }),
            SelectItem::Column(SelectColumn {
                table: Some("u".into()),
                name: "ord".into(),
            }),
        ],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: Some(5),
        offset: Some(10),
        for_lock: None,
        tag: None,
    });
    assert_eq!(
        q.sql,
        "SELECT u.id, u.ord\nFROM unnest($1, $2) WITH ORDINALITY AS u(id, label, ord)\nLIMIT $3\nOFFSET $4"
    );

    let ins = compile_insert(&InsertStmt {
        schema: None,
        table: "items".into(),
        columns: vec!["name".into()],
        values: vec![InsertValue::Param(Value::Text("x".into()), PgType::Text)],
        on_conflict: None,
        returning: vec![
            ReturningItem::Column("id".into()),
            ReturningItem::Expr {
                expr: Expr::Param {
                    value: Value::Int8(42),
                    pg_type: PgType::Int8,
                },
                alias: Some("answer".into()),
            },
        ],
        tag: None,
    });
    assert!(ins.sql.ends_with("\nRETURNING id, $2 AS answer"));
}
