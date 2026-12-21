//! `INSERT`, `INSERT ... ON CONFLICT`, `UPDATE`, and `DELETE` golden tests.

use pgdorm_compiler::{
    compile_delete, compile_insert, compile_insert_many, compile_update, BinOp, Expr, InsertStmt,
    InsertValue, OnConflict, OnConflictAction, ReturningItem, UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::common::{
    bin, delete_stmt, func, insert_many_stmt, p_i32, p_i64, p_text, qcol, update_stmt,
};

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
                where_clause: Some(Box::new(bin(
                    qcol("booking", "reference_code"),
                    BinOp::Ne,
                    p_text("LOCKED"),
                ))),
            },
        }),
        returning: vec![
            ReturningItem::Old("reference_code".into()),
            ReturningItem::New("reference_code".into()),
        ],
        tag: Some("dorm.upsert_booking".into()),
    };
    assert_dml_merge_snapshot!(
        "insert_currval_on_conflict_old_new",
        compile_insert(&ins).sql
    );

    let mut im = insert_many_stmt(
        Some("dorm"),
        "guest",
        &["email", "created_at"],
        vec![PgType::Text, PgType::Timestamptz],
        vec![
            vec![
                Value::Text("a@dorm.io".into()),
                Value::Text("b@dorm.io".into()),
            ],
            vec![Value::Null, Value::Int8(100)],
        ],
    );
    im.column_defaults = vec![None, Some((vec![false, true], Some("now()".into())))];
    im.on_conflict = Some(OnConflict {
        target_columns: vec!["email".into()],
        action: OnConflictAction::DoNothing,
    });
    im.returning = vec![ReturningItem::Column("guest_id".into())];
    assert_dml_merge_snapshot!("insert_many_mixed_defaults", compile_insert_many(&im).sql);
}

#[test]
fn golden_update_and_delete_returning() {
    let upd = update_stmt(
        Some("dorm"),
        "guest",
        vec![
            (
                "peanut_points".into(),
                UpdateValue::Expr(bin(qcol("guest", "peanut_points"), BinOp::Add, p_i64(10))),
            ),
            (
                "first_name".into(),
                UpdateValue::Param(Value::Text("Jumbo".into()), PgType::Text),
            ),
        ],
        Some(bin(qcol("guest", "guest_id"), BinOp::Eq, p_i64(1))),
        vec![
            ReturningItem::Old("peanut_points".into()),
            ReturningItem::New("peanut_points".into()),
        ],
    );
    assert_eq!(
        compile_update(&upd).sql,
        concat!(
            "UPDATE dorm.guest\n",
            "SET\n",
            "  peanut_points = peanut_points + $1,\n",
            "  first_name = $2\n",
            "WHERE guest_id = $3\n",
            "RETURNING OLD.peanut_points, NEW.peanut_points"
        )
    );

    let mut del = delete_stmt(
        Some("dorm"),
        "guest",
        Some(bin(qcol("guest", "guest_id"), BinOp::Eq, p_i64(9))),
        vec![ReturningItem::Column("guest_id".into())],
    );
    del.tag = Some("dorm.delete_guest".into());
    assert_dml_merge_snapshot!("delete_guest_returning", compile_delete(&del).sql);
}

#[test]
fn golden_insert_expr_values() {
    let geom_expr = func("ST_GeomFromText", vec![p_text("POINT(10 20)"), p_i32(4326)]);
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
}

#[test]
fn update_and_delete_returning_aliases_quote_and_avoid_double_as() {
    let aliased = |item: ReturningItem, alias: &str| ReturningItem::Aliased {
        item: Box::new(item),
        alias: alias.into(),
    };
    let guest_eq_1 = || Some(bin(qcol("guest", "guest_id"), BinOp::Eq, p_i64(1)));
    let upd = update_stmt(
        Some("dorm"),
        "guest",
        vec![(
            "first_name".into(),
            UpdateValue::Param(Value::Text("Jumbo".into()), PgType::Text),
        )],
        guest_eq_1(),
        vec![
            aliased(ReturningItem::Old("first_name".into()), "prev"),
            aliased(ReturningItem::New("first_name".into()), "curr"),
            aliased(ReturningItem::Column("email".into()), "prev email"),
            aliased(
                ReturningItem::Qualified("guest".into(), "guest_id".into()),
                "order",
            ),
            aliased(
                ReturningItem::Expr {
                    expr: qcol("guest", "peanut_points"),
                    alias: Some("ignored".into()),
                },
                "pts",
            ),
        ],
    );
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

    let del = delete_stmt(
        Some("dorm"),
        "guest",
        guest_eq_1(),
        vec![aliased(
            ReturningItem::Old("first_name".into()),
            "deleted_name",
        )],
    );
    assert!(compile_delete(&del)
        .sql
        .ends_with("RETURNING OLD.first_name AS deleted_name"));
}
