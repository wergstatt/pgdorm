use pgdorm_compiler::{
    compile_delete, compile_insert, compile_insert_many, compile_merge, compile_update,
    compile_with_ctes, BinOp, CteDef, DeleteStmt, Expr, FuncExpr, FuncName, InsertManyStmt,
    InsertStmt, InsertValue, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem,
    MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction, QueryAst, ReturningItem,
    UpdateStmt, UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

#[test]
fn golden_insert_currval_on_conflict_and_insert_many_mixed_defaults() {
    let ins = InsertStmt {
        schema: Some("dorm".into()),
        table: "booking".into(),
        columns: vec!["dormitory_id".into(), "reference_code".into()],
        values: vec![
            InsertValue::Currval {
                schema: Some("dorm".into()),
                table: "dormitory".into(),
                column: "dormitory_id".into(),
            },
            InsertValue::Param(Value::Text("DORM-001".into()), PgType::Text),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["reference_code".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "reference_code".into(),
                    UpdateValue::Expr(Expr::Excluded("reference_code".into())),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: Some("booking".into()),
                        name: "reference_code".into(),
                    }),
                    op: BinOp::Ne,
                    right: Box::new(Expr::Param {
                        value: Value::Text("LOCKED".into()),
                        pg_type: PgType::Text,
                    }),
                })),
            },
        }),
        returning: vec![
            ReturningItem::Old("reference_code".into()),
            ReturningItem::New("reference_code".into()),
        ],
        tag: Some("dorm.upsert_booking".into()),
    };
    let c_ins = compile_insert(&ins);
    insta::assert_snapshot!("insert_currval_on_conflict_old_new", c_ins.sql);

    let im = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        columns: vec!["email".into(), "created_at".into()],
        column_types: vec![PgType::Text, PgType::Timestamptz],
        column_arrays: vec![
            vec![
                Value::Text("a@dorm.io".into()),
                Value::Text("b@dorm.io".into()),
            ],
            vec![Value::Null, Value::Int8(100)],
        ],
        column_defaults: vec![None, Some((vec![false, true], Some("now()".into())))],
        on_conflict: Some(OnConflict {
            target_columns: vec!["email".into()],
            action: OnConflictAction::DoNothing,
        }),
        returning: vec![ReturningItem::Column("guest_id".into())],
        tag: None,
    };
    let c_im = compile_insert_many(&im);
    insta::assert_snapshot!("insert_many_mixed_defaults", c_im.sql);
}

#[test]
fn golden_update_and_delete_returning() {
    let upd = UpdateStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        table_alias: None,
        sets: vec![
            (
                "peanut_points".into(),
                UpdateValue::Expr(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: Some("guest".into()),
                        name: "peanut_points".into(),
                    }),
                    op: BinOp::Add,
                    right: Box::new(Expr::Param {
                        value: Value::Int8(10),
                        pg_type: PgType::Int8,
                    }),
                }),
            ),
            (
                "first_name".into(),
                UpdateValue::Param(Value::Text("Jumbo".into()), PgType::Text),
            ),
        ],
        from: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Column {
                table: Some("guest".into()),
                name: "guest_id".into(),
            }),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Int8(1),
                pg_type: PgType::Int8,
            }),
        }),
        returning: vec![
            ReturningItem::Old("peanut_points".into()),
            ReturningItem::New("peanut_points".into()),
        ],
        tag: None,
        origin: None,
    };
    let c_upd = compile_update(&upd);
    assert_eq!(
        c_upd.sql,
        concat!(
            "UPDATE dorm.guest\n",
            "SET\n",
            "  peanut_points = peanut_points + $1,\n",
            "  first_name = $2\n",
            "WHERE guest_id = $3\n",
            "RETURNING OLD.peanut_points, NEW.peanut_points"
        )
    );

    let del = DeleteStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        table_alias: None,
        using: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Column {
                table: Some("guest".into()),
                name: "guest_id".into(),
            }),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Int8(9),
                pg_type: PgType::Int8,
            }),
        }),
        returning: vec![ReturningItem::Column("guest_id".into())],
        tag: Some("dorm.delete_guest".into()),
    };
    let c_del = compile_delete(&del);
    insta::assert_snapshot!("delete_guest_returning", c_del.sql);
}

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
    insta::assert_snapshot!("merge_all_actions_and_returning", c_merge.sql);
}

