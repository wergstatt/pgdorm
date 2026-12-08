//! Golden SQL and soundness invariant tests for structural SQL AST branch coverage.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, finalize_probe_hits, BinOp,
    CteCycle, CteDef, CteMaterialized, CteSearch, DeleteStmt, Expr, ExtractField, FromTable,
    FuncExpr, FuncName, GroupByItem, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue,
    JoinClause, JoinCondition, JoinKind, LateralJsonbStmt, LockMode, MergeAction, MergeClause,
    MergeReturningItem, MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction, OrderBy,
    ProbeSkipReason, ProbeTiming, QueryAst, ReturningItem, RowLock, RowLockWait, SchemaNullability,
    SearchOrder, SelectColumn, SelectItem, SelectStmt, SetOpKind, SetOpStmt, SqlBranchKind,
    UnnestTable, UpdateStmt, UpdateValue, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

fn func(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse(name).unwrap(),
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    }))
}

fn base_select(table: &str) -> SelectStmt {
    SelectStmt {
        schema: Some("dorm".into()),
        table: table.into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: format!("{table}_id"),
            }),
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: "name".into(),
            }),
        ],
        joins: Vec::new(),
        filter: None,
        group_by: Vec::new(),
        having: None,
        qualify: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: Some("dorm.op".into()),
    }
}

fn dorm_schema() -> SchemaNullability {
    SchemaNullability::from_pairs(
        [
            (
                "dorm.room".into(),
                vec!["room_id".into(), "capacity".into(), "name".into()],
            ),
            ("room".into(), vec!["room_id".into(), "capacity".into()]),
            (
                "dorm.booking".into(),
                vec!["booking_id".into(), "room_id".into()],
            ),
            ("dorm.resident".into(), vec!["resident_id".into()]),
        ],
        ["my_stable_score".into(), "app.rank_room".into()],
    )
}

#[test]
fn golden_where_compound_short_circuit_and_nullability_pruning() {
    let schema = dorm_schema();
    // room.capacity is NOT NULL (prunes `unknown`), room.notes is nullable (emits `unknown`).
    let mut stmt = base_select("room");
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            }),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "notes")),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Text("vip".into()),
                    pg_type: PgType::Text,
                }),
            }),
            op: BinOp::Or,
            right: Box::new(Expr::IsNotNull(Box::new(col(Some("room"), "notes")))),
        }),
    });

    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema).unwrap();
    assert_eq!(probe.timing, ProbeTiming::ReadOnly);
    assert!(!probe.has_row_lock);
    let q = probe.probe_query.as_ref().unwrap();
    // Never emits /* op:... */ tag and never caches prepared statement.
    assert!(q.op_tag.is_none());
    assert!(!q.sql.contains("/* op:"));
    assert!(!q.is_safe_to_cache_prepared);
    let kinds_outcomes: Vec<(&str, &str)> = probe
        .branches
        .iter()
        .map(|b| (b.kind.as_str(), b.outcome.as_str()))
        .collect();
    assert_eq!(
        kinds_outcomes,
        vec![
            ("where_clause", "kept"),
            ("where_clause", "filtered_out"),
            ("where_predicate", "true"),
            ("where_predicate", "false"),
            ("where_predicate", "true"),
            ("where_predicate", "false"),
            ("where_predicate", "unknown"),
            ("where_predicate", "true"),
            ("where_predicate", "false"),
        ]
    );
    insta::assert_snapshot!("where_compound_short_circuit", q.sql);

    // Value invariance: changing Param to Value::Null yields identical catalog!
    let mut stmt_null = base_select("room");
    stmt_null.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Null,
            pg_type: PgType::Int4,
        }),
    });
    let p_null = compile_coverage_probe(&QueryAst::Select(Box::new(stmt_null)), &schema).unwrap();
    assert_eq!(p_null.branches.len(), 2); // single atom omits where_clause, NOT NULL omits unknown
}

