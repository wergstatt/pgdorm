//! INSERT, UPDATE, DELETE, ON CONFLICT, and RETURNING probe tests.

use pgdorm_compiler::{
    compile_coverage_probe, finalize_probe_hits, BinOp, DeleteStmt, Expr, FromTable,
    InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, MergeAction, MergeClause,
    MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt, MergeValue, OnConflict,
    OnConflictAction, ProbeSkipReason, ProbeTiming, QueryAst, ReturningItem, SqlBranchKind,
    UpdateStmt, UpdateValue,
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

#[test]
fn soundness_dml_nulls_not_distinct_and_returning_post_images() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let ret_case = |col_name: &str| ReturningItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("room"), col_name)),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(50)),
                },
                txt_p("hi"),
            )],
            else_expr: Some(Box::new(txt_p("lo"))),
        },
        alias: None,
    };

    // 1) UPDATE ... RETURNING post-image (Param + Expr sets + EqIsTrue/And/Or/Not coverage).
    let upd = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![
            (
                "capacity".into(),
                UpdateValue::Param(Value::Int4(100), PgType::Int4),
            ),
            (
                "notes".into(),
                UpdateValue::Expr(func(
                    "coalesce",
                    vec![col(Some("room"), "notes"), txt_p("n")],
                )),
            ),
        ],
        from: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(i32_p(1)),
        }),
        returning: vec![
            ret_case("capacity"),
            ReturningItem::Expr {
                expr: func("nullif", vec![col(Some("room"), "notes"), txt_p("x")]),
                alias: None,
            },
        ],
        tag: None,
        origin: None,
    }));
    let p_upd = compile_coverage_probe(&upd, &schema).unwrap();
    assert!(p_upd
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("CASE WHEN"));

    // 2) Plain INSERT, INSERT MANY, INSERT FROM SELECT with RETURNING CASE.
    let ins_ret = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into(), "notes".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::ParamSlot("cap".into(), PgType::Int4),
            InsertValue::Expr(txt_p("hi")),
        ],
        on_conflict: None,
        returning: vec![
            ret_case("capacity"),
            ret_case("unlisted_col"),
            ReturningItem::Expr {
                expr: Expr::Between {
                    expr: Box::new(col(Some("room"), "capacity")),
                    low: Box::new(i32_p(0)),
                    high: Box::new(i32_p(99)),
                    negated: false,
                },
                alias: None,
            },
            ReturningItem::Expr {
                expr: Expr::Tuple(vec![Expr::AtTimeZone {
                    expr: Box::new(Expr::Cast {
                        expr: Box::new(col(Some("room"), "notes")),
                        pg_type: PgType::Text,
                    }),
                    tz: Box::new(txt_p("UTC")),
                }]),
                alias: None,
            },
        ],
        tag: None,
    }));
    let p_ir = compile_coverage_probe(&ins_ret, &schema).unwrap();
    assert!(p_ir
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));

    let im_ret = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into()],
        column_types: vec![PgType::Int8, PgType::Int4],
        column_arrays: vec![vec![Value::Int8(1)], vec![Value::Int4(100)]],
        column_defaults: Vec::new(),
        on_conflict: None,
        returning: vec![ret_case("capacity")],
        tag: None,
    }));
    let p_imr = compile_coverage_probe(&im_ret, &schema).unwrap();
    assert!(p_imr
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("FROM _cov_msrc_0 AS s"));

    let ifs_ret = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: None,
        returning: vec![ret_case("capacity")],
        tag: None,
    }));
    let p_ifsr = compile_coverage_probe(&ifs_ret, &schema).unwrap();
    assert!(p_ifsr
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("FROM _cov_ssrc_0 AS s"));

    // 3) ON CONFLICT on nullable column `notes` (NULLS NOT DISTINCT check + RETURNING across DO NOTHING / DO UPDATE / DO SELECT).
    for action in [
        OnConflictAction::DoNothing,
        OnConflictAction::DoSelect { lock: None },
        OnConflictAction::DoUpdate {
            sets: vec![(
                "capacity".into(),
                UpdateValue::Expr(Expr::Excluded("capacity".into())),
            )],
            where_clause: Some(Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Lt,
                right: Box::new(Expr::Excluded("capacity".into())),
            })),
        },
    ] {
        let im_nnd = QueryAst::InsertMany(Box::new(InsertManyStmt {
            schema: Some("dorm".into()),
            table: "room".into(),
            columns: vec!["notes".into(), "capacity".into()],
            column_types: vec![PgType::Text, PgType::Int4],
            column_arrays: vec![
                vec![Value::Null, Value::Null],
                vec![Value::Int4(10), Value::Int4(20)],
            ],
            column_defaults: Vec::new(),
            on_conflict: Some(OnConflict {
                target_columns: vec!["notes".into()],
                action,
            }),
            returning: vec![ret_case("capacity")],
            tag: None,
        }));
        let p_nnd = compile_coverage_probe(&im_nnd, &schema).unwrap();
        let sql = &p_nnd.probe_query.as_ref().unwrap().sql;
        assert!(sql.contains("indnullsnotdistinct"));
        assert!(sql.contains("IS NOT DISTINCT FROM"));
    }

    // 4) MERGE RETURNING: (Update + DoNothing), (Delete + Insert + merge_action()), (DoNothing + DoNothing).
    for clauses in [
        vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Update {
                    sets: vec![
                        ("notes".into(), MergeValue::Expr(txt_p("VIP"))),
                        ("capacity".into(), MergeValue::SourceCol("capacity".into())),
                    ],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::DoNothing,
            },
        ],
        vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![("notes".into(), MergeValue::SourceCol("notes".into()))],
                },
            },
        ],
        vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::DoNothing,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::DoNothing,
            },
        ],
    ] {
        let mg = QueryAst::Merge(Box::new(MergeStmt {
            target_schema: Some("dorm".into()),
            target_table: "room".into(),
            source: MergeSource::Table {
                schema: None,
                table: "staging".into(),
                is_temp: true,
            },
            on: vec![("room_id".into(), "room_id".into())],
            on_never: false,
            target_filter: None,
            clauses,
            returning: vec![MergeReturningItem::Expr {
                expr: Expr::Case {
                    whens: vec![(
                        Expr::Binary {
                            left: Box::new(func("merge_action", Vec::new())),
                            op: BinOp::Eq,
                            right: Box::new(txt_p("UPDATE")),
                        },
                        col(Some("room"), "notes"),
                    )],
                    else_expr: Some(Box::new(txt_p("other"))),
                },
                alias: None,
            }],
            tag: None,
        }));
        let p_mg = compile_coverage_probe(&mg, &schema).unwrap();
        assert!(p_mg.probe_query.is_some());
    }
}

