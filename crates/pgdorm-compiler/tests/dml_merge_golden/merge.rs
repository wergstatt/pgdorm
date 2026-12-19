//! `MERGE` and writable-CTE golden snapshot tests.

use pgdorm_compiler::{
    compile_merge, compile_with_ctes, BinOp, CteDef, Expr, FuncExpr, FuncName, InsertManyStmt,
    MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, QueryAst, ReturningItem, WithStmt,
};
use pgdorm_ir::{PgType, Value};

#[test]
fn golden_merge_all_actions_and_returning() {
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "guest".into(),
        source: MergeSource::Table {
            schema: None,
            table: "stage_guest_feed".into(),
            is_temp: true,
        },
        on: vec![("email".into(), "email".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![
                        (
                            "first_name".into(),
                            MergeValue::SourceCol("first_name".into()),
                        ),
                        (
                            "updated_at".into(),
                            MergeValue::Expr(Expr::Func(Box::new(FuncExpr {
                                name: FuncName::now(),
                                args: vec![],
                                distinct: false,
                                order_by: vec![],
                                within_group: vec![],
                                filter: None,
                                over: None,
                            }))),
                        ),
                    ],
                },
            },
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![
                        ("email".into(), MergeValue::SourceCol("email".into())),
                        (
                            "first_name".into(),
                            MergeValue::SourceCol("first_name".into()),
                        ),
                    ],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::DoNothing,
            },
        ],
        returning: vec![
            MergeReturningItem::MergeAction,
            MergeReturningItem::Old("first_name".into()),
            MergeReturningItem::New("first_name".into()),
            MergeReturningItem::TargetCol("email".into()),
        ],
        tag: Some("dorm.merge_guests".into()),
    };
    let c_merge = compile_merge(&merge);
    assert_dml_merge_snapshot!("merge_all_actions_and_returning", c_merge.sql);
}

#[test]
fn golden_merge_expr_values() -> Result<(), Box<dyn std::error::Error>> {
    let stage_geom = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("ST_GeomFromText")?,
        args: vec![
            Expr::Column {
                table: Some("stage_dorm".into()),
                name: "wkt".into(),
            },
            Expr::Param {
                value: Value::Int4(4326),
                pg_type: PgType::Int4,
            },
        ],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    let coalesce_note = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("coalesce")?,
        args: vec![
            Expr::Column {
                table: Some("stage_dorm".into()),
                name: "note".into(),
            },
            Expr::Column {
                table: Some("dormitory".into()),
                name: "note".into(),
            },
        ],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "dormitory".into(),
        source: MergeSource::Table {
            schema: None,
            table: "stage_dorm".into(),
            is_temp: true,
        },
        on: vec![("code".into(), "code".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![
                        ("location".into(), MergeValue::Expr(stage_geom.clone())),
                        ("note".into(), MergeValue::Expr(coalesce_note)),
                    ],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![
                        ("code".into(), MergeValue::SourceCol("code".into())),
                        ("location".into(), MergeValue::Expr(stage_geom)),
                    ],
                },
            },
        ],
        returning: vec![MergeReturningItem::TargetCol("code".into())],
        tag: None,
    };
    let c_merge = compile_merge(&merge);
    assert_dml_merge_snapshot!("merge_expr_values", c_merge.sql);
    assert_eq!(c_merge.params.len(), 2);
    Ok(())
}

#[test]
fn emits_merge_not_matched_by_source_and_conditional_clauses() {
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: None,
            table: "room_stage".into(),
            is_temp: true,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: Some("room_stage".into()),
                        name: "capacity".into(),
                    }),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Update {
                    sets: vec![("capacity".into(), MergeValue::SourceCol("capacity".into()))],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: Some("room_stage".into()),
                        name: "capacity".into(),
                    }),
                    op: BinOp::Ge,
                    right: Box::new(i32_p(1)),
                }),
                action: MergeAction::Insert {
                    columns: vec![
                        ("room_id".into(), MergeValue::SourceCol("room_id".into())),
                        ("capacity".into(), MergeValue::SourceCol("capacity".into())),
                    ],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: Some("room".into()),
                        name: "capacity".into(),
                    }),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![("capacity".into(), MergeValue::Expr(i32_p(0)))],
                },
            },
        ],
        returning: vec![
            MergeReturningItem::MergeAction,
            MergeReturningItem::TargetCol("room_id".into()),
        ],
        tag: None,
    };
    let compiled = compile_merge(&merge);
    assert!(compiled
        .sql
        .contains("WHEN MATCHED AND s.capacity > $1 THEN"));
    assert!(compiled
        .sql
        .contains("WHEN NOT MATCHED AND s.capacity >= $2 THEN"));
    assert!(compiled
        .sql
        .contains("WHEN NOT MATCHED BY SOURCE AND t.capacity = $3 THEN\n  DELETE"));
    assert!(compiled
        .sql
        .contains("WHEN NOT MATCHED BY SOURCE THEN\n  UPDATE SET capacity = $4"));
}