#[test]
fn golden_case_coalesce_nullif_and_agg_filter() {
    let schema = dorm_schema();
    let mut stmt = base_select("room");
    stmt.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Ge,
        right: Box::new(Expr::Param {
            value: Value::Int4(1),
            pg_type: PgType::Int4,
        }),
    });
    stmt.items = vec![
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![
                    (
                        Expr::Binary {
                            left: Box::new(col(Some("room"), "capacity")),
                            op: BinOp::Ge,
                            right: Box::new(Expr::Param {
                                value: Value::Int4(10),
                                pg_type: PgType::Int4,
                            }),
                        },
                        Expr::Param {
                            value: Value::Text("large".into()),
                            pg_type: PgType::Text,
                        },
                    ),
                    (
                        Expr::Binary {
                            left: Box::new(col(Some("room"), "capacity")),
                            op: BinOp::Ge,
                            right: Box::new(Expr::Param {
                                value: Value::Int4(4),
                                pg_type: PgType::Int4,
                            }),
                        },
                        Expr::Param {
                            value: Value::Text("medium".into()),
                            pg_type: PgType::Text,
                        },
                    ),
                ],
                else_expr: None, // implicit ELSE NULL still emits `else` arm!
            },
            alias: Some("tier".into()),
        },
        SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![
                    col(Some("room"), "nickname"),
                    col(Some("room"), "notes"), // nullable -> emits `all_null`
                ],
            ),
            alias: Some("label".into()),
        },
        SelectItem::Expr {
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
            alias: Some("safe_cap".into()),
        },
    ];
    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema).unwrap();
    let sql = &probe.probe_query.as_ref().unwrap().sql;
    insta::assert_snapshot!("case_coalesce_nullif_flat", sql);
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm && b.outcome == "else"));
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CoalesceArg && b.outcome == "all_null"));
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::NullifOutcome && b.outcome == "equal"));

    // Now test aggregate FILTER (WHERE ...) + aggregate-arg CASE + HAVING + ROLLUP + QUALIFY + DISTINCT ON + LIMIT!
    let mut staged = base_select("room");
    staged.items = vec![
        SelectItem::Distinct(vec![col(Some("room"), "room_id")]),
        SelectItem::Expr {
            expr: Expr::Func(Box::new(FuncExpr {
                name: FuncName::parse("count").unwrap(),
                args: vec![Expr::Case {
                    whens: vec![(
                        Expr::Binary {
                            left: Box::new(col(Some("room"), "capacity")),
                            op: BinOp::Gt,
                            right: Box::new(Expr::Param {
                                value: Value::Int4(2),
                                pg_type: PgType::Int4,
                            }),
                        },
                        Expr::Param {
                            value: Value::Int4(1),
                            pg_type: PgType::Int4,
                        },
                    )],
                    else_expr: Some(Box::new(Expr::Param {
                        value: Value::Int4(0),
                        pg_type: PgType::Int4,
                    })),
                }],
                distinct: false,
                order_by: Vec::new(),
                within_group: Vec::new(),
                filter: Some(Box::new(Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(Expr::Param {
                        value: Value::Int4(0),
                        pg_type: PgType::Int4,
                    }),
                })),
                over: None,
            })),
            alias: Some("cnt".into()),
        },
        SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![
                    func("sum", vec![col(Some("room"), "capacity")]),
                    Expr::Param {
                        value: Value::Int8(0),
                        pg_type: PgType::Int8,
                    },
                ],
            ),
            alias: Some("total".into()),
        },
        SelectItem::Expr {
            expr: Expr::Func(Box::new(FuncExpr {
                name: FuncName::parse("row_number").unwrap(),
                args: Vec::new(),
                distinct: false,
                order_by: Vec::new(),
                within_group: Vec::new(),
                filter: None,
                over: Some(WindowSpec {
                    partition_by: vec![col(Some("room"), "room_id")],
                    order_by: vec![OrderBy {
                        table: None,
                        column: String::new(),
                        descending: true,
                        nulls_first: false,
                        nulls_last: false,
                        expr: Some(func(
                            "coalesce",
                            vec![
                                col(Some("room"), "notes"),
                                Expr::Param {
                                    value: Value::Text("x".into()),
                                    pg_type: PgType::Text,
                                },
                            ],
                        )),
                    }],
                    frame: None,
                }),
            })),
            alias: Some("rn".into()),
        },
        SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![
                    col(Some("room"), "notes"),
                    Expr::Param {
                        value: Value::Text("fallback".into()),
                        pg_type: PgType::Text,
                    },
                ],
            ),
            alias: Some("bounded_note".into()),
        },
    ];
    staged.group_by = vec![
        GroupByItem::Expr(func(
            "coalesce",
            vec![
                col(Some("room"), "notes"),
                Expr::Param {
                    value: Value::Text("none".into()),
                    pg_type: PgType::Text,
                },
            ],
        )),
        GroupByItem::Rollup(vec![col(Some("room"), "room_id")]),
        GroupByItem::Cube(vec![col(Some("room"), "capacity")]),
        GroupByItem::GroupingSets(vec![vec![col(Some("room"), "name")]]),
    ];
    staged.having = Some(Expr::Binary {
        left: Box::new(func("count", vec![Expr::Star])),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int8(1),
            pg_type: PgType::Int8,
        }),
    });
    staged.qualify = Some(Expr::Binary {
        left: Box::new(Expr::Func(Box::new(FuncExpr {
            name: FuncName::parse("row_number").unwrap(),
            args: Vec::new(),
            distinct: false,
            order_by: Vec::new(),
            within_group: Vec::new(),
            filter: None,
            over: Some(WindowSpec {
                partition_by: vec![col(Some("room"), "room_id")],
                order_by: Vec::new(),
                frame: None,
            }),
        }))),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Int8(1),
            pg_type: PgType::Int8,
        }),
    });
    staged.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(func(
            "nullif",
            vec![
                col(Some("room"), "capacity"),
                Expr::Param {
                    value: Value::Int4(9),
                    pg_type: PgType::Int4,
                },
            ],
        )),
    }];
    staged.limit = Some(5);
    staged.offset = Some(1);
    staged.for_lock = Some(RowLock {
        mode: LockMode::ForUpdate,
        of_tables: Vec::new(),
        wait: RowLockWait::Nowait,
    });

    let staged_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(staged)), &schema).unwrap();
    assert!(staged_probe.has_row_lock);
    let staged_sql = &staged_probe.probe_query.as_ref().unwrap().sql;
    // FOR UPDATE stripped from read-only probe!
    assert!(!staged_sql.contains("FOR UPDATE"));
    assert!(staged_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::AggFilterPredicate));
    assert!(staged_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::HavingPredicate));
    assert!(staged_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::QualifyPredicate));
    insta::assert_snapshot!("select_multi_stage_pipeline", staged_sql);
}