#[test]
fn golden_insert_expr_values() -> Result<(), Box<dyn std::error::Error>> {
    let geom_expr = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("ST_GeomFromText")?,
        args: vec![
            Expr::Param {
                value: Value::Text("POINT(10 20)".into()),
                pg_type: PgType::Text,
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
    let ins = InsertStmt {
        schema: Some("dorm".into()),
        table: "dormitory".into(),
        columns: vec!["name".into(), "location".into()],
        values: vec![
            InsertValue::Param(Value::Text("Savanna".into()), PgType::Text),
            InsertValue::Expr(geom_expr),
        ],
        on_conflict: None,
        returning: vec![ReturningItem::Column("dormitory_id".into())],
        tag: None,
    };
    let c_ins = compile_insert(&ins);
    insta::assert_snapshot!("insert_expr_values", c_ins.sql);
    assert_eq!(c_ins.params.len(), 3);
    Ok(())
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
    insta::assert_snapshot!("merge_expr_values", c_merge.sql);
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
    insta::assert_snapshot!("with_writable_cte_merge_on_false_source_col", compiled.sql);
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
    insta::assert_snapshot!("merge_returning_qualified_overlapping_exprs", compiled.sql);
    Ok(())
}

#[test]
fn update_and_delete_returning_aliases_quote_and_avoid_double_as() {
    let upd = UpdateStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        table_alias: None,
        sets: vec![(
            "first_name".into(),
            UpdateValue::Param(Value::Text("Jumbo".into()), PgType::Text),
        )],
        from: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Column {
                table: Some("guest".into()),
                name: "guest_id".into(),
            }),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Int8(1),
                pg_type: PgType::Int8,
            }),
        }),
        returning: vec![
            ReturningItem::Aliased {
                item: Box::new(ReturningItem::Old("first_name".into())),
                alias: "prev".into(),
            },
            ReturningItem::Aliased {
                item: Box::new(ReturningItem::New("first_name".into())),
                alias: "curr".into(),
            },
            ReturningItem::Aliased {
                item: Box::new(ReturningItem::Column("email".into())),
                alias: "prev email".into(),
            },
            ReturningItem::Aliased {
                item: Box::new(ReturningItem::Qualified("guest".into(), "guest_id".into())),
                alias: "order".into(),
            },
            ReturningItem::Aliased {
                item: Box::new(ReturningItem::Expr {
                    expr: Expr::Column {
                        table: Some("guest".into()),
                        name: "peanut_points".into(),
                    },
                    alias: Some("ignored".into()),
                }),
                alias: "pts".into(),
            },
        ],
        tag: None,
        origin: None,
    };
    let upd_sql = compile_update(&upd).sql;
    assert!(
        upd_sql.ends_with(concat!(
            "RETURNING ",
            "OLD.first_name AS prev, ",
            "NEW.first_name AS curr, ",
            "email AS \"prev email\", ",
            "guest.guest_id AS \"order\", ",
            "peanut_points AS pts"
        )),
        "unexpected UPDATE SQL:\n{upd_sql}"
    );
    assert!(upd.returning[4].expr().is_some());
    assert!(upd.returning[0].expr().is_none());

    let del = DeleteStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        table_alias: None,
        using: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Column {
                table: Some("guest".into()),
                name: "guest_id".into(),
            }),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Int8(1),
                pg_type: PgType::Int8,
            }),
        }),
        returning: vec![ReturningItem::Aliased {
            item: Box::new(ReturningItem::Old("first_name".into())),
            alias: "deleted_name".into(),
        }],
        tag: None,
    };
    assert!(compile_delete(&del)
        .sql
        .ends_with("RETURNING OLD.first_name AS deleted_name"));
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
