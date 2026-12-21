use pgdorm_compiler::{
    compile_coverage_probe, compile_delete, compile_insert, compile_insert_many, compile_select,
    compile_update, BinOp, DeleteStmt, Expr, FromTable, InsertManyStmt, InsertStmt, InsertValue,
    QueryAst, ReturningItem, SchemaNullability, SelectColumn, SelectItem, SelectStmt, UnnestTable,
    UpdateStmt, UpdateValue,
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

#[test]
fn update_from_unnest_and_delete_using_unnest_emit_and_probe_cleanly() {
    let col = |table: Option<&str>, name: &str| Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    };
    let make_unnest = |ids: Vec<i32>, scores: Vec<i32>| FromTable {
        schema: None,
        table: "patch".into(),
        alias: None,
        is_cte_ref: false,
        unnest: Some(UnnestTable {
            alias: "patch".into(),
            columns: vec!["job_id".into(), "score".into()],
            column_types: vec![PgType::Int4, PgType::Int4],
            column_arrays: vec![
                ids.into_iter().map(Value::Int4).collect(),
                scores.into_iter().map(Value::Int4).collect(),
            ],
        }),
    };
    let upd_small = UpdateStmt {
        schema: Some("core".into()),
        table: "job".into(),
        table_alias: None,
        sets: vec![(
            "score".into(),
            UpdateValue::Expr(col(Some("patch"), "score")),
        )],
        from: vec![make_unnest(vec![1], vec![90])],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("job"), "job_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("patch"), "job_id")),
        }),
        returning: vec![ReturningItem::Column("job_id".into())],
        tag: None,
        origin: None,
    };
    let mut upd_big = upd_small.clone();
    upd_big.from = vec![make_unnest(vec![1, 2, 3], vec![90, 80, 70])];
    let c_small = compile_update(&upd_small);
    let c_big = compile_update(&upd_big);
    assert_eq!(c_small.shape_hash, c_big.shape_hash);
    assert_eq!(
        c_small.sql,
        "UPDATE core.job\nSET score = patch.score\nFROM unnest($1, $2) WITH ORDINALITY AS patch(job_id, score, ord)\nWHERE job.job_id = patch.job_id\nRETURNING job_id"
    );

    let del = DeleteStmt {
        schema: Some("core".into()),
        table: "job".into(),
        table_alias: None,
        using: vec![make_unnest(vec![1, 2], vec![0, 0])],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("job"), "job_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("patch"), "job_id")),
        }),
        returning: vec![],
        tag: None,
    };
    let c_del = compile_delete(&del);
    assert_eq!(
        c_del.sql,
        "DELETE FROM core.job\nUSING unnest($1, $2) WITH ORDINALITY AS patch(job_id, score, ord)\nWHERE job.job_id = patch.job_id"
    );

    // Shadowing: even if a physical table named `patch` has NOT NULL `job_id` and `FromTable.alias`
    // differs from `UnnestTable.alias`, UNNEST emits `AS patch(...)` and must shadow `patch` so
    // `:unknown` is preserved.
    let mut upd_mismatched_alias = upd_small.clone();
    upd_mismatched_alias.from[0].alias = Some("other_alias".into());
    let mut del_mismatched_alias = del.clone();
    del_mismatched_alias.using[0].alias = Some("other_alias".into());
    let schema = SchemaNullability::from_not_null([
        ("core.job".into(), vec!["job_id".into()]),
        ("patch".into(), vec!["job_id".into()]),
    ]);
    let Ok(p_upd) =
        compile_coverage_probe(&QueryAst::Update(Box::new(upd_mismatched_alias)), &schema)
    else {
        panic!("expected Ok update probe");
    };
    let Ok(p_del) =
        compile_coverage_probe(&QueryAst::Delete(Box::new(del_mismatched_alias)), &schema)
    else {
        panic!("expected Ok delete probe");
    };
    assert!(p_upd
        .probe_query
        .as_ref()
        .is_some_and(|q| q.sql.contains("AS patch(")));
    assert!(p_del
        .probe_query
        .as_ref()
        .is_some_and(|q| q.sql.contains("AS patch(")));
    assert!(p_upd.branches.iter().any(|b| b.outcome == "unknown"));
    assert!(p_del.branches.iter().any(|b| b.outcome == "unknown"));
}

#[test]
fn array_column_unnest_table_uses_values_or_empty_select_fallback() {
    let ragged = UnnestTable {
        alias: "u".into(),
        columns: vec!["id".into(), "tags".into(), "pts".into()],
        column_types: vec![
            PgType::Int8,
            PgType::Array(Box::new(PgType::Text)),
            PgType::Array(Box::new(PgType::Custom("point".into()))),
        ],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![
                Value::Array(
                    PgType::Text,
                    vec![Value::Text("a".into()), Value::Text("b".into())],
                ),
                Value::Array(PgType::Text, vec![Value::Text("c".into())]),
            ],
            vec![
                Value::Array(
                    PgType::Custom("point".into()),
                    vec![Value::Text("(1,2)".into())],
                ),
                Value::Null,
            ],
        ],
    };
    let sel_ragged = compile_select(&SelectStmt {
        schema: None,
        table: String::new(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: Some(ragged),
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("u".into()),
                name: "id".into(),
            }),
            SelectItem::Column(SelectColumn {
                table: Some("u".into()),
                name: "tags".into(),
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
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    });
    assert!(!sel_ragged.is_safe_to_cache_prepared);
    assert!(!sel_ragged.sql.contains("unnest("));
    assert_eq!(
        sel_ragged.sql,
        "SELECT u.id, u.tags, u.ord\nFROM (VALUES (cast($1 AS BIGINT), cast($2 AS TEXT[]), cast($3 AS point[]), 1::bigint), (cast($4 AS BIGINT), cast($5 AS TEXT[]), cast($6 AS point[]), 2::bigint)) AS u(id, tags, pts, ord)"
    );

    let empty = UnnestTable {
        alias: "u".into(),
        columns: vec!["id".into(), "tags".into()],
        column_types: vec![PgType::Int8, PgType::Array(Box::new(PgType::Text))],
        column_arrays: vec![vec![], vec![]],
    };
    let sel_empty = compile_select(&SelectStmt {
        schema: None,
        table: String::new(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: Some(empty),
        from_source: None,
        items: vec![SelectItem::Column(SelectColumn {
            table: Some("u".into()),
            name: "id".into(),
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
    });
    assert!(!sel_empty.is_safe_to_cache_prepared);
    assert_eq!(
        sel_empty.sql,
        "SELECT u.id\nFROM (SELECT cast(NULL AS BIGINT), cast(NULL AS TEXT[]), 0::bigint WHERE FALSE) AS u(id, tags, ord)"
    );
}