#[test]
fn golden_outer_joins_with_pk_and_fallback_wrapping_and_subqueries() {
    let schema = dorm_schema();
    // 1) LEFT JOIN with known PK + RIGHT JOIN unknown table + FULL JOIN unknown table + LATERAL subquery
    let mut stmt = base_select("unknown_base");
    stmt.schema = None;
    stmt.table_alias = Some("ub".into());
    stmt.joins = vec![
        JoinClause {
            kind: JoinKind::Left,
            schema: Some("dorm".into()),
            table: "booking".into(),
            alias: Some("b".into()),
            condition: JoinCondition::On(vec![(
                "ub".into(),
                "room_id".into(),
                "b".into(),
                "room_id".into(),
            )]),
            extra_filter: Some(Expr::IsNotNull(Box::new(col(Some("b"), "notes")))),
            lateral_subquery: None,
            unnest: None,
        },
        JoinClause {
            kind: JoinKind::Right,
            schema: None,
            table: "cte_r".into(),
            alias: None,
            condition: JoinCondition::Using(vec!["room_id".into()]),
            extra_filter: None,
            lateral_subquery: None,
            unnest: None,
        },
        JoinClause {
            kind: JoinKind::Full,
            schema: None,
            table: "u_tbl".into(),
            alias: Some("u".into()),
            condition: JoinCondition::OnExpr(Expr::Binary {
                left: Box::new(col(Some("ub"), "id")),
                op: BinOp::Eq,
                right: Box::new(col(Some("u"), "id")),
            }),
            extra_filter: None,
            lateral_subquery: None,
            unnest: Some(UnnestTable {
                alias: "u".into(),
                columns: vec!["id".into()],
                column_types: vec![PgType::Int8],
                column_arrays: vec![vec![Value::Int8(1)]],
            }),
        },
        JoinClause {
            kind: JoinKind::Left,
            schema: None,
            table: "lat".into(),
            alias: Some("lat".into()),
            condition: JoinCondition::None,
            extra_filter: None,
            lateral_subquery: Some(Box::new(QueryAst::Select(Box::new({
                let mut sub = base_select("resident");
                sub.filter = Some(Expr::Binary {
                    left: Box::new(col(Some("resident"), "resident_id")),
                    op: BinOp::Gt,
                    right: Box::new(Expr::Param {
                        value: Value::Int8(0),
                        pg_type: PgType::Int8,
                    }),
                });
                sub
            })))),
            unnest: None,
        },
    ];
    // Add uncorrelated IN subquery and correlated EXISTS subquery in WHERE
    let mut uncorr = base_select("room");
    uncorr.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(3),
            pg_type: PgType::Int4,
        }),
    });
    let mut corr = base_select("booking");
    corr.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("ub"), "room_id")),
    });
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::InSubquery {
            expr: Box::new(col(Some("ub"), "room_id")),
            subquery: Box::new(uncorr),
            negated: false,
        }),
        op: BinOp::And,
        right: Box::new(Expr::Exists {
            subquery: Box::new(corr),
            negated: false,
        }),
    });

    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema).unwrap();
    let sql = &probe.probe_query.as_ref().unwrap().sql;
    // Left join onto `booking` uses PK `b.booking_id`, NOT `_cov_j0`!
    assert!(sql.contains("b.booking_id IS NOT NULL"));
    // Unknown base wraps `_cov_base`, unknown right/full/lateral wrap `_cov_j1`, `_cov_j2`, `_cov_j3`.
    assert!(sql.contains("_cov_base"));
    assert!(sql.contains("_cov_j1"));
    assert!(sql.contains("_cov_j2"));
    assert!(sql.contains("_cov_j3"));
    insta::assert_snapshot!("outer_joins_and_subqueries", sql);
}

