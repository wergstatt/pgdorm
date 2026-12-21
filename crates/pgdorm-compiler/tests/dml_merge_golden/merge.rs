//! `MERGE` and writable-CTE golden snapshot tests.

use pgdorm_compiler::{
    compile_merge, compile_with_ctes, BinOp, Expr, FuncExpr, FuncName, MergeAction, MergeMatchKind,
    MergeReturningItem, MergeSource, MergeValue, QueryAst, ReturningItem, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::common::{
    bin, cte_def, func, insert_many_stmt, merge_clause, merge_stmt, p_i32, p_text, qcol, src_col,
    temp_merge_source,
};

#[test]
fn golden_merge_all_actions_and_returning() {
    let mut merge = merge_stmt(
        Some("dorm"),
        "guest",
        temp_merge_source("stage_guest_feed"),
        &[("email", "email")],
        vec![
            merge_clause(
                MergeMatchKind::Matched,
                None,
                MergeAction::Update {
                    sets: vec![
                        src_col("first_name"),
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
            ),
            merge_clause(MergeMatchKind::Matched, None, MergeAction::Delete),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::Insert {
                    columns: vec![src_col("email"), src_col("first_name")],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::DoNothing,
            ),
        ],
    );
    merge.returning = vec![
        MergeReturningItem::MergeAction,
        MergeReturningItem::Old("first_name".into()),
        MergeReturningItem::New("first_name".into()),
        MergeReturningItem::TargetCol("email".into()),
    ];
    merge.tag = Some("dorm.merge_guests".into());
    assert_dml_merge_snapshot!("merge_all_actions_and_returning", compile_merge(&merge).sql);
}

#[test]
fn golden_merge_expr_values() {
    let stage_geom = func(
        "ST_GeomFromText",
        vec![qcol("stage_dorm", "wkt"), p_i32(4326)],
    );
    let coalesce_note = func(
        "coalesce",
        vec![qcol("stage_dorm", "note"), qcol("dormitory", "note")],
    );
    let mut merge = merge_stmt(
        Some("dorm"),
        "dormitory",
        temp_merge_source("stage_dorm"),
        &[("code", "code")],
        vec![
            merge_clause(
                MergeMatchKind::Matched,
                None,
                MergeAction::Update {
                    sets: vec![
                        ("location".into(), MergeValue::Expr(stage_geom.clone())),
                        ("note".into(), MergeValue::Expr(coalesce_note)),
                    ],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::Insert {
                    columns: vec![
                        src_col("code"),
                        ("location".into(), MergeValue::Expr(stage_geom)),
                    ],
                },
            ),
        ],
    );
    merge.returning = vec![MergeReturningItem::TargetCol("code".into())];
    let c_merge = compile_merge(&merge);
    assert_dml_merge_snapshot!("merge_expr_values", c_merge.sql);
    assert_eq!(c_merge.params.len(), 2);
}

#[test]
fn emits_merge_not_matched_by_source_and_conditional_clauses() {
    let mut merge = merge_stmt(
        Some("dorm"),
        "room",
        temp_merge_source("room_stage"),
        &[("room_id", "room_id")],
        vec![
            merge_clause(
                MergeMatchKind::Matched,
                Some(bin(qcol("room_stage", "capacity"), BinOp::Gt, p_i32(0))),
                MergeAction::Update {
                    sets: vec![src_col("capacity")],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                Some(bin(qcol("room_stage", "capacity"), BinOp::Ge, p_i32(1))),
                MergeAction::Insert {
                    columns: vec![src_col("room_id"), src_col("capacity")],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedBySource,
                Some(bin(qcol("room", "capacity"), BinOp::Eq, p_i32(0))),
                MergeAction::Delete,
            ),
            merge_clause(
                MergeMatchKind::NotMatchedBySource,
                None,
                MergeAction::Update {
                    sets: vec![("capacity".into(), MergeValue::Expr(p_i32(0)))],
                },
            ),
        ],
    );
    merge.returning = vec![
        MergeReturningItem::MergeAction,
        MergeReturningItem::TargetCol("room_id".into()),
    ];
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
    let mut ins_cte = insert_many_stmt(
        Some("dorm"),
        "guest",
        &["email", "first_name"],
        vec![PgType::Text, PgType::Text],
        vec![
            vec![Value::Text("a@dorm.io".into())],
            vec![Value::Text("Ada".into())],
        ],
    );
    ins_cte.returning = vec![
        ReturningItem::Column("guest_id".into()),
        ReturningItem::Column("email".into()),
    ];
    let mut merge = merge_stmt(
        Some("dorm"),
        "booking",
        MergeSource::Cte("inserted_guests".into()),
        &[],
        vec![merge_clause(
            MergeMatchKind::NotMatchedByTarget,
            None,
            MergeAction::Insert {
                columns: vec![
                    src_col("guest_id"),
                    (
                        "reference_code".into(),
                        MergeValue::Expr(qcol("inserted_guests", "email")),
                    ),
                ],
            },
        )],
    );
    merge.on_never = true;
    merge.returning = vec![
        MergeReturningItem::TargetCol("booking_id".into()),
        MergeReturningItem::SourceCol("email".into()),
    ];
    merge.tag = Some("dorm.bulk_onboard".into());

    let with_stmt = WithStmt {
        ctes: vec![cte_def(
            "inserted_guests",
            QueryAst::InsertMany(Box::new(ins_cte)),
        )],
        main: QueryAst::Merge(Box::new(merge)),
        tag: Some("dorm.bulk_onboard".into()),
    };
    let compiled = compile_with_ctes(&with_stmt);
    assert_dml_merge_snapshot!("with_writable_cte_merge_on_false_source_col", compiled.sql);
}

#[test]
fn golden_merge_returning_qualified_overlapping_expressions() {
    let concat_names = func(
        "concat",
        vec![
            qcol("guest", "first_name"),
            p_text("/"),
            qcol("stage_guest_feed", "first_name"),
        ],
    );
    let upper_email = func("upper", vec![qcol("guest", "email")]);
    let mut merge = merge_stmt(
        Some("dorm"),
        "guest",
        temp_merge_source("stage_guest_feed"),
        &[("email", "email")],
        vec![
            merge_clause(
                MergeMatchKind::Matched,
                None,
                MergeAction::Update {
                    sets: vec![src_col("first_name")],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::Insert {
                    columns: vec![src_col("email"), src_col("first_name")],
                },
            ),
        ],
    );
    merge.returning = vec![
        MergeReturningItem::MergeAction,
        MergeReturningItem::Expr {
            expr: concat_names,
            alias: Some("name_pair".into()),
        },
        MergeReturningItem::Expr {
            expr: upper_email,
            alias: Some("upper_email".into()),
        },
    ];
    assert_dml_merge_snapshot!(
        "merge_returning_qualified_overlapping_exprs",
        compile_merge(&merge).sql
    );
}

#[test]
fn merge_returning_aliases_emit_as_clauses() {
    let aliased = |item: MergeReturningItem, alias: &str| MergeReturningItem::Aliased {
        item: Box::new(item),
        alias: alias.into(),
    };
    let mut merge = merge_stmt(
        Some("dorm"),
        "guest",
        temp_merge_source("stage_guest_feed"),
        &[("email", "email")],
        vec![merge_clause(
            MergeMatchKind::Matched,
            None,
            MergeAction::Update {
                sets: vec![src_col("first_name")],
            },
        )],
    );
    merge.returning = vec![
        aliased(MergeReturningItem::MergeAction, "op"),
        aliased(MergeReturningItem::Old("first_name".into()), "prev"),
        aliased(MergeReturningItem::New("first_name".into()), "curr"),
        aliased(
            MergeReturningItem::TargetCol("email".into()),
            "target_email",
        ),
        aliased(
            MergeReturningItem::SourceCol("email".into()),
            "source_email",
        ),
    ];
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
