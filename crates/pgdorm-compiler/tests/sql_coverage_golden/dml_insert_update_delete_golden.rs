//! Golden UPDATE, DELETE, INSERT ON CONFLICT, and MERGE probe tests.

use pgdorm_compiler::{
    compile_coverage_probe, finalize_probe_hits, BinOp, DeleteStmt, Expr, FromTable,
    InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, MergeAction, MergeClause,
    MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt, MergeValue, OnConflict,
    OnConflictAction, ProbeTiming, QueryAst, ReturningItem, SqlBranchKind, UpdateStmt, UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn golden_dml_update_delete_insert_on_conflict_and_merge() {
    let schema = dorm_schema();
    // 1) UPDATE with no WHERE -> purely result-derived DmlMatch (probe_query is None!)
    let upd_plain = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "name".into(),
            UpdateValue::Param(Value::Text("A".into()), PgType::Text),
        )],
        from: Vec::new(),
        filter: None,
        returning: Vec::new(),
        tag: None,
        origin: None,
    }));
    let p_upd_plain = compile_coverage_probe(&upd_plain, &schema).unwrap();
    assert_eq!(p_upd_plain.timing, ProbeTiming::BeforeMain);
    assert!(p_upd_plain.probe_query.is_none());
    assert_eq!(p_upd_plain.branches.len(), 2);
    assert_eq!(
        finalize_probe_hits(&p_upd_plain, &[], Some(3), None),
        vec![true, false]
    );
    assert_eq!(
        finalize_probe_hits(&p_upd_plain, &[], Some(0), None),
        vec![false, true]
    );
    assert_eq!(
        finalize_probe_hits(&p_upd_plain, &[], None, None),
        vec![false, false]
    );

    // 2) UPDATE with FROM + WHERE + CASE SET + RETURNING expr
    let upd = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "name".into(),
            UpdateValue::Expr(func(
                "coalesce",
                vec![
                    col(Some("room"), "notes"),
                    Expr::Param {
                        value: Value::Text("std".into()),
                        pg_type: PgType::Text,
                    },
                ],
            )),
        )],
        from: vec![FromTable {
            schema: Some("dorm".into()),
            table: "booking".into(),
            alias: Some("b".into()),
            is_cte_ref: false,
            unnest: None,
        }],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("b"), "room_id")),
        }),
        returning: vec![ReturningItem::Expr {
            expr: func(
                "nullif",
                vec![
                    col(Some("room"), "capacity"),
                    Expr::Param {
                        value: Value::Int4(0),
                        pg_type: PgType::Int4,
                    },
                ],
            ),
            alias: Some("cap".into()),
        }],
        tag: None,
        origin: None,
    }));
    let p_upd = compile_coverage_probe(&upd, &schema).unwrap();
    assert_golden_snapshot!("update_from_where", p_upd.probe_query.as_ref().unwrap().sql);

    // 3) DELETE with USING + WHERE
    let del = QueryAst::Delete(Box::new(DeleteStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        using: vec![FromTable {
            schema: Some("dorm".into()),
            table: "booking".into(),
            alias: Some("b".into()),
            is_cte_ref: false,
            unnest: None,
        }],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("b"), "room_id")),
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_del = compile_coverage_probe(&del, &schema).unwrap();
    assert!(p_del.probe_query.is_some());
    assert_eq!(p_del.branches[0].kind, SqlBranchKind::DmlMatch);

    // 4) INSERT ... ON CONFLICT (room_id) DO UPDATE WHERE ... (EXCLUDED -> s)
    let ins_oc = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Text("Loft".into()), PgType::Text),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "name".into(),
                    UpdateValue::Expr(func(
                        "coalesce",
                        vec![
                            Expr::Excluded("name".into()),
                            Expr::Param {
                                value: Value::Text("fallback".into()),
                                pg_type: PgType::Text,
                            },
                        ],
                    )),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(col(Some("room"), "name")),
                    op: BinOp::Ne,
                    right: Box::new(Expr::Excluded("name".into())),
                })),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_ins_oc = compile_coverage_probe(&ins_oc, &schema).unwrap();
    assert_golden_snapshot!(
        "insert_on_conflict_do_update_where",
        p_ins_oc.probe_query.as_ref().unwrap().sql
    );

    // 5) INSERT MANY ... ON CONFLICT (room_id) DO NOTHING (intra-batch duplicate NULLS DISTINCT!)
    let ins_many = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(1)],
            vec![Value::Text("A".into()), Value::Text("B".into())],
        ],
        column_defaults: Vec::new(),
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoNothing,
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_ins_many = compile_coverage_probe(&ins_many, &schema).unwrap();
    assert_golden_snapshot!(
        "insert_many_on_conflict_unnest",
        p_ins_many.probe_query.as_ref().unwrap().sql
    );

    // 6) Targetless INSERT ... SELECT ON CONFLICT DO NOTHING (`needs_attempted_count == true`)
    let ins_sel = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_ins_sel = compile_coverage_probe(&ins_sel, &schema).unwrap();
    assert!(p_ins_sel.needs_attempted_count);
    assert_golden_snapshot!(
        "insert_from_select_targetless_on_conflict",
        p_ins_sel.probe_query.as_ref().unwrap().sql
    );
    assert_eq!(
        finalize_probe_hits(&p_ins_sel, &[], Some(2), Some(5)),
        vec![true, true]
    );
    assert_eq!(
        finalize_probe_hits(&p_ins_sel, &[], Some(5), Some(5)),
        vec![true, false]
    );

    // 7) MERGE with Unnest source + target_filter + MATCHED/NOT MATCHED arms + CASE
    let merge = QueryAst::Merge(Box::new(MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Unnest {
            table: Some("staging".into()),
            columns: vec!["room_id".into(), "name".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![vec![Value::Int8(1)], vec![Value::Text("S".into())]],
            column_defaults: vec![],
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            }),
        }),
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![(
                        "name".into(),
                        MergeValue::Expr(func(
                            "coalesce",
                            vec![
                                col(Some("staging"), "name"),
                                Expr::Param {
                                    value: Value::Text("d".into()),
                                    pg_type: PgType::Text,
                                },
                            ],
                        )),
                    )],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![
                        ("room_id".into(), MergeValue::SourceCol("room_id".into())),
                        ("name".into(), MergeValue::SourceCol("name".into())),
                    ],
                },
            },
        ],
        returning: vec![MergeReturningItem::MergeAction],
        tag: None,
    }));
    let p_merge = compile_coverage_probe(&merge, &schema).unwrap();
    assert_golden_snapshot!(
        "merge_unnest_arms",
        p_merge.probe_query.as_ref().unwrap().sql
    );
}