#[test]
fn golden_set_ops_recursive_cte_and_lateral_jsonb() {
    let schema = dorm_schema();
    // SetOp: UNION, INTERSECT, EXCEPT
    for (op, expected_outcomes) in [
        (SetOpKind::Union, vec!["left_non_empty", "right_non_empty"]),
        (
            SetOpKind::Intersect,
            vec!["matched", "left_only", "right_only"],
        ),
        (SetOpKind::Except, vec!["kept", "excluded"]),
    ] {
        let mut left = base_select("room");
        left.filter = Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(2),
                pg_type: PgType::Int4,
            }),
        });
        let right = base_select("room");
        let ast = QueryAst::SetOp(Box::new(SetOpStmt {
            op,
            left: QueryAst::Select(Box::new(left)),
            right: QueryAst::Select(Box::new(right)),
            order_by: Vec::new(),
            limit: Some(10),
            tag: Some("dorm.setop".into()),
        }));
        let probe = compile_coverage_probe(&ast, &schema).unwrap();
        let set_outcomes: Vec<&str> = probe
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::SetOpBranch)
            .map(|b| b.outcome.as_str())
            .collect();
        assert_eq!(set_outcomes, expected_outcomes);
        if op == SetOpKind::Intersect {
            insta::assert_snapshot!("set_op_intersect", probe.probe_query.as_ref().unwrap().sql);
        }
    }

    // WITH RECURSIVE + SEARCH + CYCLE
    let base = base_select("room");
    let mut step = base_select("tree");
    step.schema = None;
    step.is_cte_ref = true;
    step.filter = Some(Expr::Binary {
        left: Box::new(col(None, "depth")),
        op: BinOp::Lt,
        right: Box::new(Expr::Param {
            value: Value::Int4(5),
            pg_type: PgType::Int4,
        }),
    });
    let mut main = base_select("tree");
    main.schema = None;
    main.is_cte_ref = true;
    let with_ast = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "tree".into(),
            columns: vec!["room_id".into(), "name".into()],
            recursive: true,
            materialized: Some(CteMaterialized::NotMaterialized),
            base: QueryAst::Select(Box::new(base)),
            recursive_step: Some((true, QueryAst::Select(Box::new(step)))),
            search: Some(CteSearch {
                order: SearchOrder::Breadth,
                by_columns: vec!["room_id".into()],
                set_column: "seq".into(),
            }),
            cycle: Some(CteCycle {
                columns: vec!["room_id".into()],
                set_column: "is_cycle".into(),
                using_column: "path".into(),
            }),
        }],
        main: QueryAst::Select(Box::new(main)),
        tag: None,
    }));
    let with_probe = compile_coverage_probe(&with_ast, &schema).unwrap();
    let rec_outcomes: Vec<&str> = with_probe
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::RecursiveCte)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(
        rec_outcomes,
        vec!["base_step", "recursive_step", "cycle_detected"]
    );
    insta::assert_snapshot!(
        "with_recursive_cycle",
        with_probe.probe_query.as_ref().unwrap().sql
    );

    // LateralJsonb
    let lat_ast = QueryAst::LateralJsonb(Box::new(LateralJsonbStmt {
        parent_schema: Some("dorm".into()),
        parent_table: "room".into(),
        parent_cols: vec!["room_id".into(), "name".into()],
        parent_key: "room_id".into(),
        child_schema: Some("dorm".into()),
        child_table: "booking".into(),
        child_fk: "room_id".into(),
        json_fields: vec![("id".into(), "booking_id".into())],
        alias: "bookings".into(),
        child_order_by: Vec::new(),
        parent_filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(1),
                pg_type: PgType::Int4,
            }),
        }),
        child_filter: Some(Expr::Binary {
            left: Box::new(col(Some("booking"), "booking_id")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int8(0),
                pg_type: PgType::Int8,
            }),
        }),
        order_by: Vec::new(),
        limit: Some(10),
        tag: None,
        use_json: false,
    }));
    let lat_probe = compile_coverage_probe(&lat_ast, &schema).unwrap();
    insta::assert_snapshot!(
        "lateral_jsonb_probe",
        lat_probe.probe_query.as_ref().unwrap().sql
    );
}

