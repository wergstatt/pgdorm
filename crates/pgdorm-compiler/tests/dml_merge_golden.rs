#![allow(clippy::cognitive_complexity, clippy::too_many_lines)]

use pgdorm_compiler::{
    compile_cti_insert, compile_delete, compile_insert, compile_insert_many,
    compile_insert_subtype, compile_merge, compile_update, BinOp, CtiInsertStep, CtiInsertStmt,
    DeleteStmt, Expr, FuncExpr, FuncName, InsertManyStmt, InsertStmt, InsertSubtypeStmt,
    InsertValue, MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt, MergeValue,
    OnConflict, OnConflictAction, ReturningItem, UpdateStmt, UpdateValue,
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
    assert!(c_ins
        .sql
        .contains("currval(pg_get_serial_sequence('dorm.dormitory', 'dormitory_id'))"));
    assert!(c_ins.sql.contains(
        "ON CONFLICT (reference_code) DO UPDATE SET reference_code = EXCLUDED.reference_code\nWHERE booking.reference_code <> $2"
    ));
    assert!(c_ins.sql.contains(
        "RETURNING OLD.reference_code, NEW.reference_code\n/* op:dorm.upsert_booking */"
    ));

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
    assert!(c_im.sql.contains("CASE WHEN u.p1 THEN u.c1 ELSE now() END"));
    assert!(c_im
        .sql
        .contains("WITH ORDINALITY AS u(c0, c1, p1, ord)\nORDER BY u.ord"));
    assert!(c_im.sql.contains("ON CONFLICT (email) DO NOTHING"));
}

#[test]
fn golden_update_delete_merge_and_cti_dml() {
    let upd = UpdateStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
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
    assert_eq!(
        c_del.sql,
        "DELETE FROM dorm.guest\nWHERE guest_id = $1\nRETURNING guest_id\n/* op:dorm.delete_guest */"
    );

    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "guest".into(),
        source: MergeSource::Table {
            schema: None,
            table: "stage_guest_feed".into(),
            is_temp: true,
        },
        on: vec![("email".into(), "email".into())],
        target_filter: None,
        clauses: vec![
            MergeClause {
                matched: true,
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
                matched: true,
                action: MergeAction::Delete,
            },
            MergeClause {
                matched: false,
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
                matched: false,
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
    assert!(c_merge
        .sql
        .starts_with("MERGE INTO dorm.guest AS t\nUSING pg_temp.stage_guest_feed AS s"));
    assert!(c_merge
        .sql
        .contains("  UPDATE SET\n    first_name = s.first_name,\n    updated_at = now()"));
    assert!(c_merge.sql.contains("WHEN MATCHED THEN\n  DELETE"));
    assert!(c_merge.sql.contains("WHEN NOT MATCHED THEN\n  DO NOTHING"));
    assert!(c_merge
        .sql
        .contains("RETURNING\n  merge_action(),\n  OLD.first_name,\n  NEW.first_name,\n  t.email"));

    let cti = CtiInsertStmt {
        root_schema: Some("dorm".into()),
        root_table: "task".into(),
        root_cols: vec!["summary".into()],
        root_values: vec![InsertValue::Param(
            Value::Text("Clean".into()),
            PgType::Text,
        )],
        root_returning_cols: vec!["task_id".into(), "summary".into()],
        steps: vec![CtiInsertStep {
            schema: Some("dorm".into()),
            table: "cleaning_task".into(),
            pk_name: "task_id".into(),
            disc_name: Some("task_kind_id".into()),
            extra_cols: vec![("extra_towels".into(), Value::Int4(4), PgType::Int4)],
            returning_cols: vec!["task_id".into(), "extra_towels".into()],
        }],
        returning: vec![
            ("_pgdorm_cti_0".into(), "task_id".into()),
            ("_pgdorm_cti_1".into(), "extra_towels".into()),
        ],
        tag: None,
    };
    let c_cti = compile_cti_insert(&cti);
    assert!(c_cti.sql.starts_with("WITH _pgdorm_cti_0 AS ("));
    assert!(c_cti.sql.contains("_pgdorm_cti_1 AS ("));

    let sub_ins = InsertSubtypeStmt {
        schema: Some("dorm".into()),
        table: "cleaning_task".into(),
        pk_name: "task_id".into(),
        columns: vec!["task_id".into(), "extra_towels".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Int4(4), PgType::Int4),
        ],
        sub_returning_cols: vec!["task_id".into(), "extra_towels".into()],
        ancestors: vec![(Some("dorm".into()), "task".into())],
        hydrate_table: true,
        returning: vec![
            ("_pgdorm_sub".into(), "task_id".into()),
            ("task".into(), "summary".into()),
        ],
        tag: None,
    };
    let c_sub = compile_insert_subtype(&sub_ins);
    assert!(c_sub.sql.starts_with("WITH _pgdorm_sub AS ("));
    assert!(c_sub.sql.contains("JOIN dorm.task USING (task_id)"));
}

#[test]
fn golden_insert_expr_and_merge_expr_values() -> Result<(), Box<dyn std::error::Error>> {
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
    assert_eq!(
        c_ins.sql,
        concat!(
            "INSERT INTO dorm.dormitory (name, location)\n",
            "VALUES ($1, ST_GeomFromText($2, $3))\n",
            "RETURNING dormitory_id"
        )
    );
    assert_eq!(c_ins.params.len(), 3);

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
        target_filter: None,
        clauses: vec![
            MergeClause {
                matched: true,
                action: MergeAction::Update {
                    sets: vec![
                        ("location".into(), MergeValue::Expr(stage_geom.clone())),
                        ("note".into(), MergeValue::Expr(coalesce_note)),
                    ],
                },
            },
            MergeClause {
                matched: false,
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
    assert_eq!(
        c_merge.sql,
        concat!(
            "MERGE INTO dorm.dormitory AS t\n",
            "USING pg_temp.stage_dorm AS s\n",
            "ON t.code = s.code\n",
            "WHEN MATCHED THEN\n",
            "  UPDATE SET\n",
            "    location = ST_GeomFromText(s.wkt, $1),\n",
            "    note = coalesce(s.note, t.note)\n",
            "WHEN NOT MATCHED THEN\n",
            "  INSERT (code, location)\n",
            "  VALUES (s.code, ST_GeomFromText(s.wkt, $2))\n",
            "RETURNING t.code"
        )
    );
    assert_eq!(c_merge.params.len(), 2);
    Ok(())
}