#[test]
fn insert_many_column_defaults_unnest_values_and_volatility() {
    let schema = dorm_schema();
    // 1) Mixed default SQL expression in unnest mode emits CASE WHEN u.p{i} THEN u.c{i} ELSE ({def}) END.
    let ins_unnest = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![Value::Text("A".into()), Value::Null],
        ],
        column_defaults: vec![
            None,
            Some((vec![true, false], Some("'default_room'::text".into()))),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoNothing,
        }),
        returning: vec![],
        tag: None,
    };
    let p_unnest =
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_unnest)), &schema).unwrap();
    let sql_unnest = &p_unnest.probe_query.as_ref().unwrap().sql;
    assert!(
        sql_unnest.contains("CASE WHEN u.p1 THEN u.c1 ELSE ('default_room'::text) END AS name"),
        "expected CASE WHEN default mask in unnest CTE:\n{sql_unnest}"
    );
    assert!(
        sql_unnest.contains("AS u(c0, c1, p1, _cov_ord)"),
        "expected bool mask column in unnest alias:\n{sql_unnest}"
    );

    // 2) Mixed default SQL expression in VALUES mode (triggered by array column) emits ({def})::<ty>.
    let ins_values = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "tags".into(), "name".into()],
        column_types: vec![
            PgType::Int8,
            PgType::Array(Box::new(PgType::Text)),
            PgType::Text,
        ],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![
                Value::Array(PgType::Text, vec![Value::Text("x".into())]),
                Value::Array(PgType::Text, vec![]),
            ],
            vec![Value::Text("A".into()), Value::Null],
        ],
        column_defaults: vec![
            None,
            None,
            Some((vec![true, false], Some("lower('VIP')".into()))),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoNothing,
        }),
        returning: vec![],
        tag: None,
    };
    let p_values =
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_values)), &schema).unwrap();
    let sql_values = &p_values.probe_query.as_ref().unwrap().sql;
    assert!(
        sql_values.contains("(lower('VIP'))::TEXT"),
        "expected typed default expr in VALUES CTE:\n{sql_values}"
    );

    // 3) Volatile default callee (e.g. uuidv7() / nextval(...)) is rejected as VolatileFunction,
    //    while string literals containing "random()" and SQL keywords CAST/COALESCE are allowed.
    let ins_vol = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![Value::Text("A".into()), Value::Null],
        ],
        column_defaults: vec![
            None,
            Some((vec![true, false], Some("uuidv7()::text".into()))),
        ],
        on_conflict: None,
        returning: vec![],
        tag: None,
    };
    assert_eq!(
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_vol)), &schema).unwrap_err(),
        ProbeSkipReason::VolatileFunction("uuidv7".into())
    );

    let ins_lit_kw = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![Value::Text("A".into()), Value::Null],
        ],
        column_defaults: vec![
            None,
            Some((
                vec![true, false],
                Some("COALESCE(CAST('random()' AS varchar(32)), 'x'::varchar(10))".into()),
            )),
        ],
        on_conflict: None,
        returning: vec![],
        tag: None,
    };
    assert!(compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_lit_kw)), &schema).is_ok());

    // 4) Omitted server-managed default (`Some((provided, None))`) referenced in ON CONFLICT or
    //    RETURNING marks query unprobeable.
    let ins_srv_conflict = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Null],
            vec![Value::Text("A".into()), Value::Text("B".into())],
        ],
        column_defaults: vec![Some((vec![true, false], None)), None],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoNothing,
        }),
        returning: vec![],
        tag: None,
    };
    assert!(matches!(
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_srv_conflict)), &schema)
            .unwrap_err(),
        ProbeSkipReason::UnsupportedSql(_)
    ));

    let ins_srv_ret = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Null],
            vec![Value::Text("A".into()), Value::Text("B".into())],
        ],
        column_defaults: vec![Some((vec![true, false], None)), None],
        on_conflict: None,
        returning: vec![ReturningItem::Expr {
            expr: func(
                "coalesce",
                vec![
                    col(None, "room_id"),
                    Expr::Param {
                        value: Value::Int8(0),
                        pg_type: PgType::Int8,
                    },
                ],
            ),
            alias: Some("rid".into()),
        }],
        tag: None,
    };
    assert!(matches!(
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_srv_ret)), &schema).unwrap_err(),
        ProbeSkipReason::UnsupportedSql(_)
    ));
}