#[test]
fn golden_dml_update_delete_insert_on_conflict_and_merge() {
    let schema = dorm_schema();
    // 1) UPDATE with no WHERE -> purely result-derived DmlMatch (probe_query is None!)
    let upd_plain = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        sets: vec![(
            "name".into(),
            UpdateValue::Param(Value::Text("A".into()), PgType::Text),
        )],
        from: Vec::new(),
        filter: None,
        returning: Vec::new(),
        tag: None,
    }));
    let p_upd_plain = compile_coverage_probe(&upd_plain, &schema).unwrap();
    assert_eq!(p_upd_plain.timing, ProbeTiming::BeforeMain);
    assert!(p_upd_plain.probe_query.is_none());
    assert_eq!(p_upd_plain.branches.len(), 2);
    assert_eq!(
        finalize_probe_hits(&p_upd_plain, &[], 3, None),
        vec![true, false]
    );
    assert_eq!(
        finalize_probe_hits(&p_upd_plain, &[], 0, None),
        vec![false, true]
    );

    // 2) UPDATE with FROM + WHERE + CASE SET + RETURNING expr
    let upd = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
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
    }));
    let p_upd = compile_coverage_probe(&upd, &schema).unwrap();
    insta::assert_snapshot!("update_from_where", p_upd.probe_query.as_ref().unwrap().sql);

    // 3) DELETE with USING + WHERE
    let del = QueryAst::Delete(Box::new(DeleteStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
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
    insta::assert_snapshot!(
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
    insta::assert_snapshot!(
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
    insta::assert_snapshot!(
        "insert_from_select_targetless_on_conflict",
        p_ins_sel.probe_query.as_ref().unwrap().sql
    );
    assert_eq!(
        finalize_probe_hits(&p_ins_sel, &[], 2, Some(5)),
        vec![true, true]
    );
    assert_eq!(
        finalize_probe_hits(&p_ins_sel, &[], 5, Some(5)),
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
        },
        on: vec![("room_id".into(), "room_id".into())],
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
                matched: true,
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
                matched: false,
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
    insta::assert_snapshot!(
        "merge_unnest_arms",
        p_merge.probe_query.as_ref().unwrap().sql
    );
}

#[test]
fn volatility_allowlist_pg_catalog_and_unprobeable_guards() {
    let schema = dorm_schema();
    // All 22 PostgreSQL read-only STABLE pg_catalog inspection functions MUST be probe-safe!
    let catalog_funcs = [
        "format_type",
        "pg_get_expr",
        "pg_get_indexdef",
        "pg_get_constraintdef",
        "pg_get_viewdef",
        "pg_get_functiondef",
        "pg_get_function_identity_arguments",
        "pg_get_function_result",
        "pg_get_triggerdef",
        "pg_get_partkeydef",
        "pg_get_serial_sequence",
        "pg_get_userbyid",
        "obj_description",
        "col_description",
        "shobj_description",
        "to_regclass",
        "to_regtype",
        "current_schema",
        "current_schemas",
        "current_database",
        "current_user",
        "current_setting",
        "pg_catalog.format_type",
        "my_stable_score",
        "app.rank_room",
    ];
    for fname in catalog_funcs {
        let mut stmt = base_select("room");
        stmt.filter = Some(Expr::IsNotNull(Box::new(func(
            fname,
            vec![col(Some("room"), "name")],
        ))));
        let res = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema);
        assert!(res.is_ok(), "expected `{fname}` to be probe-safe");
    }

    // Side-effecting / volatile functions MUST be rejected as unprobeable!
    let volatile_funcs = [
        "pg_try_advisory_lock",
        "pg_try_advisory_xact_lock",
        "pg_advisory_lock",
        "pg_advisory_xact_lock",
        "set_config",
        "nextval",
        "setval",
        "currval",
        "pg_notify",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "random",
        "uuidv7",
        "clock_timestamp",
        "unknown_user_fn",
    ];
    for fname in volatile_funcs {
        let mut stmt = base_select("room");
        stmt.filter = Some(Expr::IsNotNull(Box::new(func(fname, Vec::new()))));
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema).unwrap_err();
        assert_eq!(
            err.reason_string(),
            format!("volatile_function:{fname}"),
            "expected `{fname}` to be rejected"
        );
    }

    // Writable CTE -> WritableCte
    let writable_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "ins".into(),
            columns: Vec::new(),
            recursive: false,
            materialized: None,
            base: QueryAst::Delete(Box::new(DeleteStmt {
                schema: Some("dorm".into()),
                table: "room".into(),
                using: Vec::new(),
                filter: None,
                returning: vec![ReturningItem::Column("room_id".into())],
                tag: None,
            })),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(base_select("ins"))),
        tag: None,
    }));
    assert_eq!(
        compile_coverage_probe(&writable_cte, &schema).unwrap_err(),
        ProbeSkipReason::WritableCte
    );

    // FOR UPDATE SKIP LOCKED -> SkipLocked
    let mut skip_locked = base_select("room");
    skip_locked.for_lock = Some(RowLock {
        mode: LockMode::ForUpdate,
        of_tables: Vec::new(),
        wait: RowLockWait::SkipLocked,
    });
    assert_eq!(
        compile_coverage_probe(&QueryAst::Select(Box::new(skip_locked)), &schema).unwrap_err(),
        ProbeSkipReason::SkipLocked
    );

    // InsertValue::Currval -> VolatileFunction("currval")
    let currval_ins = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "booking".into(),
        columns: vec!["room_id".into()],
        values: vec![InsertValue::Currval {
            schema: Some("dorm".into()),
            table: "room".into(),
            column: "room_id".into(),
        }],
        on_conflict: None,
        returning: Vec::new(),
        tag: None,
    }));
    assert_eq!(
        compile_coverage_probe(&currval_ins, &schema)
            .unwrap_err()
            .reason_string(),
        "volatile_function:currval"
    );
}