#[test]
fn golden_with_writable_cte_merge_on_false_and_source_returning() {
    let ins_cte = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        columns: vec!["email".into(), "first_name".into()],
        column_types: vec![PgType::Text, PgType::Text],
        column_arrays: vec![
            vec![Value::Text("a@dorm.io".into())],
            vec![Value::Text("Ada".into())],
        ],
        column_defaults: vec![],
        on_conflict: None,
        returning: vec![
            ReturningItem::Column("guest_id".into()),
            ReturningItem::Column("email".into()),
        ],
        tag: None,
    };
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "booking".into(),
        source: MergeSource::Cte("inserted_guests".into()),
        on: vec![],
        on_never: true,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::NotMatchedByTarget,
            condition: None,
            action: MergeAction::Insert {
                columns: vec![
                    ("guest_id".into(), MergeValue::SourceCol("guest_id".into())),
                    (
                        "reference_code".into(),
                        MergeValue::Expr(Expr::Column {
                            table: Some("inserted_guests".into()),
                            name: "email".into(),
                        }),
                    ),
                ],
            },
        }],
        returning: vec![
            MergeReturningItem::TargetCol("booking_id".into()),
            MergeReturningItem::SourceCol("email".into()),
        ],
        tag: Some("dorm.bulk_onboard".into()),
    };
    let with_stmt = WithStmt {
        ctes: vec![CteDef {
            name: "inserted_guests".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::InsertMany(Box::new(ins_cte)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge)),
        tag: Some("dorm.bulk_onboard".into()),
    };
    let compiled = compile_with_ctes(&with_stmt);
    assert_dml_merge_snapshot!("with_writable_cte_merge_on_false_source_col", compiled.sql);
}

#[test]
fn golden_merge_returning_qualified_overlapping_expressions(
) -> Result<(), Box<dyn std::error::Error>> {
    let concat_names = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("concat")?,
        args: vec![
            Expr::Column {
                table: Some("guest".into()),
                name: "first_name".into(),
            },
            Expr::Param {
                value: Value::Text("/".into()),
                pg_type: PgType::Text,
            },
            Expr::Column {
                table: Some("stage_guest_feed".into()),
                name: "first_name".into(),
            },
        ],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    let upper_email = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("upper")?,
        args: vec![Expr::Column {
            table: Some("guest".into()),
            name: "email".into(),
        }],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "guest".into(),
        source: MergeSource::Table {
            schema: None,
            table: "stage_guest_feed".into(),
            is_temp: true,
        },
        on: vec![("email".into(), "email".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![(
                        "first_name".into(),
                        MergeValue::SourceCol("first_name".into()),
                    )],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![
                        ("email".into(), MergeValue::SourceCol("email".into())),
                        (
                            "first_name".into(),
                            MergeValue::SourceCol("first_name".into()),
                        ),
                    ],
                },
            },
        ],
        returning: vec![
            MergeReturningItem::MergeAction,
            MergeReturningItem::Expr {
                expr: concat_names,
                alias: Some("name_pair".into()),
            },
            MergeReturningItem::Expr {
                expr: upper_email,
                alias: Some("upper_email".into()),
            },
        ],
        tag: None,
    };
    let compiled = compile_merge(&merge);
    assert_dml_merge_snapshot!("merge_returning_qualified_overlapping_exprs", compiled.sql);
    Ok(())
}

#[test]
fn merge_returning_aliases_emit_as_clauses() {
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "guest".into(),
        source: MergeSource::Table {
            schema: None,
            table: "stage_guest_feed".into(),
            is_temp: true,
        },
        on: vec![("email".into(), "email".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::Matched,
            condition: None,
            action: MergeAction::Update {
                sets: vec![(
                    "first_name".into(),
                    MergeValue::SourceCol("first_name".into()),
                )],
            },
        }],
        returning: vec![
            MergeReturningItem::Aliased {
                item: Box::new(MergeReturningItem::MergeAction),
                alias: "op".into(),
            },
            MergeReturningItem::Aliased {
                item: Box::new(MergeReturningItem::Old("first_name".into())),
                alias: "prev".into(),
            },
            MergeReturningItem::Aliased {
                item: Box::new(MergeReturningItem::New("first_name".into())),
                alias: "curr".into(),
            },
            MergeReturningItem::Aliased {
                item: Box::new(MergeReturningItem::TargetCol("email".into())),
                alias: "target_email".into(),
            },
            MergeReturningItem::Aliased {
                item: Box::new(MergeReturningItem::SourceCol("email".into())),
                alias: "source_email".into(),
            },
        ],
        tag: None,
    };
    let merge_sql = compile_merge(&merge).sql;
    assert!(
        merge_sql.ends_with(concat!(
            "RETURNING\n",
            "  merge_action() AS op,\n",
            "  OLD.first_name AS prev,\n",
            "  NEW.first_name AS curr,\n",
            "  t.email AS target_email,\n",
            "  s.email AS source_email"
        )),
        "unexpected MERGE SQL:\n{merge_sql}"
    );
    assert!(merge.returning[0].expr().is_none());
}
