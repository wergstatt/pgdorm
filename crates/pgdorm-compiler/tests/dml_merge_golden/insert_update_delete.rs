//! `INSERT`, `INSERT ... ON CONFLICT`, `UPDATE`, and `DELETE` golden tests.

use pgdorm_compiler::{
    compile_delete, compile_insert, compile_insert_many, compile_update, BinOp, DeleteStmt, Expr,
    FuncExpr, FuncName, InsertManyStmt, InsertStmt, InsertValue, OnConflict, OnConflictAction,
    ReturningItem, UpdateStmt, UpdateValue,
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
    assert_dml_merge_snapshot!("insert_currval_on_conflict_old_new", c_ins.sql);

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
    assert_dml_merge_snapshot!("insert_many_mixed_defaults", c_im.sql);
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
    assert_dml_merge_snapshot!("delete_guest_returning", c_del.sql);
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
    assert_dml_merge_snapshot!("insert_expr_values", c_ins.sql);
    assert_eq!(c_ins.params.len(), 3);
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