#[test]
fn prepared_slot_substitution_and_extra_expression_variants() {
    let schema = dorm_schema();
    // Prepared query with ParamSlot + EqAnySlot + Between + Cast + Extract + AtTimeZone + Collate + Tuple
    let mut stmt = base_select("room");
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::Between {
            expr: Box::new(col(Some("room"), "capacity")),
            low: Box::new(Expr::ParamSlot {
                name: "lo".into(),
                pg_type: PgType::Int4,
            }),
            high: Box::new(Expr::Cast {
                expr: Box::new(Expr::ParamSlot {
                    name: "hi".into(),
                    pg_type: PgType::Int4,
                }),
                pg_type: PgType::Int4,
            }),
            negated: false,
        }),
        op: BinOp::And,
        right: Box::new(Expr::EqAnySlot {
            expr: Box::new(Expr::Collate {
                expr: Box::new(col(Some("room"), "name")),
                collation: "C".into(),
            }),
            name: "names".into(),
            elem_type: PgType::Text,
        }),
    });
    stmt.items.push(SelectItem::Expr {
        expr: Expr::Extract {
            field: ExtractField::Hour,
            source: Box::new(Expr::AtTimeZone {
                expr: Box::new(func("now", Vec::new())),
                tz: Box::new(Expr::Param {
                    value: Value::Text("UTC".into()),
                    pg_type: PgType::Text,
                }),
            }),
        },
        alias: Some("hr".into()),
    });
    stmt.items.push(SelectItem::Expr {
        expr: Expr::Tuple(vec![
            col(Some("room"), "room_id"),
            col(Some("room"), "capacity"),
        ]),
        alias: None,
    });

    let mut slots = HashMap::new();
    slots.insert("lo".into(), Value::Int4(2));
    slots.insert("hi".into(), Value::Int4(10));
    slots.insert(
        "names".into(),
        Value::Array(PgType::Text, vec![Value::Text("A".into())]),
    );
    let probe =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(stmt)), &schema, &slots)
            .unwrap();
    let pq = probe.probe_query.as_ref().unwrap();
    assert!(pq.param_slots.iter().all(Option::is_none));
    assert!(pq.params.contains(&Value::Int4(2)));
    assert!(pq.params.contains(&Value::Int4(10)));

    // Also test InsertValue::ParamSlot + targetless InsertMany + InsertFromSelect targeted + VALUES InsertMany
    let ins_slot = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into()],
        values: vec![InsertValue::ParamSlot("id".into(), PgType::Int8)],
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let mut islots = HashMap::new();
    islots.insert("id".into(), Value::Int8(42));
    let p_is = compile_coverage_probe_with_slots(&ins_slot, &schema, &islots).unwrap();
    assert_eq!(p_is.static_attempted_rows, Some(1));
    assert_eq!(finalize_probe_hits(&p_is, &[], 0, None), vec![false, true]);

    // InsertMany VALUES fallback (array column + omitted default) with targeted ON CONFLICT DO SELECT
    let ins_many_vals = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "tags".into()],
        column_types: vec![PgType::Int8, PgType::Array(Box::new(PgType::Text))],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![
                Value::Array(PgType::Text, vec![Value::Text("a".into())]),
                Value::Null,
            ],
        ],
        column_defaults: vec![None, Some((vec![true, false], None))],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoSelect {
                lock: Some(LockMode::ForUpdate),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_imv = compile_coverage_probe(&ins_many_vals, &schema).unwrap();
    assert!(p_imv.probe_query.as_ref().unwrap().sql.contains("VALUES"));

    // InsertFromSelect targeted ON CONFLICT DO UPDATE (no WHERE)
    let ins_sel_t = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "name".into(),
                    UpdateValue::Expr(Expr::Excluded("name".into())),
                )],
                where_clause: None,
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_ist = compile_coverage_probe(&ins_sel_t, &schema).unwrap();
    assert!(p_ist.probe_query.as_ref().unwrap().sql.contains("_cov_dup"));

    // Branchless SELECT -> probe_query is None, branches empty!
    let branchless =
        compile_coverage_probe(&QueryAst::Select(Box::new(base_select("room"))), &schema).unwrap();
    assert!(branchless.branches.is_empty());
    assert!(branchless.probe_query.is_none());
}

#[test]
fn slot_substitution_excluded_rewriting_and_stage_edge_cases() {
    let schema = dorm_schema();
    let mut slots = HashMap::new();
    slots.insert("p".into(), Value::Int4(7));
    slots.insert("txt".into(), Value::Text("hi".into()));
    slots.insert(
        "arr".into(),
        Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]),
    );

    let p_slot = || Expr::ParamSlot {
        name: "p".into(),
        pg_type: PgType::Int4,
    };
    let complex_expr = Expr::Binary {
        left: Box::new(Expr::Case {
            whens: vec![(
                Expr::IsBool {
                    expr: Box::new(Expr::Not(Box::new(Expr::IsNull(Box::new(Expr::EqAny {
                        expr: Box::new(col(Some("room"), "capacity")),
                        elem_type: PgType::Int4,
                        values: vec![Value::Int4(1)],
                    }))))),
                    expected: true,
                    negated: false,
                },
                Expr::NeAll {
                    expr: Box::new(col(Some("room"), "capacity")),
                    elem_type: PgType::Int4,
                    values: vec![Value::Int4(9)],
                },
            )],
            else_expr: Some(Box::new(Expr::IsNotNull(Box::new(p_slot())))),
        }),
        op: BinOp::Or,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Exists {
                subquery: Box::new(base_select("booking")),
                negated: false,
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(Expr::InSubquery {
                    expr: Box::new(col(Some("room"), "room_id")),
                    subquery: Box::new(base_select("booking")),
                    negated: false,
                }),
                op: BinOp::And,
                right: Box::new(Expr::Binary {
                    left: Box::new(Expr::ScalarSubquery(Box::new(base_select("booking")))),
                    op: BinOp::Eq,
                    right: Box::new(p_slot()),
                }),
            }),
        }),
    };

    let mut sel = base_select("room");
    sel.items = vec![
        SelectItem::Distinct(Vec::new()),
        SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![
                    col(Some("room"), "notes"),
                    Expr::ParamSlot {
                        name: "txt".into(),
                        pg_type: PgType::Text,
                    },
                ],
            ),
            alias: Some("n".into()),
        },
        SelectItem::Expr {
            expr: Expr::Func(Box::new(FuncExpr {
                name: FuncName::parse("count").unwrap(),
                args: vec![Expr::Star],
                distinct: false,
                order_by: Vec::new(),
                within_group: Vec::new(),
                filter: Some(Box::new(Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(p_slot()),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::IsNotNull(Box::new(col(Some("room"), "notes")))),
                })),
                over: None,
            })),
            alias: Some("c".into()),
        },
    ];
    sel.joins = vec![JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: "other_t".into(),
        alias: Some("o".into()),
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("o"), "room_id")),
        }),
        extra_filter: Some(Expr::Binary {
            left: Box::new(col(Some("o"), "x")),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
        lateral_subquery: None,
        unnest: None,
    }];
    sel.filter = Some(complex_expr);
    sel.group_by = vec![
        GroupByItem::Expr(col(Some("room"), "room_id")),
        GroupByItem::Rollup(vec![col(Some("room"), "capacity")]),
        GroupByItem::Cube(vec![col(Some("room"), "name")]),
        GroupByItem::GroupingSets(vec![vec![col(Some("room"), "notes")]]),
    ];
    sel.having = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(func("count", vec![Expr::Star])),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
        op: BinOp::Or,
        right: Box::new(Expr::Binary {
            left: Box::new(func("sum", vec![col(Some("room"), "capacity")])),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
    });
    sel.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(p_slot()),
    }];
    sel.limit = Some(5);

    assert!(
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(sel)), &schema, &slots)
            .is_ok()
    );

    let mut lim_sel = base_select("room");
    lim_sel.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(p_slot()),
                },
                Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                },
            )],
            else_expr: Some(Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            })),
        },
        alias: Some("k".into()),
    }];
    lim_sel.limit = Some(3);
    assert!(compile_coverage_probe_with_slots(
        &QueryAst::Select(Box::new(lim_sel)),
        &schema,
        &slots
    )
    .is_ok());

    let mut unnest_sel = base_select("");
    unnest_sel.schema = None;
    unnest_sel.unnest_from = Some(UnnestTable {
        alias: "u".into(),
        columns: vec!["id".into()],
        column_types: vec![PgType::Int8],
        column_arrays: vec![vec![Value::Int8(1)]],
    });
    unnest_sel.joins = vec![JoinClause {
        kind: JoinKind::Right,
        schema: None,
        table: "rhs".into(),
        alias: Some("r".into()),
        condition: JoinCondition::None,
        extra_filter: Some(Expr::Binary {
            left: Box::new(col(Some("u"), "id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("r"), "id")),
        }),
        lateral_subquery: None,
        unnest: None,
    }];
    assert!(compile_coverage_probe(&QueryAst::Select(Box::new(unnest_sel)), &schema).is_ok());

    let set_ast = QueryAst::SetOp(Box::new(SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(base_select("room"))),
        right: QueryAst::Select(Box::new(base_select("room"))),
        order_by: Vec::new(),
        limit: None,
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&set_ast, &schema, &slots).is_ok());

    let with_mat = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "m".into(),
            columns: Vec::new(),
            recursive: true,
            materialized: Some(CteMaterialized::Materialized),
            base: QueryAst::Select(Box::new(base_select("room"))),
            recursive_step: Some((false, QueryAst::Select(Box::new(base_select("m"))))),
            search: Some(CteSearch {
                order: SearchOrder::Depth,
                by_columns: vec!["room_id".into()],
                set_column: "seq".into(),
            }),
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(base_select("m"))),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&with_mat, &schema, &slots).is_ok());

    let excl_expr = Expr::Binary {
        left: Box::new(Expr::Between {
            expr: Box::new(Expr::Cast {
                expr: Box::new(Expr::Collate {
                    expr: Box::new(Expr::Excluded("name".into())),
                    collation: "C".into(),
                }),
                pg_type: PgType::Text,
            }),
            low: Box::new(Expr::Param {
                value: Value::Text("a".into()),
                pg_type: PgType::Text,
            }),
            high: Box::new(Expr::Param {
                value: Value::Text("z".into()),
                pg_type: PgType::Text,
            }),
            negated: false,
        }),
        op: BinOp::And,
        right: Box::new(Expr::Case {
            whens: vec![(
                Expr::IsBool {
                    expr: Box::new(Expr::Not(Box::new(Expr::IsNull(Box::new(
                        Expr::IsNotNull(Box::new(Expr::EqAny {
                            expr: Box::new(Expr::Excluded("room_id".into())),
                            elem_type: PgType::Int8,
                            values: vec![Value::Int8(1)],
                        })),
                    ))))),
                    expected: true,
                    negated: false,
                },
                Expr::NeAll {
                    expr: Box::new(Expr::Excluded("room_id".into())),
                    elem_type: PgType::Int8,
                    values: vec![Value::Int8(2)],
                },
            )],
            else_expr: Some(Box::new(Expr::Binary {
                left: Box::new(Expr::Tuple(vec![Expr::Extract {
                    field: ExtractField::Year,
                    source: Box::new(Expr::AtTimeZone {
                        expr: Box::new(func("now", Vec::new())),
                        tz: Box::new(Expr::Excluded("tz".into())),
                    }),
                }])),
                op: BinOp::IsDistinctFrom,
                right: Box::new(Expr::Tuple(vec![Expr::Param {
                    value: Value::Int4(2026),
                    pg_type: PgType::Int4,
                }])),
            })),
        }),
    };
    let ins_excl = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Expr(func(
                "coalesce",
                vec![
                    Expr::ParamSlot {
                        name: "txt".into(),
                        pg_type: PgType::Text,
                    },
                    Expr::Param {
                        value: Value::Text("d".into()),
                        pg_type: PgType::Text,
                    },
                ],
            )),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "name".into(),
                    UpdateValue::Expr(Expr::Excluded("name".into())),
                )],
                where_clause: Some(Box::new(excl_expr)),
            },
        }),
        returning: vec![ReturningItem::Expr {
            expr: p_slot(),
            alias: None,
        }],
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&ins_excl, &schema, &slots).is_ok());

    let im_tless = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into()],
        column_types: vec![PgType::Int8],
        column_arrays: vec![vec![Value::Int8(1), Value::Int8(2)]],
        column_defaults: Vec::new(),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_imt = compile_coverage_probe_with_slots(&im_tless, &schema, &slots).unwrap();
    assert_eq!(p_imt.static_attempted_rows, Some(2));

    let ifs_slots = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: None,
        returning: Vec::new(),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&ifs_slots, &schema, &slots).is_ok());

    let upd_s = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        sets: vec![("capacity".into(), UpdateValue::Expr(p_slot()))],
        from: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Eq,
            right: Box::new(p_slot()),
        }),
        returning: Vec::new(),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&upd_s, &schema, &slots).is_ok());

    let del_s = QueryAst::Delete(Box::new(DeleteStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        using: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Eq,
            right: Box::new(p_slot()),
        }),
        returning: Vec::new(),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&del_s, &schema, &slots).is_ok());

    let merge_sel = QueryAst::Merge(Box::new(MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Select(Box::new(base_select("booking"))),
        on: vec![("room_id".into(), "room_id".into())],
        target_filter: None,
        clauses: vec![
            MergeClause {
                matched: true,
                action: MergeAction::Delete,
            },
            MergeClause {
                matched: false,
                action: MergeAction::DoNothing,
            },
        ],
        returning: vec![MergeReturningItem::Expr {
            expr: func("nullif", vec![col(Some("t"), "capacity"), p_slot()]),
            alias: Some("x".into()),
        }],
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&merge_sel, &schema, &slots).is_ok());

    let lat_s = QueryAst::LateralJsonb(Box::new(LateralJsonbStmt {
        parent_schema: Some("dorm".into()),
        parent_table: "room".into(),
        parent_cols: vec!["room_id".into()],
        parent_key: "room_id".into(),
        child_schema: Some("dorm".into()),
        child_table: "booking".into(),
        child_fk: "room_id".into(),
        json_fields: vec![("id".into(), "booking_id".into())],
        alias: "bs".into(),
        child_order_by: Vec::new(),
        parent_filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
        child_filter: None,
        order_by: Vec::new(),
        limit: None,
        tag: None,
        use_json: true,
    }));
    assert!(compile_coverage_probe_with_slots(&lat_s, &schema, &slots).is_ok());

    assert_eq!(ProbeSkipReason::NoAst.to_string(), "no_ast");
    assert_eq!(SqlBranchKind::HavingClause.as_str(), "having_clause");
    assert_eq!(SqlBranchKind::QualifyClause.as_str(), "qualify_clause");
    assert_eq!(SqlBranchKind::AggFilterClause.as_str(), "agg_filter_clause");
    let mut json_sel = base_select("room");
    json_sel.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "meta")),
            op: BinOp::JsonText,
            right: Box::new(Expr::Param {
                value: Value::Text("k".into()),
                pg_type: PgType::Text,
            }),
        }),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Text("v".into()),
            pg_type: PgType::Text,
        }),
    });
    let jp = compile_coverage_probe(&QueryAst::Select(Box::new(json_sel)), &schema).unwrap();
    assert!(jp.branches.iter().any(|b| b.outcome == "unknown"));
}
