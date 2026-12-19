//! Golden SQL and soundness invariant tests for structural SQL AST branch coverage.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, compile_select, finalize_probe_hits,
    BinOp, CteCycle, CteDef, CteMaterialized, CteSearch, DeleteStmt, DmlOrigin, Expr, ExprOrigin,
    ExtractField, FromTable, FuncExpr, FuncName, GroupByItem, InsertFromSelectStmt, InsertManyStmt,
    InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind, JoinOrigin, LockMode,
    MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, OnConflict, OnConflictAction, OrderBy, ProbeSkipReason, ProbeTiming, QueryAst,
    ReturningItem, RowLock, RowLockWait, SchemaNullability, SearchOrder, SelectColumn, SelectItem,
    SelectStmt, SetOpKind, SetOpStmt, SqlBranchKind, TableFilterKind, UnnestTable, UpdateStmt,
    UpdateValue, WindowSpec, WithStmt,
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
        from_source: None,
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
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: Some("dorm.op".into()),
    }
}

fn dorm_schema() -> SchemaNullability {
    SchemaNullability::from_not_null([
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
    ])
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
            origin: None,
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
            origin: None,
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
            origin: None,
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
            origin: None,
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
fn golden_set_ops_and_recursive_cte() {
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
}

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
    insta::assert_snapshot!("update_from_where", p_upd.probe_query.as_ref().unwrap().sql);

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
                table_alias: None,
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
    assert_eq!(
        finalize_probe_hits(&p_is, &[], Some(0), None),
        vec![false, true]
    );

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
        origin: None,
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
        origin: None,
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
        table_alias: None,
        sets: vec![("capacity".into(), UpdateValue::Expr(p_slot()))],
        from: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Eq,
            right: Box::new(p_slot()),
        }),
        returning: Vec::new(),
        tag: None,
        origin: None,
    }));
    assert!(compile_coverage_probe_with_slots(&upd_s, &schema, &slots).is_ok());

    let del_s = QueryAst::Delete(Box::new(DeleteStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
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
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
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

    assert_eq!(ProbeSkipReason::NoAst.to_string(), "no_ast");
    assert_eq!(SqlBranchKind::HavingClause.as_str(), "having_clause");
    assert_eq!(SqlBranchKind::AggFilterClause.as_str(), "agg_filter_clause");
}

#[test]
fn soundness_3vl_nullability_and_short_circuit_gating() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Self-LEFT JOIN with alias must NOT nullify preserved left-side `room.name`.
    let mut self_lj = base_select("room");
    self_lj.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("dorm".into()),
        table: "room".into(),
        alias: Some("parent".into()),
        condition: JoinCondition::On(vec![(
            "room".into(),
            "room_id".into(),
            "parent".into(),
            "room_id".into(),
        )]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    self_lj.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "name")),
        op: BinOp::Eq,
        right: Box::new(txt_p("Loft")),
    });
    let p_self_lj = compile_coverage_probe(&QueryAst::Select(Box::new(self_lj)), &schema).unwrap();
    assert!(!p_self_lj
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 2) GROUPING SETS always-present NOT NULL col (`room_id`) + empty GROUPING SETS + concat_ws.
    let mut gs = base_select("room");
    gs.group_by = vec![
        GroupByItem::Expr(col(Some("room"), "name")),
        GroupByItem::Rollup(vec![col(Some("room"), "name")]),
        GroupByItem::GroupingSets(vec![
            vec![col(Some("room"), "room_id")],
            vec![col(Some("room"), "room_id"), col(Some("room"), "capacity")],
        ]),
        GroupByItem::GroupingSets(Vec::new()),
    ];
    gs.having = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let p_gs = compile_coverage_probe(&QueryAst::Select(Box::new(gs)), &schema).unwrap();
    assert!(!p_gs
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::HavingPredicate && b.outcome == "unknown"));

    let mut cw_null = base_select("room");
    cw_null.filter = Some(Expr::Binary {
        left: Box::new(func(
            "concat_ws",
            vec![col(Some("room"), "notes"), col(Some("room"), "name")],
        )),
        op: BinOp::Eq,
        right: Box::new(txt_p("x")),
    });
    let p_cw_null = compile_coverage_probe(&QueryAst::Select(Box::new(cw_null)), &schema).unwrap();
    assert!(p_cw_null.branches.iter().any(|b| b.outcome == "unknown"));

    let mut cw_nn = base_select("room");
    cw_nn.filter = Some(Expr::Binary {
        left: Box::new(func(
            "concat_ws",
            vec![txt_p("-"), col(Some("room"), "notes")],
        )),
        op: BinOp::Eq,
        right: Box::new(txt_p("x")),
    });
    let p_cw_nn = compile_coverage_probe(&QueryAst::Select(Box::new(cw_nn)), &schema).unwrap();
    assert!(!p_cw_nn.branches.iter().any(|b| b.outcome == "unknown"));

    // 3) AND & OR short-circuit guards inside CASE WHEN + nested gated uncorrelated subqueries.
    let mut inner_sub = base_select("booking");
    inner_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "booking_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let mut mid_sub = base_select("resident");
    mid_sub.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("resident"), "resident_id")),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("resident"), "resident_id")),
            op: BinOp::Lt,
            right: Box::new(i32_p(100)),
        }),
    });
    mid_sub.items.push(SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("resident"), "resident_id")),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(1)),
                },
                Expr::Exists {
                    subquery: Box::new(inner_sub),
                    negated: false,
                },
            )],
            else_expr: Some(Box::new(Expr::Param {
                value: Value::Bool(false),
                pg_type: PgType::Bool,
            })),
        },
        alias: Some("nested".into()),
    });
    let mut outer_sc = base_select("room");
    outer_sc.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![
                (
                    Expr::Binary {
                        left: Box::new(Expr::Binary {
                            left: Box::new(col(Some("room"), "capacity")),
                            op: BinOp::Ne,
                            right: Box::new(i32_p(0)),
                        }),
                        op: BinOp::And,
                        right: Box::new(Expr::Binary {
                            left: Box::new(func(
                                "coalesce",
                                vec![col(Some("room"), "notes"), txt_p("fb")],
                            )),
                            op: BinOp::Eq,
                            right: Box::new(txt_p("x")),
                        }),
                    },
                    i32_p(1),
                ),
                (
                    Expr::Binary {
                        left: Box::new(Expr::Binary {
                            left: Box::new(col(Some("room"), "capacity")),
                            op: BinOp::Eq,
                            right: Box::new(i32_p(0)),
                        }),
                        op: BinOp::Or,
                        right: Box::new(Expr::Exists {
                            subquery: Box::new(mid_sub),
                            negated: false,
                        }),
                    },
                    i32_p(2),
                ),
            ],
            else_expr: Some(Box::new(i32_p(0))),
        },
        alias: None,
    }];
    let p_sc = compile_coverage_probe(&QueryAst::Select(Box::new(outer_sc)), &schema).unwrap();
    let sc_sql = &p_sc.probe_query.as_ref().unwrap().sql;
    assert!(sc_sql.contains("IS NOT FALSE"));
    assert!(sc_sql.contains("IS NOT TRUE"));
    assert!(sc_sql.contains(".g[1]"));
    assert!(sc_sql.contains("array_fill(false, ARRAY["));

    // 4) Correlated subqueries referencing outer via ORDER BY, GROUP BY, QUALIFY, OVER, nested EXISTS, LATERAL.
    let mut corr_outer = base_select("room");
    corr_outer.table_alias = Some("r_out".into());
    let mut sub_ob = base_select("booking");
    sub_ob.order_by.push(OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("booking"), "room_id")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("r_out"), "room_id")),
                },
                i32_p(0),
            )],
            else_expr: Some(Box::new(i32_p(1))),
        }),
    });
    let mut sub_gb = base_select("booking");
    sub_gb.group_by = vec![
        GroupByItem::Expr(col(Some("booking"), "room_id")),
        GroupByItem::Rollup(vec![col(Some("booking"), "booking_id")]),
        GroupByItem::GroupingSets(vec![vec![col(Some("r_out"), "room_id")]]),
    ];
    let mut nested_corr = base_select("resident");
    nested_corr.filter = Some(Expr::Binary {
        left: Box::new(col(Some("resident"), "resident_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("r_out"), "room_id")),
    });
    let mut sub_nested = base_select("booking");
    sub_nested.filter = Some(Expr::InSubquery {
        expr: Box::new(col(Some("booking"), "booking_id")),
        subquery: Box::new(nested_corr.clone()),
        negated: false,
    });
    let mut sub_lat = base_select("booking");
    sub_lat.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: "lat".into(),
        alias: Some("lat".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(nested_corr)))),
        unnest: None,
        origin: None,
    });
    corr_outer.items = vec![
        SelectItem::Expr {
            expr: Expr::ScalarSubquery(Box::new(sub_ob)),
            alias: None,
        },
        SelectItem::Expr {
            expr: Expr::Exists {
                subquery: Box::new(sub_gb),
                negated: false,
            },
            alias: None,
        },
        SelectItem::Expr {
            expr: Expr::Exists {
                subquery: Box::new(sub_nested),
                negated: false,
            },
            alias: None,
        },
        SelectItem::Expr {
            expr: Expr::Exists {
                subquery: Box::new(sub_lat),
                negated: false,
            },
            alias: None,
        },
    ];
    let p_corr = compile_coverage_probe(&QueryAst::Select(Box::new(corr_outer)), &schema).unwrap();
    let pq_corr = &p_corr.probe_query.as_ref().unwrap().sql;
    assert!(
        pq_corr.contains("LEFT JOIN LATERAL") && pq_corr.contains("coalesce(bool_or("),
        "correlated subqueries must be probed via LEFT JOIN LATERAL:\n{pq_corr}"
    );
    assert!(
        !pq_corr.contains("_cov_p1"),
        "correlated subqueries must not hoist standalone CTEs:\n{pq_corr}"
    );
    assert!(!p_corr.branches.is_empty());
}

#[test]
fn soundness_six_stage_select_distinct_qualify_and_join_on() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Aggregate internals inside HAVING, QUALIFY, and complex expressions (Between, AtTimeZone, Tuple, Cast, Window).
    let filtered_cnt = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("count").unwrap(),
        args: vec![Expr::Star],
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: Some(Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(i32_p(2)),
        })),
        over: None,
    }));
    let sum_case = func(
        "sum",
        vec![Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(5)),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(0))),
        }],
    );
    let mut agg_sel = base_select("room");
    agg_sel.items = vec![
        SelectItem::Expr {
            expr: func("coalesce", vec![sum_case.clone(), i32_p(0)]),
            alias: Some("sc".into()),
        },
        SelectItem::Expr {
            expr: Expr::Between {
                expr: Box::new(Expr::Cast {
                    expr: Box::new(sum_case.clone()),
                    pg_type: PgType::Int8,
                }),
                low: Box::new(i32_p(0)),
                high: Box::new(i32_p(100)),
                negated: false,
            },
            alias: None,
        },
        SelectItem::Expr {
            expr: Expr::Tuple(vec![Expr::AtTimeZone {
                expr: Box::new(Expr::Func(Box::new(FuncExpr {
                    name: FuncName::parse("max").unwrap(),
                    args: vec![col(Some("room"), "name")],
                    distinct: false,
                    order_by: Vec::new(),
                    within_group: Vec::new(),
                    filter: None,
                    over: Some(WindowSpec {
                        partition_by: vec![sum_case.clone()],
                        order_by: vec![OrderBy {
                            table: None,
                            column: String::new(),
                            descending: false,
                            nulls_first: false,
                            nulls_last: false,
                            expr: Some(sum_case.clone()),
                        }],
                        frame: None,
                    }),
                }))),
                tz: Box::new(txt_p("UTC")),
            }]),
            alias: None,
        },
    ];
    agg_sel.group_by = vec![GroupByItem::Expr(col(Some("room"), "name"))];
    agg_sel.having = Some(Expr::Binary {
        left: Box::new(filtered_cnt.clone()),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    agg_sel.order_by = vec![OrderBy {
        table: Some("room".into()),
        column: "name".into(),
        descending: true,
        nulls_first: true,
        nulls_last: false,
        expr: None,
    }];
    agg_sel.limit = Some(2);
    let p_agg = compile_coverage_probe(&QueryAst::Select(Box::new(agg_sel)), &schema).unwrap();
    let agg_sql = &p_agg.probe_query.as_ref().unwrap().sql;
    assert!(agg_sql.contains("NULLS FIRST"));

    // 2) SELECT DISTINCT with ORDER BY (both unbounded and LIMIT 1 -> projects user items).
    let mut dist_lim = base_select("room");
    dist_lim.items = vec![
        SelectItem::Distinct(Vec::new()),
        SelectItem::Column(SelectColumn {
            table: Some("room".into()),
            name: "name".into(),
        }),
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(3)),
                    },
                    txt_p("big"),
                )],
                else_expr: Some(Box::new(txt_p("small"))),
            },
            alias: Some("sz".into()),
        },
        SelectItem::Expr {
            expr: col(Some("room"), "room_id"),
            alias: Some("_c9".into()),
        },
    ];
    dist_lim.order_by = vec![OrderBy {
        table: Some("room".into()),
        column: "name".into(),
        descending: false,
        nulls_first: false,
        nulls_last: true,
        expr: None,
    }];
    dist_lim.limit = Some(1);
    let p_dl = compile_coverage_probe(&QueryAst::Select(Box::new(dist_lim)), &schema).unwrap();
    let dl_sql = &p_dl.probe_query.as_ref().unwrap().sql;
    assert!(dl_sql.contains("SELECT DISTINCT"));
    assert!(dl_sql.contains("AS _cov_u1"));
    assert!(dl_sql.contains("AS sz"));
    assert!(dl_sql.contains("AS _cov_u3"));

    // 3) ORDER BY CASE under GROUP BY + HAVING + LIMIT 1 (runs in WindowQualify without LIMIT!).
    let mut ob_grp = base_select("room");
    ob_grp.group_by = vec![GroupByItem::Expr(col(Some("room"), "name"))];
    ob_grp.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(func("count", vec![Expr::Star])),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(1)),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(2))),
        }),
    }];
    ob_grp.limit = Some(1);
    let p_ob = compile_coverage_probe(&QueryAst::Select(Box::new(ob_grp)), &schema).unwrap();
    assert!(!p_ob.probe_query.as_ref().unwrap().sql.contains("LIMIT"));

    // 4) LEFT JOIN ON CASE (OnExpr AND On(pairs) + extra_filter) -> pre-join CROSS JOIN probe!
    let mut lj_on = base_select("room");
    lj_on.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("dorm".into()),
        table: "booking".into(),
        alias: None,
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "room_id")),
                op: BinOp::Eq,
                right: Box::new(col(Some("booking"), "room_id")),
            }),
            op: BinOp::And,
            right: Box::new(Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(col(Some("booking"), "booking_id")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    Expr::Param {
                        value: Value::Bool(true),
                        pg_type: PgType::Bool,
                    },
                )],
                else_expr: Some(Box::new(Expr::Param {
                    value: Value::Bool(false),
                    pg_type: PgType::Bool,
                })),
            }),
        }),
        extra_filter: Some(func(
            "coalesce",
            vec![col(Some("booking"), "notes"), txt_p("ok")],
        )),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    lj_on.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("dorm".into()),
        table: "resident".into(),
        alias: Some("res".into()),
        condition: JoinCondition::On(vec![
            (
                "room".into(),
                "room_id".into(),
                "res".into(),
                "resident_id".into(),
            ),
            (
                "room".into(),
                "capacity".into(),
                "res".into(),
                "resident_id".into(),
            ),
        ]),
        extra_filter: Some(Expr::Binary {
            left: Box::new(func(
                "nullif",
                vec![col(Some("res"), "resident_id"), i32_p(0)],
            )),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    let p_lj = compile_coverage_probe(&QueryAst::Select(Box::new(lj_on)), &schema).unwrap();
    assert!(p_lj
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("CROSS JOIN"));
}

#[test]
fn soundness_set_ops_recursive_cycle_and_bounded_lateral() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };

    // 1) EXCEPT ALL, INTERSECT ALL, UNION ALL LIMIT 1, UNION ALL LIMIT 0.
    let mut left_s = base_select("room");
    left_s.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Gt,
        right: Box::new(i32_p(5)),
    });
    let mut right_s = base_select("room");
    right_s.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Le,
        right: Box::new(i32_p(5)),
    });
    for (op, lim, expected_sql) in [
        (SetOpKind::ExceptAll, None, "EXCEPT ALL"),
        (SetOpKind::IntersectAll, None, "INTERSECT ALL"),
        (SetOpKind::UnionAll, Some(1), "AS _cov_lc"),
        (SetOpKind::UnionAll, Some(0), "NOT (true)"),
    ] {
        let ast = QueryAst::SetOp(Box::new(SetOpStmt {
            op,
            left: QueryAst::Select(Box::new(left_s.clone())),
            right: QueryAst::Select(Box::new(right_s.clone())),
            order_by: Vec::new(),
            limit: lim,
            tag: None,
        }));
        let p = compile_coverage_probe(&ast, &schema).unwrap();
        assert!(p.probe_query.as_ref().unwrap().sql.contains(expected_sql));
    }

    // 2) WITH RECURSIVE joining CTE on schema-qualified table + CYCLE SetOp step.
    let mut step_join = base_select("room");
    step_join.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: "tree".into(),
        alias: None,
        condition: JoinCondition::On(vec![(
            "room".into(),
            "room_id".into(),
            "tree".into(),
            "room_id".into(),
        )]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    let mut step_setop = SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(step_join)),
        right: QueryAst::Select(Box::new(SelectStmt {
            schema: None,
            table: "tree".into(),
            table_alias: None,
            is_cte_ref: true,
            ..base_select("tree")
        })),
        order_by: Vec::new(),
        limit: None,
        tag: None,
    };
    step_setop.order_by.clear();
    let with_ast = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "tree".into(),
            columns: vec!["room_id".into(), "name".into()],
            recursive: true,
            materialized: None,
            base: QueryAst::Select(Box::new(base_select("room"))),
            recursive_step: Some((true, QueryAst::SetOp(Box::new(step_setop)))),
            search: None,
            cycle: Some(CteCycle {
                columns: vec!["room_id".into()],
                set_column: "is_cycle".into(),
                using_column: "path".into(),
            }),
        }],
        main: QueryAst::Select(Box::new(SelectStmt {
            schema: None,
            table: "tree".into(),
            table_alias: None,
            is_cte_ref: true,
            ..base_select("tree")
        })),
        tag: None,
    }));
    let p_rec = compile_coverage_probe(&with_ast, &schema).unwrap();
    let rec_sql = &p_rec.probe_query.as_ref().unwrap().sql;
    assert!(!rec_sql.contains("dorm.tree"));
    assert!(rec_sql.contains("_cov_nc_tree"));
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
fn unified_builtins_3vl_nullability_and_srf_classification() {
    let schema = SchemaNullability::from_not_null([(
        "dorm.room".into(),
        vec!["room_id".into(), "capacity".into(), "name".into()],
    )]);
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) All 12 statistical aggregates are recognized as aggregates (not placed in Stage 1 FILTER);
    //    `corr` emits `unknown` on NOT NULL cols, while `regr_count` prunes `unknown` (NeverNull).
    for stat_agg in [
        "corr",
        "covar_pop",
        "covar_samp",
        "regr_avgx",
        "regr_avgy",
        "regr_intercept",
        "regr_r2",
        "regr_slope",
        "regr_sxx",
        "regr_sxy",
        "regr_syy",
    ] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(func(
                            stat_agg,
                            vec![col(Some("room"), "capacity"), col(Some("room"), "room_id")],
                        )),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    txt_p("pos"),
                )],
                else_expr: Some(Box::new(txt_p("neg"))),
            },
            alias: Some("stat_lbl".into()),
        }];
        s.having = Some(Expr::Binary {
            left: Box::new(func(
                stat_agg,
                vec![col(Some("room"), "capacity"), col(Some("room"), "room_id")],
            )),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        });
        let p = compile_coverage_probe(&QueryAst::Select(Box::new(s)), &schema).unwrap();
        let sql = &p.probe_query.as_ref().unwrap().sql;
        assert!(
            sql.contains("_cov_g") && !sql.contains("_cov_b"),
            "{stat_agg} must fuse post-agg probes into single _cov_g stage, got:\n{sql}"
        );
        assert!(
            p.branches
                .iter()
                .any(|b| b.kind == SqlBranchKind::HavingPredicate && b.outcome == "unknown"),
            "{stat_agg} must emit reachable `unknown` branch"
        );
    }

    let mut s_rc = base_select("room");
    s_rc.having = Some(Expr::Binary {
        left: Box::new(func(
            "regr_count",
            vec![col(Some("room"), "capacity"), col(Some("room"), "room_id")],
        )),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let p_rc = compile_coverage_probe(&QueryAst::Select(Box::new(s_rc)), &schema).unwrap();
    assert!(
        !p_rc.branches.iter().any(|b| b.outcome == "unknown"),
        "regr_count is NeverNull and must prune `unknown`"
    );

    // 2) PG 3VL nullability fixes (false-nullable -> 2VL, false-non-null -> 3VL).
    let where_has_unknown = |pred: Expr| {
        let mut s = base_select("room");
        s.filter = Some(pred);
        let p = compile_coverage_probe(&QueryAst::Select(Box::new(s)), &schema).unwrap();
        p.branches.iter().any(|b| b.outcome == "unknown")
    };
    let eq_txt = |lhs: Expr| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Eq,
        right: Box::new(txt_p("x")),
    };
    let gt_zero = |lhs: Expr| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    };

    // Non-nullable outcomes (no impossible `unknown`):
    assert!(!where_has_unknown(eq_txt(func(
        "greatest",
        vec![col(Some("room"), "notes"), txt_p("fallback")],
    ))));
    assert!(where_has_unknown(eq_txt(func(
        "greatest",
        vec![col(Some("room"), "notes"), col(Some("room"), "other_null")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "least",
        vec![col(Some("room"), "notes"), txt_p("fallback")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "array_cat",
        vec![col(Some("room"), "notes"), txt_p("{a}")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "format",
        vec![txt_p("%s"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "string_to_array",
        vec![col(Some("room"), "name"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "quote_nullable",
        vec![col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "pg_typeof",
        vec![col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "jsonb_build_object",
        vec![txt_p("k"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "array_append",
        vec![col(Some("room"), "notes"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "lower",
        vec![col(Some("room"), "name")],
    ))));

    // Reachable `unknown` outcomes even on NOT NULL args:
    for nullable_fn in [
        "array_length",
        "array_lower",
        "array_upper",
        "array_dims",
        "array_ndims",
        "jsonb_path_match",
        "jsonb_path_match_tz",
        "current_setting",
        "pg_get_viewdef",
        "pg_get_indexdef",
        "pg_get_functiondef",
        "format_type",
        "current_schema",
    ] {
        assert!(
            where_has_unknown(gt_zero(func(nullable_fn, vec![col(Some("room"), "name")]))),
            "{nullable_fn} must emit reachable `unknown`"
        );
    }
    // Range overload of lower()/upper() emits `unknown` for range constructors and casts:
    assert!(where_has_unknown(gt_zero(func(
        "lower",
        vec![func("int4range", vec![i32_p(1), i32_p(5)])],
    ))));
    assert!(where_has_unknown(gt_zero(func(
        "upper",
        vec![Expr::Cast {
            expr: Box::new(col(Some("room"), "name")),
            pg_type: PgType::Range(pgdorm_ir::RangeSubType::Int4),
        }],
    ))));

    // 3) Newly added PG 18/19 safe builtins probe cleanly; deceptively STABLE traps stay excluded.
    assert_pg19_safe_traps_srf_and_strict_schema(&schema);
}

fn assert_pg19_safe_traps_srf_and_strict_schema(schema: &SchemaNullability) {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let gt_zero = |lhs: Expr| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    };
    for safe_fn in [
        "casefold",
        "array_sort",
        "array_reverse",
        "pg_backend_pid",
        "pg_input_is_valid",
        "session_user",
        "any_value",
        "range_agg",
    ] {
        let mut s = base_select("room");
        s.filter = Some(gt_zero(func(safe_fn, vec![col(Some("room"), "name")])));
        let p = compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap();
        assert!(
            p.probe_query.is_some() || !p.branches.is_empty(),
            "PG 18/19 safe builtin `{safe_fn}` should be probeable"
        );
    }
    for trap in [
        "statement_timestamp",
        "txid_current",
        "pg_current_xact_id",
        "pg_current_snapshot",
        "ts_rewrite",
        "isnan",
    ] {
        let mut s = base_select("room");
        s.filter = Some(gt_zero(func(trap, Vec::new())));
        assert_eq!(
            compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap_err(),
            ProbeSkipReason::VolatileFunction(trap.to_owned())
        );
    }

    // 4) SRFs in Expr::Func return ProbeSkipReason::SetReturningExpr.
    for srf_name in [
        "unnest",
        "jsonb_array_elements_text",
        "json_each",
        "jsonb_object_keys",
        "jsonb_path_query",
        "regexp_matches",
        "regexp_split_to_table",
    ] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![func(srf_name, vec![col(Some("room"), "notes")]), txt_p("x")],
            ),
            alias: Some("v".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap_err();
        assert_eq!(err, ProbeSkipReason::SetReturningExpr(srf_name.to_owned()));
        assert_eq!(err.to_string(), format!("set_returning_expr:{srf_name}"));
    }

    // 5) Uncataloged / user-defined functions are rejected as VolatileFunction.
    for fn_name in ["pub_fn", "public.pub_fn", "app.rank_room"] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: func(fn_name, vec![col(Some("room"), "name")]),
            alias: Some("v".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap_err();
        assert_eq!(err, ProbeSkipReason::VolatileFunction(fn_name.to_owned()));
    }
}

#[test]
fn golden_sqlfpc_upgrades_and_soundness_fixes() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Ungrouped scalar aggregate on empty input & OFFSET emits `count(*) AS _cov_agg_anchor`
    //    in GroupedSelect, WindowQualify, BoundedProj, and BoundedProj with QUALIFY.
    let mut ungrp = base_select("room");
    ungrp.items = vec![
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(i32_p(1)),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    txt_p("a"),
                )],
                else_expr: Some(Box::new(txt_p("b"))),
            },
            alias: Some("lbl".into()),
        },
    ];
    ungrp.having = Some(Expr::Binary {
        left: Box::new(i32_p(1)),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    ungrp.offset = Some(1);
    let p_ungrp = compile_coverage_probe(&QueryAst::Select(Box::new(ungrp)), &schema).unwrap();
    insta::assert_snapshot!(
        "ungrouped_scalar_agg_anchor",
        p_ungrp.probe_query.as_ref().unwrap().sql
    );

    // Also cover ungrouped WindowQualify via window ORDER BY expression.
    let mut ungrp_q = base_select("room");
    ungrp_q.items = vec![
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(i32_p(1)),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    txt_p("a"),
                )],
                else_expr: Some(Box::new(txt_p("b"))),
            },
            alias: Some("lbl".into()),
        },
    ];
    ungrp_q.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Func(Box::new(FuncExpr {
                        name: FuncName::parse("row_number").unwrap(),
                        args: Vec::new(),
                        distinct: false,
                        order_by: Vec::new(),
                        within_group: Vec::new(),
                        filter: None,
                        over: Some(WindowSpec {
                            partition_by: Vec::new(),
                            order_by: Vec::new(),
                            frame: None,
                        }),
                    }))),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(1)),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(2))),
        }),
    }];
    let p_uq = compile_coverage_probe(&QueryAst::Select(Box::new(ungrp_q)), &schema).unwrap();
    let uq_sql = &p_uq.probe_query.as_ref().unwrap().sql;
    assert_eq!(uq_sql.matches("_cov_agg_anchor").count(), 2);

    // 2) COALESCE with middle NOT NULL column stops after `arg[1]`, omits unreachable `arg[2]` and `all_null`, and shares one decision_id.
    let mut co_mid = base_select("room");
    co_mid.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![
                col(Some("room"), "notes"),
                col(Some("room"), "name"),
                col(Some("room"), "extra_null"),
            ],
        ),
        alias: Some("v".into()),
    }];
    let p_co = compile_coverage_probe(&QueryAst::Select(Box::new(co_mid)), &schema).unwrap();
    assert!(!p_co.branches.iter().any(|b| b.outcome == "all_null"));
    assert_eq!(p_co.branches.len(), 2);
    assert!(p_co.branches.iter().all(|b| b.decision_id == 0));

    // 3) WHERE NOT (a > 0 AND b = 'vip') unwraps Expr::Not -> emits WhereClause + guarded predicates.
    let mut not_and = base_select("room");
    not_and.filter = Some(Expr::Not(Box::new(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "name")),
            op: BinOp::Eq,
            right: Box::new(txt_p("vip")),
        }),
    })));
    let p_not = compile_coverage_probe(&QueryAst::Select(Box::new(not_and)), &schema).unwrap();
    assert_eq!(
        p_not
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::WhereClause)
            .count(),
        2
    );
    assert_eq!(
        p_not
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::WherePredicate)
            .count(),
        4
    );
    // Single-atom WHERE NOT (a > 0) stays single-atom (no WhereClause).
    let mut not_single = base_select("room");
    not_single.filter = Some(Expr::Not(Box::new(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    })));
    let p_ns = compile_coverage_probe(&QueryAst::Select(Box::new(not_single)), &schema).unwrap();
    assert!(!p_ns
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WhereClause));

    // 4) Compound CASE WHEN (a > 0 AND b = 'vip') emits CasePredicate + CaseArm with grouped decision_ids.
    let mut case_cmp = base_select("room");
    case_cmp.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "name")),
                        op: BinOp::Eq,
                        right: Box::new(txt_p("vip")),
                    }),
                },
                txt_p("high"),
            )],
            else_expr: Some(Box::new(txt_p("low"))),
        },
        alias: Some("tier".into()),
    }];
    let p_case = compile_coverage_probe(&QueryAst::Select(Box::new(case_cmp)), &schema).unwrap();
    insta::assert_snapshot!(
        "compound_case_predicate",
        p_case.probe_query.as_ref().unwrap().sql
    );
    let case_arm_dids: Vec<u32> = p_case
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::CaseArm)
        .map(|b| b.decision_id)
        .collect();
    assert_eq!(case_arm_dids.len(), 2);
    assert_eq!(case_arm_dids[0], case_arm_dids[1]);
    assert_eq!(
        p_case
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::CasePredicate)
            .count(),
        4
    );

    // 5) BETWEEN 3-region split (NOT NULL -> 3 outcomes, nullable -> 4 outcomes) under one decision_id.
    let mut btw_nn = base_select("room");
    btw_nn.filter = Some(Expr::Between {
        expr: Box::new(col(Some("room"), "capacity")),
        low: Box::new(i32_p(3)),
        high: Box::new(i32_p(10)),
        negated: false,
    });
    let p_btw = compile_coverage_probe(&QueryAst::Select(Box::new(btw_nn)), &schema).unwrap();
    insta::assert_snapshot!(
        "between_three_region",
        p_btw.probe_query.as_ref().unwrap().sql
    );
    let outcomes: Vec<&str> = p_btw.branches.iter().map(|b| b.outcome.as_str()).collect();
    assert_eq!(outcomes, vec!["in_range", "below_low", "above_high"]);
    assert!(p_btw.branches.iter().all(|b| b.decision_id == 0));

    let mut btw_null = base_select("room");
    btw_null.filter = Some(Expr::Between {
        expr: Box::new(col(Some("room"), "notes")),
        low: Box::new(txt_p("a")),
        high: Box::new(txt_p("z")),
        negated: true,
    });
    let p_btwn = compile_coverage_probe(&QueryAst::Select(Box::new(btw_null)), &schema).unwrap();
    let n_outcomes: Vec<&str> = p_btwn.branches.iter().map(|b| b.outcome.as_str()).collect();
    assert_eq!(
        n_outcomes,
        vec!["in_range", "below_low", "above_high", "unknown"]
    );
    assert!(p_btwn.branches.iter().all(|b| b.decision_id == 0));

    // 6) SetOp ORDER BY CASE expression extraction.
    let set_ob = SetOpStmt {
        op: SetOpKind::Union,
        left: QueryAst::Select(Box::new(base_select("room"))),
        right: QueryAst::Select(Box::new(base_select("room"))),
        order_by: vec![OrderBy {
            table: None,
            column: String::new(),
            expr: Some(Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(col(None, "name")),
                        op: BinOp::Eq,
                        right: Box::new(txt_p("VIP")),
                    },
                    i32_p(0),
                )],
                else_expr: Some(Box::new(i32_p(1))),
            }),
            descending: false,
            nulls_first: false,
            nulls_last: false,
        }],
        limit: None,
        tag: None,
    };
    let p_set_ob = compile_coverage_probe(&QueryAst::SetOp(Box::new(set_ob)), &schema).unwrap();
    insta::assert_snapshot!(
        "set_op_order_by_case",
        p_set_ob.probe_query.as_ref().unwrap().sql
    );
    assert!(p_set_ob
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));
}

#[test]
fn soundness_row_lock_recursion_targetless_returning_and_conflict_dedup() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 7) ast_has_row_lock recursion into EXISTS, IN subquery, ScalarSubquery, LATERAL, SetOp.
    let mut set_ob = SetOpStmt {
        op: SetOpKind::Union,
        left: QueryAst::Select(Box::new(base_select("room"))),
        right: QueryAst::Select(Box::new(base_select("room"))),
        order_by: vec![OrderBy {
            table: None,
            column: String::new(),
            expr: None,
            descending: false,
            nulls_first: false,
            nulls_last: false,
        }],
        limit: None,
        tag: None,
    };
    let mut locked_inner = base_select("booking");
    locked_inner.for_lock = Some(RowLock {
        mode: LockMode::ForShare,
        wait: RowLockWait::Wait,
        of_tables: Vec::new(),
    });
    let mut outer_exists = base_select("room");
    outer_exists.filter = Some(Expr::Exists {
        subquery: Box::new(locked_inner.clone()),
        negated: false,
    });
    assert!(
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_exists)), &schema)
            .unwrap()
            .has_row_lock
    );
    let mut outer_in = base_select("room");
    outer_in.filter = Some(Expr::InSubquery {
        expr: Box::new(col(Some("room"), "room_id")),
        subquery: Box::new(locked_inner.clone()),
        negated: false,
    });
    assert!(
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_in)), &schema)
            .unwrap()
            .has_row_lock
    );
    let mut outer_lat = base_select("room");
    outer_lat.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("lat".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(locked_inner.clone())))),
        unnest: None,
        origin: None,
    });
    assert!(
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_lat)), &schema)
            .unwrap()
            .has_row_lock
    );
    set_ob.order_by[0].expr = Some(Expr::ScalarSubquery(Box::new(locked_inner)));
    assert!(
        compile_coverage_probe(&QueryAst::SetOp(Box::new(set_ob)), &schema)
            .unwrap()
            .has_row_lock
    );

    // 8) Targetless ON CONFLICT DO NOTHING RETURNING <expr> (Insert, InsertMany, InsertFromSelect)
    //    extracts RETURNING branches and gates them on rows_affected > 0!
    let ret_case = vec![ReturningItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(4)),
                },
                txt_p("big"),
            )],
            else_expr: Some(Box::new(txt_p("small"))),
        },
        alias: Some("sz".into()),
    }];
    let ins_tl = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["name".into(), "capacity".into()],
        values: vec![
            InsertValue::Param(Value::Text("A".into()), PgType::Text),
            InsertValue::Param(Value::Int4(8), PgType::Int4),
        ],
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: ret_case.clone(),
        tag: None,
    }));
    let p_ins_tl = compile_coverage_probe(&ins_tl, &schema).unwrap();
    assert!(p_ins_tl
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));
    // Inserted (rows_affected = 1): RETURNING CaseArm hit is preserved!
    let hits_ok = finalize_probe_hits(&p_ins_tl, &[true, false], Some(1), None);
    assert_eq!(hits_ok, vec![true, false, true, false]);
    // Conflicted (rows_affected = 0): GateOnRowsAffected zeroes RETURNING CaseArm hit!
    let hits_skip = finalize_probe_hits(&p_ins_tl, &[true, false], Some(0), None);
    assert_eq!(hits_skip, vec![false, false, false, true]);
    // Main DML errored (rows_affected = None): SQL hits are salvaged and result_derived skipped!
    let hits_err = finalize_probe_hits(&p_ins_tl, &[true, false], None, None);
    assert_eq!(hits_err, vec![true, false, false, false]);

    let ins_many_tl = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["name".into(), "capacity".into()],
        column_types: vec![PgType::Text, PgType::Int4],
        column_arrays: vec![vec![Value::Text("A".into())], vec![Value::Int4(8)]],
        column_defaults: Vec::new(),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: ret_case.clone(),
        tag: None,
    }));
    let p_im_tl = compile_coverage_probe(&ins_many_tl, &schema).unwrap();
    assert!(p_im_tl
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));
    assert!(p_im_tl.probe_query.is_some());

    let ins_sel_tl = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["name".into(), "capacity".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: ret_case,
        tag: None,
    }));
    let p_is_tl = compile_coverage_probe(&ins_sel_tl, &schema).unwrap();
    assert!(p_is_tl.needs_attempted_count);
    assert!(p_is_tl
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));

    // 9) ON CONFLICT DO UPDATE WHERE dedup: nullable single-atom emits only `unknown`;
    //    compound WHERE emits predicates without duplicate WhereClause.
    let ins_oc_null = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "notes".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Text("x".into()), PgType::Text),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "notes".into(),
                    UpdateValue::Param(Value::Text("y".into()), PgType::Text),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(col(Some("room"), "notes")),
                    op: BinOp::Ne,
                    right: Box::new(Expr::Excluded("notes".into())),
                })),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_oc_null = compile_coverage_probe(&ins_oc_null, &schema).unwrap();
    let wp_outcomes: Vec<&str> = p_oc_null
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::WherePredicate)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(wp_outcomes, vec!["unknown"]);

    let ins_oc_cmp = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Int4(5), PgType::Int4),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "capacity".into(),
                    UpdateValue::Param(Value::Int4(5), PgType::Int4),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Lt,
                        right: Box::new(Expr::Excluded("capacity".into())),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                })),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_oc_cmp = compile_coverage_probe(&ins_oc_cmp, &schema).unwrap();
    assert!(!p_oc_cmp
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WhereClause));
    assert_eq!(
        p_oc_cmp
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::WherePredicate)
            .count(),
        4
    );
    assert_eq!(ProbeTiming::ReadOnly.as_str(), "read_only");
    assert_eq!(ProbeTiming::BeforeMain.as_str(), "before_main");
}

#[test]
fn builtins_catalog_ntile_srf_and_unknown_func_nullability() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) `has_database_privilege` is now probe-safe (0 branches on scalar select).
    let mut priv_sel = base_select("");
    priv_sel.items = vec![SelectItem::Expr {
        expr: func(
            "has_database_privilege",
            vec![func("current_database", vec![]), txt_p("CREATE")],
        ),
        alias: Some("can_create".into()),
    }];
    let p_priv =
        compile_coverage_probe(&QueryAst::Select(Box::new(priv_sel)), &dorm_schema()).unwrap();
    assert!(p_priv.branches.is_empty());

    // 2) `ntile` is Strict: `ntile(4)` prunes `unknown`; `ntile(nullable_col)` retains `unknown`.
    let nonnull_guard = Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    };
    let mut ntile_nonnull = base_select("room");
    ntile_nonnull.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(func("ntile", vec![i32_p(4)])),
                        op: BinOp::Eq,
                        right: Box::new(i32_p(1)),
                    }),
                    op: BinOp::And,
                    right: Box::new(nonnull_guard.clone()),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(0))),
        },
        alias: Some("q".into()),
    }];
    let p_ntile_nn =
        compile_coverage_probe(&QueryAst::Select(Box::new(ntile_nonnull)), &dorm_schema()).unwrap();
    assert!(!p_ntile_nn
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CasePredicate && b.outcome == "unknown"));

    let mut ntile_nullable = base_select("room");
    ntile_nullable.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(func("ntile", vec![col(Some("room"), "notes")])),
                        op: BinOp::Eq,
                        right: Box::new(i32_p(1)),
                    }),
                    op: BinOp::And,
                    right: Box::new(nonnull_guard),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(0))),
        },
        alias: Some("q".into()),
    }];
    let p_ntile_null =
        compile_coverage_probe(&QueryAst::Select(Box::new(ntile_nullable)), &dorm_schema())
            .unwrap();
    assert!(p_ntile_null
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CasePredicate && b.outcome == "unknown"));

    // 3) Deceptive STABLE built-ins are rejected as VolatileFunction.
    for trap in [
        "txid_current_snapshot",
        "pg_cursor",
        "pg_prepared_statement",
    ] {
        let mut trap_sel = base_select("room");
        trap_sel.items = vec![SelectItem::Expr {
            expr: func(trap, vec![]),
            alias: Some("x".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(trap_sel)), &dorm_schema())
            .unwrap_err();
        assert_eq!(err, ProbeSkipReason::VolatileFunction(trap.to_owned()));
    }

    // 4) Newly cataloged SRFs report SetReturningExpr instead of VolatileFunction.
    for srf_name in ["generate_series", "string_to_table"] {
        let mut srf_sel = base_select("room");
        srf_sel.items = vec![SelectItem::Expr {
            expr: func(srf_name, vec![i32_p(1), i32_p(3)]),
            alias: Some("x".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(srf_sel)), &dorm_schema())
            .unwrap_err();
        assert_eq!(err, ProbeSkipReason::SetReturningExpr(srf_name.to_owned()));
    }

    // 5) External/unknown function fallback in `expr_can_be_null` defaults to AlwaysCanBeNull.
    let room_schema = SchemaNullability::from_not_null([(
        "dorm.room".to_owned(),
        vec!["room_id".to_owned(), "name".to_owned()],
    )]);
    let env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &room_schema,
        Some("dorm"),
        "room",
        None,
    );
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("unknown_ext_fn", vec![col(Some("room"), "name")]),
        &env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("unknown_ext_fn", vec![col(Some("room"), "notes")]),
        &env,
    ));
}

#[test]
fn nullability_handles_shadowed_relations_range_cols_and_qualified_rollup() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let schema = dorm_schema().with_range_cols([
        ("dorm.booking".into(), vec!["stay".into()]),
        ("booking".into(), vec!["stay".into()]),
    ]);

    let has_unknown_where = |stmt: &SelectStmt| {
        let probe =
            compile_coverage_probe(&QueryAst::Select(Box::new(stmt.clone())), &schema).unwrap();
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown")
    };

    // 1) CTE referencing a name identical to physical table `room` must NOT inherit NOT NULL.
    let mut cte_sel = base_select("room");
    cte_sel.schema = None;
    cte_sel.is_cte_ref = true;
    cte_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&cte_sel));

    cte_sel.filter = Some(Expr::Binary {
        left: Box::new(col(None, "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&cte_sel));

    // 2) UNNEST FROM-source and LATERAL / UNNEST joins aliasing physical table `room` must stay nullable.
    let mut unnest_from_sel = base_select("room");
    unnest_from_sel.schema = None;
    unnest_from_sel.table.clear();
    unnest_from_sel.unnest_from = Some(UnnestTable {
        alias: "room".into(),
        columns: vec!["room_id".into()],
        column_types: vec![PgType::Int4],
        column_arrays: vec![vec![Value::Int4(1)]],
    });
    unnest_from_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&unnest_from_sel));

    let mut lat_sel = base_select("booking");
    lat_sel.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: String::new(),
        alias: Some("room".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(base_select(
            "resident",
        ))))),
        unnest: None,
        origin: None,
    });
    lat_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&lat_sel));

    let mut unnest_join_sel = base_select("booking");
    unnest_join_sel.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: None,
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: Some(UnnestTable {
            alias: "room".into(),
            columns: vec!["room_id".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)]],
        }),
        origin: None,
    });
    unnest_join_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&unnest_join_sel));

    // 3) lower()/upper() on a NOT NULL range column (qualified, aliased, unqualified, EXCLUDED) emits `unknown`,
    //    while lower(room.name) on a NOT NULL text column still prunes `unknown`.
    let booking_schema = SchemaNullability::from_not_null([
        (
            "dorm.booking".into(),
            vec!["booking_id".into(), "stay".into()],
        ),
        ("dorm.room".into(), vec!["room_id".into(), "name".into()]),
    ])
    .with_range_cols([("dorm.booking".into(), vec!["stay".into()])]);

    let b_env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &booking_schema,
        Some("dorm"),
        "booking",
        Some("b"),
    );
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("b"), "stay")]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("upper", vec![col(None, "stay")]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![Expr::Excluded("stay".into())]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("booking"), "stay")]),
        &b_env,
    ));
    assert!(!b_env.is_column_range(Some("unknown_tbl"), "stay"));

    // Shadowed relation must not falsely report as range column from physical schema,
    // yet lower(shadowed.stay) still evaluates as nullable via strict arg nullability.
    let shadowed_env =
        pgdorm_compiler::coverage::nullability::NullabilityEnv::from_select(&cte_sel, &schema);
    assert!(!shadowed_env.is_column_range(Some("room"), "stay"));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("room"), "room_id")]),
        &shadowed_env,
    ));

    // Non-range NOT NULL text column still prunes `unknown`.
    let r_env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &booking_schema,
        Some("dorm"),
        "room",
        None,
    );
    assert!(!pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("room"), "name")]),
        &r_env,
    ));

    // 4) with_grouping_nulls preserves table qualifiers: GROUP BY r.room_id, ROLLUP(b.room_id)
    //    keeps r.room_id NOT NULL while marking b.room_id nullable.
    let mut grp_sel = base_select("room");
    grp_sel.table_alias = Some("r".into());
    grp_sel.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "booking".into(),
        alias: Some("b".into()),
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    grp_sel.group_by = vec![
        GroupByItem::Expr(col(Some("r"), "room_id")),
        GroupByItem::Rollup(vec![col(Some("b"), "room_id")]),
    ];
    let grp_env =
        pgdorm_compiler::coverage::nullability::NullabilityEnv::from_select(&grp_sel, &schema)
            .with_grouping_nulls(&grp_sel.group_by);
    assert!(!grp_env.is_column_nullable(Some("r"), "room_id"));
    assert!(!grp_env.is_column_nullable(None, "room_id"));
    assert!(grp_env.is_column_nullable(Some("b"), "room_id"));
}

#[test]
fn coverage_cte_lateral_shadowing_dml_ctes_multiranges_and_xact_id_safety() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let schema = dorm_schema().with_range_cols([
        ("dorm.booking".into(), vec!["stay".into()]),
        ("booking".into(), vec!["stay".into()]),
    ]);

    // 1) Multirange casts & constructors trigger range lower()/upper() nullability; non-range custom types do not.
    let b_env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &schema,
        Some("dorm"),
        "booking",
        None,
    );
    let mr_cast = Expr::Cast {
        expr: Box::new(col(Some("booking"), "booking_id")),
        pg_type: PgType::Custom("pg_catalog.datemultirange".into()),
    };
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![mr_cast]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("upper", vec![func("datemultirange", vec![])]),
        &b_env,
    ));
    let non_range_cast = Expr::Cast {
        expr: Box::new(col(Some("booking"), "booking_id")),
        pg_type: PgType::Custom("citext".into()),
    };
    assert!(!pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![non_range_cast]),
        &b_env,
    ));

    // 2) Functions returning NULL on non-null args keep `unknown` on NOT NULL columns.
    for fn_name in [
        "substring",
        "uuid_extract_timestamp",
        "uuid_extract_version",
        "jsonb_path_exists",
        "jsonb_path_exists_tz",
        "scale",
        "min_scale",
        "to_char",
        "pg_table_is_visible",
        "has_table_privilege",
    ] {
        assert!(
            pgdorm_compiler::coverage::nullability::expr_can_be_null(
                &func(fn_name, vec![col(Some("booking"), "booking_id")]),
                &b_env,
            ),
            "{fn_name} must be nullable even on NOT NULL args"
        );
    }

    // 3) Deceptive STABLE xact-id inspectors are rejected as unprobeable.
    for xact_fn in ["pg_current_xact_id_if_assigned", "txid_current_if_assigned"] {
        let mut s = base_select("room");
        s.filter = Some(Expr::IsNotNull(Box::new(func(xact_fn, vec![]))));
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(s)), &schema).unwrap_err();
        assert_eq!(err, ProbeSkipReason::VolatileFunction(xact_fn.to_owned()));
    }

    // 4) LEFT JOIN CTE named "room" (shadowing physical table `room`) must wrap with `_cov_j0`
    //    instead of referencing physical PK `room.room_id`, and keep `unknown` on CTE columns.
    let room_cte = CteDef {
        name: "room".into(),
        columns: vec![],
        recursive: false,
        materialized: None,
        base: QueryAst::Select(Box::new(base_select("room"))),
        recursive_step: None,
        search: None,
        cycle: None,
    };
    let mut main_sel = base_select("booking");
    main_sel.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: "room".into(),
        alias: None,
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("booking"), "room_id")),
        }),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    main_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let with_join = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte.clone()],
        main: QueryAst::Select(Box::new(main_sel)),
        tag: None,
    }));
    let probe = compile_coverage_probe(&with_join, &schema).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("_cov_j0"),
        "LEFT JOIN CTE shadowing physical table must wrap with _cov_j0, got:\n{probe_sql}"
    );
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinPredicate && b.outcome == "unknown"));
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 5) LATERAL join aliased "room" with ON predicate must shadow physical table `room`.
    let mut lat_on_sel = base_select("booking");
    lat_on_sel.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("room".into()),
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Gt,
            right: Box::new(i32_p(1)),
        }),
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(base_select("room"))))),
        unnest: None,
        origin: None,
    });
    let lat_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(lat_on_sel)), &schema).unwrap();
    assert!(lat_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinPredicate && b.outcome == "unknown"));

    // 6) UPDATE ... FROM CTE and DELETE ... USING CTE must shadow physical table `room`.
    let upd_with_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte.clone()],
        main: QueryAst::Update(Box::new(UpdateStmt {
            schema: Some("dorm".into()),
            table: "booking".into(),
            table_alias: None,
            sets: vec![(
                "room_id".into(),
                UpdateValue::Param(Value::Int4(1), PgType::Int4),
            )],
            from: vec![FromTable {
                schema: None,
                table: "room".into(),
                alias: None,
                is_cte_ref: true,
            }],
            filter: Some(Expr::Binary {
                left: Box::new(col(Some("room"), "room_id")),
                op: BinOp::Gt,
                right: Box::new(i32_p(1)),
            }),
            returning: vec![],
            tag: None,
            origin: None,
        })),
        tag: None,
    }));
    let upd_probe = compile_coverage_probe(&upd_with_cte, &schema).unwrap();
    assert!(upd_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    let del_with_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte.clone()],
        main: QueryAst::Delete(Box::new(DeleteStmt {
            schema: Some("dorm".into()),
            table: "booking".into(),
            table_alias: None,
            using: vec![FromTable {
                schema: None,
                table: "room".into(),
                alias: Some("rc".into()),
                is_cte_ref: true,
            }],
            filter: Some(Expr::Binary {
                left: Box::new(col(Some("rc"), "room_id")),
                op: BinOp::Gt,
                right: Box::new(i32_p(1)),
            }),
            returning: vec![],
            tag: None,
        })),
        tag: None,
    }));
    let del_probe = compile_coverage_probe(&del_with_cte, &schema).unwrap();
    assert!(del_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 7) Correlated EXISTS referencing outer CTE (or UNNEST) must NOT be extracted as standalone subquery.
    let mut corr_sub = base_select("booking");
    corr_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("room"), "room_id")),
    });
    let mut outer_cte_sel = base_select("room");
    outer_cte_sel.schema = None;
    outer_cte_sel.is_cte_ref = true;
    outer_cte_sel.filter = Some(Expr::Exists {
        subquery: Box::new(corr_sub),
        negated: false,
    });
    let with_corr = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte],
        main: QueryAst::Select(Box::new(outer_cte_sel)),
        tag: None,
    }));
    let corr_probe = compile_coverage_probe(&with_corr, &schema).unwrap();
    // Outer WHERE_PREDICATE(EXISTS) (2) + inner correlated `booking.room_id = room.room_id` (3; CTE `room` is nullable).
    assert_eq!(corr_probe.branches.len(), 5);
    assert!(corr_probe
        .branches
        .iter()
        .any(|b| b.sql_fragment == "booking.room_id = room.room_id"));
    let corr_sql = &corr_probe.probe_query.as_ref().unwrap().sql;
    assert!(
        corr_sql.contains("LEFT JOIN LATERAL") && corr_sql.contains("_cov_lat0"),
        "correlated CTE EXISTS must probe via LEFT JOIN LATERAL:\n{corr_sql}"
    );
    assert!(
        !corr_sql.contains("_cov_p1"),
        "correlated CTE EXISTS must not hoist standalone CTE:\n{corr_sql}"
    );

    // Inner UNNEST FROM / JOIN inside uncorrelated subquery does not falsely mark it correlated.
    let mut inner_unnest_sub = base_select("booking");
    inner_unnest_sub.schema = None;
    inner_unnest_sub.table.clear();
    inner_unnest_sub.unnest_from = Some(UnnestTable {
        alias: "u_in".into(),
        columns: vec!["v".into()],
        column_types: vec![PgType::Int4],
        column_arrays: vec![vec![Value::Int4(1)]],
    });
    inner_unnest_sub.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: None,
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: Some(UnnestTable {
            alias: "u_j".into(),
            columns: vec!["w".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(2)]],
        }),
        origin: None,
    });
    inner_unnest_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("u_in"), "v")),
        op: BinOp::Eq,
        right: Box::new(col(Some("u_j"), "w")),
    });
    let mut outer_with_unnest_sub = base_select("booking");
    outer_with_unnest_sub.filter = Some(Expr::Exists {
        subquery: Box::new(inner_unnest_sub),
        negated: false,
    });
    let unnest_sub_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_with_unnest_sub)), &schema)
            .unwrap();
    assert!(unnest_sub_probe
        .branches
        .iter()
        .any(|b| b.sql_fragment.contains("u_in.v = u_j.w")));
}

#[test]
fn group_by_case_and_compound_expr_probes_avoid_ungrouped_columns() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let str_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) GROUP BY CASE expr echoed in SELECT and ORDER BY: branches probed pre-group only (no 42803).
    let bucket_case = Expr::Case {
        whens: vec![(
            Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Gt,
                right: Box::new(i32_p(2)),
            },
            str_p("large"),
        )],
        else_expr: Some(Box::new(str_p("small"))),
    };
    let mut sel = base_select("room");
    sel.items = vec![
        SelectItem::Expr {
            expr: col(Some("room"), "name"),
            alias: None,
        },
        SelectItem::Expr {
            expr: bucket_case.clone(),
            alias: Some("bucket".into()),
        },
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
    ];
    sel.group_by = vec![
        GroupByItem::Expr(col(Some("room"), "name")),
        GroupByItem::Expr(bucket_case.clone()),
    ];
    sel.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(bucket_case.clone()),
    }];
    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(sel)), &schema).unwrap();
    assert_eq!(probe.branches.len(), 2);
    let sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        !sql.contains("GROUP BY"),
        "expected flat pre-group probe only:\n{sql}"
    );

    // 2) Post-group HAVING + SELECT COALESCE wrapping a parameterized GROUP BY CASE expr +
    //    compound boolean GROUP BY expr used directly in HAVING: shares $N params & stays valid SQL.
    let nullable_case = Expr::Case {
        whens: vec![(
            Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Eq,
                right: Box::new(i32_p(4)),
            },
            str_p("quad"),
        )],
        else_expr: None,
    };
    let compound_gb = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(i32_p(1)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Lt,
            right: Box::new(i32_p(10)),
        }),
    };
    let mut wrapped = base_select("room");
    wrapped.items = vec![
        SelectItem::Expr {
            expr: func("coalesce", vec![nullable_case.clone(), str_p("other")]),
            alias: Some("label".into()),
        },
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
    ];
    wrapped.group_by = vec![
        GroupByItem::Expr(nullable_case.clone()),
        GroupByItem::Expr(compound_gb.clone()),
    ];
    wrapped.having = Some(Expr::Binary {
        left: Box::new(compound_gb),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(nullable_case),
            op: BinOp::Eq,
            right: Box::new(str_p("quad")),
        }),
    });
    let wrapped_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(wrapped)), &schema).unwrap();
    let wrapped_sql = &wrapped_probe.probe_query.as_ref().unwrap().sql;
    // In grouped stages (_cov_p1 / _cov_p2), the CASE expression must reuse the same $N param
    // between the SELECT probe list and GROUP BY so PostgreSQL accepts it without 42803.
    let grouped_part = wrapped_sql.split("_cov_p1 AS").nth(1).unwrap();
    assert!(
        !grouped_part.contains("((capacity = $"),
        "must not split GROUP BY CASE into ungrouped column predicate:\n{grouped_part}"
    );
    assert!(
        grouped_part.contains("GROUP BY CASE WHEN capacity = $"),
        "expected cached CASE in GROUP BY:\n{grouped_part}"
    );
    // Verify the exact same CASE parameter appears in both SELECT probes and GROUP BY of _cov_p1.
    let p1 = grouped_part.split("_cov_p2 AS").next().unwrap();
    let gb_start = p1.find("GROUP BY ").unwrap();
    let select_part = &p1[..gb_start];
    let gb_case_prefix = "CASE WHEN capacity = $";
    let case_in_gb = &p1[gb_start..];
    let idx_in_gb = case_in_gb.find(gb_case_prefix).unwrap() + gb_case_prefix.len();
    let param_num: String = case_in_gb[idx_in_gb..]
        .chars()
        .take_while(char::is_ascii_digit)
        .collect();
    let expected_case = format!("CASE WHEN capacity = ${param_num} ");
    assert!(
        select_part.contains(&expected_case),
        "expected SELECT probe to reuse {expected_case} from GROUP BY:\n{p1}"
    );
}

#[test]
fn collate_at_time_zone_and_boolean_precedence_in_between_and_comparisons() {
    let schema = dorm_schema();
    let str_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // COLLATE inside BETWEEN must parenthesize operands (PG b_expr grammar).
    let mut s_col = base_select("room");
    s_col.filter = Some(Expr::Between {
        expr: Box::new(Expr::Collate {
            expr: Box::new(str_p("abc")),
            collation: "C".into(),
        }),
        low: Box::new(Expr::Collate {
            expr: Box::new(col(None, "code")),
            collation: "C".into(),
        }),
        high: Box::new(Expr::Collate {
            expr: Box::new(col(None, "code")),
            collation: "C".into(),
        }),
        negated: false,
    });
    let compiled_col = pgdorm_compiler::compile_select(&s_col);
    assert!(
        compiled_col
            .sql
            .contains("($1 COLLATE \"C\") BETWEEN (code COLLATE \"C\") AND (code COLLATE \"C\")"),
        "got:\n{}",
        compiled_col.sql
    );
    let probe_col = compile_coverage_probe(&QueryAst::Select(Box::new(s_col)), &schema).unwrap();
    let probe_sql = &probe_col.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("COLLATE \"C\") BETWEEN (code COLLATE \"C\") AND (code COLLATE \"C\")"),
        "got:\n{probe_sql}"
    );

    // AT TIME ZONE inside BETWEEN must parenthesize operands too.
    let mut s_atz = base_select("booking");
    s_atz.filter = Some(Expr::Between {
        expr: Box::new(Expr::AtTimeZone {
            expr: Box::new(col(None, "created_at")),
            tz: Box::new(str_p("UTC")),
        }),
        low: Box::new(Expr::AtTimeZone {
            expr: Box::new(col(None, "created_at")),
            tz: Box::new(str_p("UTC")),
        }),
        high: Box::new(Expr::AtTimeZone {
            expr: Box::new(col(None, "created_at")),
            tz: Box::new(str_p("UTC")),
        }),
        negated: false,
    });
    let compiled_atz = pgdorm_compiler::compile_select(&s_atz);
    assert!(
        compiled_atz
            .sql
            .contains("(created_at AT TIME ZONE $1) BETWEEN (created_at AT TIME ZONE $2) AND (created_at AT TIME ZONE $3)"),
        "got:\n{}",
        compiled_atz.sql
    );

    // IS NULL / IS NOT NULL and NOT inside higher-precedence binary comparisons preserve grouping.
    let mut s_prec = base_select("room");
    s_prec.filter = Some(Expr::Binary {
        left: Box::new(Expr::IsNull(Box::new(col(None, "code")))),
        op: BinOp::Eq,
        right: Box::new(Expr::Not(Box::new(Expr::IsNotNull(Box::new(col(
            None, "capacity",
        )))))),
    });
    let compiled_prec = pgdorm_compiler::compile_select(&s_prec);
    assert!(
        compiled_prec
            .sql
            .contains("(code IS NULL) = (NOT (capacity IS NOT NULL))"),
        "got:\n{}",
        compiled_prec.sql
    );
}

#[test]
fn coalesce_and_nullif_probe_bind_concrete_types_for_oid0_params() {
    let schema = dorm_schema();
    let custom_param = Expr::Param {
        value: Value::Text("active".into()),
        pg_type: PgType::Custom("room_mood".into()),
    };
    let custom_slot = Expr::ParamSlot {
        name: "fallback".into(),
        pg_type: PgType::Custom("room_mood".into()),
    };

    // COALESCE with OID-0 custom Param binds PgType::Text (OID 25) in IS [NOT] NULL shadow probes.
    let mut s_param = base_select("room");
    s_param.items = vec![SelectItem::Expr {
        expr: func("coalesce", vec![col(None, "note"), custom_param.clone()]),
        alias: Some("mood".into()),
    }];
    let p_param = compile_coverage_probe(&QueryAst::Select(Box::new(s_param)), &schema).unwrap();
    let pq_param = p_param.probe_query.as_ref().unwrap();
    assert!(
        pq_param.param_types.iter().all(|ty| ty.pg_oid() != 0),
        "COALESCE IS [NOT] NULL probe params must have non-zero OIDs: {:?}",
        pq_param.param_types
    );

    // COALESCE with OID-0 ParamSlot also binds PgType::Text in IS [NOT] NULL shadow probes.
    let mut s_slot = base_select("room");
    s_slot.items = vec![SelectItem::Expr {
        expr: func("coalesce", vec![col(None, "note"), custom_slot.clone()]),
        alias: Some("mood".into()),
    }];
    let p_slot = compile_coverage_probe(&QueryAst::Select(Box::new(s_slot)), &schema).unwrap();
    let pq_slot = p_slot.probe_query.as_ref().unwrap();
    assert!(
        pq_slot.param_types.iter().all(|ty| ty.pg_oid() != 0),
        "COALESCE slot probe params must have non-zero OIDs: {:?}",
        pq_slot.param_types
    );

    // NULLIF with two OID-0 custom params casts the LHS to avoid 42P18.
    let mut s_nullif = base_select("room");
    s_nullif.items = vec![SelectItem::Expr {
        expr: func("nullif", vec![custom_param.clone(), custom_slot.clone()]),
        alias: Some("diff".into()),
    }];
    let p_nullif = compile_coverage_probe(&QueryAst::Select(Box::new(s_nullif)), &schema).unwrap();
    let pq_nullif = p_nullif.probe_query.as_ref().unwrap();
    assert!(
        pq_nullif.sql.contains("cast($1 AS room_mood)"),
        "expected typed cast for dual OID-0 NULLIF probe, got:\n{}",
        pq_nullif.sql
    );
    assert!(
        pq_nullif
            .param_types
            .first()
            .is_some_and(|t| *t == PgType::Text),
        "expected Text OID on cast LHS bind, got {:?}",
        pq_nullif.param_types
    );

    // NULLIF with ParamSlot as LHS and Param as RHS also casts the LHS slot cleanly.
    let mut s_nullif_slot = base_select("room");
    s_nullif_slot.items = vec![SelectItem::Expr {
        expr: func("nullif", vec![custom_slot, custom_param]),
        alias: Some("diff".into()),
    }];
    let p_nullif_slot =
        compile_coverage_probe(&QueryAst::Select(Box::new(s_nullif_slot)), &schema).unwrap();
    let pq_nullif_slot = p_nullif_slot.probe_query.as_ref().unwrap();
    assert!(
        pq_nullif_slot.sql.contains("cast($1 AS room_mood)"),
        "expected typed cast for slot-LHS dual OID-0 NULLIF probe, got:\n{}",
        pq_nullif_slot.sql
    );
}

#[test]
fn unqualified_correlated_outer_columns_stay_inline_in_subquery_probes() {
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };
    let schema = pgdorm_compiler::SchemaNullability::from_not_null([
        ("public.outer_tbl".into(), vec!["outer_id".into()]),
        ("public.inner_tbl".into(), vec!["inner_id".into()]),
    ]);

    // Unqualified `outer_id` inside EXISTS is not in inner_tbl NOT NULL cols -> correlated -> inline (no _cov_p1).
    let mut inner_corr = base_select("inner_tbl");
    inner_corr.schema = Some("public".into());
    inner_corr.filter = Some(Expr::Binary {
        left: Box::new(col(None, "inner_id")),
        op: BinOp::Eq,
        right: Box::new(col(None, "outer_id")),
    });
    let mut outer_corr = base_select("outer_tbl");
    outer_corr.schema = Some("public".into());
    outer_corr.filter = Some(Expr::Exists {
        subquery: Box::new(inner_corr),
        negated: true,
    });
    let p_corr = compile_coverage_probe(&QueryAst::Select(Box::new(outer_corr)), &schema).unwrap();
    let pq_corr = &p_corr.probe_query.as_ref().unwrap().sql;
    assert!(
        !pq_corr.contains("_cov_p1"),
        "correlated unqualified NOT EXISTS must not hoist standalone CTE:\n{pq_corr}"
    );
    assert!(pq_corr.contains("NOT EXISTS"));

    // Unqualified `inner_id` IS provably inner NOT NULL -> uncorrelated -> hoists standalone _cov_p1.
    let mut inner_uncorr = base_select("inner_tbl");
    inner_uncorr.schema = Some("public".into());
    inner_uncorr.filter = Some(Expr::Binary {
        left: Box::new(col(None, "inner_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let mut outer_uncorr = base_select("outer_tbl");
    outer_uncorr.schema = Some("public".into());
    outer_uncorr.filter = Some(Expr::Exists {
        subquery: Box::new(inner_uncorr),
        negated: false,
    });
    let p_uncorr =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_uncorr)), &schema).unwrap();
    let pq_uncorr = &p_uncorr.probe_query.as_ref().unwrap().sql;
    assert!(
        pq_uncorr.contains("_cov_p1"),
        "provably inner unqualified column should hoist standalone:\n{pq_uncorr}"
    );

    // Output alias in ORDER BY of inner subquery stays uncorrelated and hoists _cov_p1.
    let mut inner_alias = base_select("inner_tbl");
    inner_alias.schema = Some("public".into());
    inner_alias.items = vec![SelectItem::Expr {
        expr: col(None, "inner_id"),
        alias: Some("k".into()),
    }];
    inner_alias.filter = Some(Expr::Binary {
        left: Box::new(col(None, "inner_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    inner_alias.order_by = vec![OrderBy {
        table: None,
        column: "k".into(),
        expr: None,
        descending: false,
        nulls_first: false,
        nulls_last: false,
    }];
    let mut outer_alias = base_select("outer_tbl");
    outer_alias.schema = Some("public".into());
    outer_alias.filter = Some(Expr::Exists {
        subquery: Box::new(inner_alias),
        negated: false,
    });
    let p_alias =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_alias)), &schema).unwrap();
    let pq_alias = &p_alias.probe_query.as_ref().unwrap().sql;
    assert!(
        pq_alias.contains("_cov_p1"),
        "inner SELECT alias in ORDER BY should remain uncorrelated:\n{pq_alias}"
    );

    // UNNEST subquery referencing its own column `v` stays uncorrelated -> hoists _cov_p1.
    let mut inner_unnest = base_select("");
    inner_unnest.schema = None;
    inner_unnest.unnest_from = Some(UnnestTable {
        alias: "u".into(),
        columns: vec!["v".into()],
        column_types: vec![PgType::Int4],
        column_arrays: vec![vec![Value::Int4(1)]],
    });
    inner_unnest.items = vec![SelectItem::Column(SelectColumn {
        table: None,
        name: "v".into(),
    })];
    inner_unnest.filter = Some(Expr::Binary {
        left: Box::new(col(None, "v")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let mut outer_unnest = base_select("outer_tbl");
    outer_unnest.schema = Some("public".into());
    outer_unnest.filter = Some(Expr::Exists {
        subquery: Box::new(inner_unnest),
        negated: false,
    });
    let p_unnest =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_unnest)), &schema).unwrap();
    assert!(
        p_unnest
            .probe_query
            .as_ref()
            .unwrap()
            .sql
            .contains("_cov_p1"),
        "UNNEST inner column should remain uncorrelated"
    );

    // Correlated LATERAL SetOp inside subquery stays inline (no _cov_p1).
    let mut lat_left = base_select("inner_tbl");
    lat_left.schema = Some("public".into());
    lat_left.filter = Some(Expr::Binary {
        left: Box::new(col(None, "inner_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("outer_tbl"), "outer_id")),
    });
    let mut lat_right = base_select("inner_tbl");
    lat_right.schema = Some("public".into());
    let mut inner_lat = base_select("inner_tbl");
    inner_lat.schema = Some("public".into());
    inner_lat.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: String::new(),
        alias: Some("lat".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::SetOp(Box::new(SetOpStmt {
            op: SetOpKind::UnionAll,
            left: QueryAst::Select(Box::new(lat_left)),
            right: QueryAst::Select(Box::new(lat_right)),
            order_by: vec![],
            limit: None,
            tag: None,
        })))),
        unnest: None,
        origin: None,
    });
    let mut outer_lat = base_select("outer_tbl");
    outer_lat.schema = Some("public".into());
    outer_lat.filter = Some(Expr::Exists {
        subquery: Box::new(inner_lat),
        negated: false,
    });
    let p_lat = compile_coverage_probe(&QueryAst::Select(Box::new(outer_lat)), &schema).unwrap();
    assert!(
        !p_lat.probe_query.as_ref().unwrap().sql.contains("_cov_p1"),
        "LATERAL SetOp referencing outer table must stay inline"
    );

    // EXCLUDED inside ON CONFLICT DO UPDATE EXISTS stays correlated (no _cov_p1).
    let mut inner_excl = base_select("inner_tbl");
    inner_excl.schema = Some("public".into());
    inner_excl.filter = Some(Expr::Binary {
        left: Box::new(col(None, "inner_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::Excluded("outer_id".into())),
    });
    let ins_oc = InsertStmt {
        schema: Some("public".into()),
        table: "outer_tbl".into(),
        columns: vec!["outer_id".into()],
        values: vec![InsertValue::Param(Value::Int4(1), PgType::Int4)],
        on_conflict: Some(OnConflict {
            target_columns: vec!["outer_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "outer_id".into(),
                    UpdateValue::Expr(Expr::Excluded("outer_id".into())),
                )],
                where_clause: Some(Box::new(Expr::Exists {
                    subquery: Box::new(inner_excl),
                    negated: false,
                })),
            },
        }),
        returning: vec![],
        tag: None,
    };
    let p_oc = compile_coverage_probe(&QueryAst::Insert(Box::new(ins_oc)), &schema).unwrap();
    assert!(
        !p_oc.probe_query.as_ref().unwrap().sql.contains("_cov_p1"),
        "EXCLUDED inside ON CONFLICT EXISTS must stay correlated"
    );

    // Tableless outer SELECT (`!outer_has_rels`) with subquery + JOIN + UNNEST + HAVING + DISTINCT + BETWEEN + LATERAL With.
    let mut inner_rich = base_select("inner_tbl");
    inner_rich.schema = Some("public".into());
    inner_rich.items = vec![
        SelectItem::Distinct(vec![col(None, "inner_id")]),
        SelectItem::Column(SelectColumn {
            table: Some("inner_tbl".into()),
            name: "inner_id".into(),
        }),
    ];
    inner_rich.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("public".into()),
        table: "inner_tbl".into(),
        alias: Some("i2".into()),
        condition: JoinCondition::On(vec![(
            "inner_tbl".into(),
            "inner_id".into(),
            "i2".into(),
            "inner_id".into(),
        )]),
        extra_filter: Some(Expr::Between {
            expr: Box::new(col(Some("i2"), "inner_id")),
            low: Box::new(i32_p(1)),
            high: Box::new(i32_p(10)),
            negated: false,
        }),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    inner_rich.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: String::new(),
        alias: Some("ju".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: Some(UnnestTable {
            alias: "ju".into(),
            columns: vec!["x".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)]],
        }),
        origin: None,
    });
    inner_rich.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: String::new(),
        alias: Some("lw".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "c".into(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(base_select("inner_tbl"))),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(base_select("inner_tbl"))),
            tag: None,
        })))),
        unnest: None,
        origin: None,
    });
    inner_rich.having = Some(Expr::Binary {
        left: Box::new(func("count", vec![Expr::Star])),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    inner_rich.order_by = vec![OrderBy {
        table: Some("inner_tbl".into()),
        column: "inner_id".into(),
        expr: None,
        descending: false,
        nulls_first: false,
        nulls_last: false,
    }];
    let mut tableless_outer = base_select("");
    tableless_outer.schema = None;
    tableless_outer.items = vec![SelectItem::Expr {
        expr: Expr::Exists {
            subquery: Box::new(inner_rich),
            negated: false,
        },
        alias: Some("ok".into()),
    }];
    let p_rich =
        compile_coverage_probe(&QueryAst::Select(Box::new(tableless_outer)), &schema).unwrap();
    assert!(p_rich.probe_query.is_some());
}

#[test]
fn correlated_subqueries_and_lateral_joins_emit_lateral_probes_across_stages() {
    let schema = dorm_schema();
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Correlated EXISTS + IN subquery + multi-stage correlated scalar (GROUP BY + HAVING + QUALIFY).
    let mut sub_grouped = base_select("booking");
    sub_grouped.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("r"), "room_id")),
    });
    sub_grouped.group_by = vec![GroupByItem::Expr(col(Some("booking"), "room_id"))];
    sub_grouped.having = Some(Expr::Binary {
        left: Box::new(func("count", vec![Expr::Star])),
        op: BinOp::Gt,
        right: Box::new(i32_p(1)),
    });
    sub_grouped.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(func("count", vec![Expr::Star])),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(2)),
                },
                i32_p(10),
            )],
            else_expr: Some(Box::new(i32_p(0))),
        },
        alias: None,
    }];
    sub_grouped.limit = Some(1);

    let mut sub_in = base_select("booking");
    sub_in.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("r"), "room_id")),
    });

    let mut outer = base_select("room");
    outer.table_alias = Some("r".into());
    outer.items = vec![
        SelectItem::Column(SelectColumn {
            table: Some("r".into()),
            name: "room_id".into(),
        }),
        SelectItem::Expr {
            expr: Expr::ScalarSubquery(Box::new(sub_grouped)),
            alias: Some("score".into()),
        },
    ];
    outer.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("r"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::InSubquery {
            expr: Box::new(col(Some("r"), "room_id")),
            subquery: Box::new(sub_in),
            negated: false,
        }),
    });
    let p_outer = compile_coverage_probe(&QueryAst::Select(Box::new(outer)), &schema).unwrap();
    let sql_outer = &p_outer.probe_query.as_ref().unwrap().sql;
    assert!(sql_outer.contains("LEFT JOIN LATERAL"));
    assert!(sql_outer.contains("coalesce(bool_or(_cov_lat0._cov_b["));
    assert!(sql_outer.contains("CROSS JOIN LATERAL"));
    assert!(sql_outer.contains("FROM LATERAL"));
    // Both `booking.room_id` and `r.room_id` are NOT NULL via inherited outer scope -> no unknown!
    assert!(p_outer
        .branches
        .iter()
        .all(|b| !(b.sql_fragment == "booking.room_id = r.room_id" && b.outcome == "unknown")));

    // 2) Correlated subquery inside GROUP BY + HAVING + QUALIFY + BoundedProj (scalar _l0 columns).
    let mut corr_in_having = base_select("booking");
    corr_in_having.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("r"), "room_id")),
    });
    let mut outer_grp = base_select("room");
    outer_grp.table_alias = Some("r".into());
    outer_grp.group_by = vec![GroupByItem::Expr(col(Some("r"), "room_id"))];
    outer_grp.having = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(func("count", vec![Expr::Star])),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Exists {
            subquery: Box::new(corr_in_having.clone()),
            negated: false,
        }),
    });
    outer_grp.items = vec![SelectItem::Expr {
        expr: Expr::Exists {
            subquery: Box::new(corr_in_having),
            negated: false,
        },
        alias: Some("has_b".into()),
    }];
    outer_grp.limit = Some(5);
    let p_grp = compile_coverage_probe(&QueryAst::Select(Box::new(outer_grp)), &schema).unwrap();
    let sql_grp = &p_grp.probe_query.as_ref().unwrap().sql;
    assert!(sql_grp.contains("AS _l0"), "{sql_grp}");
    assert!(
        sql_grp.contains("coalesce(bool_or(_l0[1]), false)"),
        "{sql_grp}"
    );

    // 3) Correlated JOIN LATERAL (including SetOp and With inside LATERAL).
    let mut lat_corr_sel = base_select("booking");
    lat_corr_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("r"), "room_id")),
    });
    let mut outer_lat = base_select("room");
    outer_lat.table_alias = Some("r".into());
    outer_lat.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("lb".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::SetOp(Box::new(SetOpStmt {
            op: SetOpKind::UnionAll,
            left: QueryAst::Select(Box::new(lat_corr_sel.clone())),
            right: QueryAst::Select(Box::new(lat_corr_sel)),
            order_by: Vec::new(),
            limit: None,
            tag: None,
        })))),
        unnest: None,
        origin: None,
    });
    let p_lat = compile_coverage_probe(&QueryAst::Select(Box::new(outer_lat)), &schema).unwrap();
    let sql_lat = &p_lat.probe_query.as_ref().unwrap().sql;
    assert!(sql_lat.contains("_cov_lat0"), "{sql_lat}");

    // 4) LikeEscape emission, nullability, volatility, and slot substitution + PG system cols NOT NULL.
    let mut like_sel = base_select("room");
    like_sel.filter = Some(Expr::Binary {
        left: Box::new(Expr::LikeEscape {
            expr: Box::new(col(Some("room"), "name")),
            pattern: Box::new(Expr::ParamSlot {
                name: "pat".into(),
                pg_type: PgType::Text,
            }),
            escape: Box::new(txt_p("!")),
            negated: false,
            case_insensitive: true,
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "xmin")),
            op: BinOp::Eq,
            right: Box::new(i32_p(42)),
        }),
    });
    let mut slots = HashMap::new();
    slots.insert("pat".into(), Value::Text("%a".into()));
    let p_like =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(like_sel)), &schema, &slots)
            .unwrap();
    let sql_like = &p_like.probe_query.as_ref().unwrap().sql;
    assert!(sql_like.contains("ILIKE $1 ESCAPE $2"), "{sql_like}");
    // `xmin` is always NOT NULL on physical `room` -> no `unknown` outcome!
    assert!(p_like
        .branches
        .iter()
        .all(|b| !(b.sql_fragment.contains("xmin") && b.outcome == "unknown")));
}

#[test]
fn merge_conditional_fallthrough_and_not_matched_by_source_full_outer_probes() {
    let schema = dorm_schema();
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // Conditional WHEN MATCHED + WHEN NOT MATCHED + WHEN NOT MATCHED BY SOURCE (with fallthroughs & RETURNING).
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("dorm".into()),
            table: "room_stage".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: Some(Expr::Binary {
                    left: Box::new(col(Some("room_stage"), "capacity")),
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
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room_stage"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::IsNotNull(Box::new(col(Some("room_stage"), "name")))),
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
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Delete,
            },
        ],
        returning: vec![MergeReturningItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(func("merge_action", vec![])),
                        op: BinOp::Eq,
                        right: Box::new(txt_p("DELETE")),
                    },
                    txt_p("gone"),
                )],
                else_expr: Some(Box::new(txt_p("kept"))),
            },
            alias: Some("act".into()),
        }],
        tag: None,
    };
    let probe = compile_coverage_probe(&QueryAst::Merge(Box::new(merge)), &schema).unwrap();
    let sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(sql.contains("SELECT true AS _cov_sp, _ms.* FROM"), "{sql}");
    assert!(sql.contains("FULL OUTER JOIN"), "{sql}");
    let outcomes: Vec<&str> = probe
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::MergeArm)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(
        outcomes,
        vec![
            "clause[0]:matched",
            "clause[1]:unmatched",
            "clause[2]:not_matched_by_source",
            "matched_fallthrough",
            "unmatched_fallthrough",
            "not_matched_by_source_fallthrough",
        ]
    );
    // Unconditional catch-all suppresses fallthrough.
    let merge_catchall = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("dorm".into()),
            table: "room_stage".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: Some(Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: None,
                action: MergeAction::DoNothing,
            },
        ],
        returning: Vec::new(),
        tag: None,
    };
    let p_ca = compile_coverage_probe(&QueryAst::Merge(Box::new(merge_catchall)), &schema).unwrap();
    assert!(p_ca
        .branches
        .iter()
        .all(|b| b.outcome != "not_matched_by_source_fallthrough"));
}

#[test]
fn correlated_subquery_and_like_escape_probe_edge_cases() {
    let schema = dorm_schema();
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let sel_col = |name: &str| {
        SelectItem::Column(SelectColumn {
            table: None,
            name: name.into(),
        })
    };
    let like_esc = Expr::LikeEscape {
        expr: Box::new(col(Some("room"), "name")),
        pattern: Box::new(txt_p("100!%%")),
        escape: Box::new(txt_p("!")),
        negated: true,
        case_insensitive: true,
    };

    // 1. Correlated EXISTS inside GROUP BY / HAVING + LikeEscape in projection & window.
    let mut inner_grouped = base_select("booking");
    inner_grouped.table_alias = Some("b".into());
    inner_grouped.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("b"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::LikeEscape {
            expr: Box::new(col(Some("b"), "status")),
            pattern: Box::new(txt_p("ok!%")),
            escape: Box::new(txt_p("!")),
            negated: false,
            case_insensitive: false,
        }),
    });
    inner_grouped.group_by = vec![GroupByItem::Expr(col(Some("b"), "room_id"))];
    inner_grouped.having = Some(Expr::Binary {
        left: Box::new(func("count", vec![col(Some("b"), "booking_id")])),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });

    let mut outer_grouped = base_select("room");
    outer_grouped.items = vec![
        sel_col("room_id"),
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(like_esc.clone(), txt_p("a"))],
                else_expr: Some(Box::new(txt_p("b"))),
            },
            alias: Some("lbl".into()),
        },
        SelectItem::Expr {
            expr: Expr::Exists {
                subquery: Box::new(inner_grouped.clone()),
                negated: false,
            },
            alias: Some("has_b".into()),
        },
    ];
    outer_grouped.group_by = vec![
        GroupByItem::Expr(col(Some("room"), "room_id")),
        GroupByItem::Expr(col(Some("room"), "name")),
    ];
    let p_grp =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_grouped)), &schema).unwrap();
    assert!(p_grp
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("NOT ILIKE"));

    // 2. Correlated subquery inside UPDATE, DELETE, and INSERT ON CONFLICT (with EXCLUDED).
    let mut corr_sub = base_select("booking");
    corr_sub.items = vec![sel_col("room_id")];
    corr_sub.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "total_cents")),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
    });
    let upd = UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "capacity".into(),
            UpdateValue::Param(Value::Int4(2), PgType::Int4),
        )],
        from: Vec::new(),
        filter: Some(Expr::Exists {
            subquery: Box::new(corr_sub.clone()),
            negated: false,
        }),
        returning: vec![ReturningItem::Expr {
            expr: like_esc.clone(),
            alias: Some("le".into()),
        }],
        tag: None,
        origin: None,
    };
    let p_upd = compile_coverage_probe(&QueryAst::Update(Box::new(upd)), &schema).unwrap();
    assert!(p_upd.probe_query.as_ref().unwrap().sql.contains("LATERAL"));

    let del = DeleteStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        using: Vec::new(),
        filter: Some(Expr::InSubquery {
            expr: Box::new(col(Some("room"), "room_id")),
            subquery: Box::new(corr_sub.clone()),
            negated: false,
        }),
        returning: Vec::new(),
        tag: None,
    };
    let p_del = compile_coverage_probe(&QueryAst::Delete(Box::new(del)), &schema).unwrap();
    assert!(p_del.probe_query.as_ref().unwrap().sql.contains("LATERAL"));

    let mut excl_sub = base_select("booking");
    excl_sub.items = vec![sel_col("room_id")];
    excl_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::Excluded("room_id".into())),
    });
    let ins_oc = InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Text("a".into()), PgType::Text),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "name".into(),
                    UpdateValue::Expr(Expr::Excluded("name".into())),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(Expr::InSubquery {
                        expr: Box::new(Expr::Excluded("room_id".into())),
                        subquery: Box::new(excl_sub.clone()),
                        negated: false,
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::Binary {
                        left: Box::new(Expr::ScalarSubquery(Box::new(excl_sub))),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                })),
            },
        }),
        returning: vec![ReturningItem::Expr {
            expr: like_esc.clone(),
            alias: Some("m".into()),
        }],
        tag: None,
    };
    let p_ins = compile_coverage_probe(&QueryAst::Insert(Box::new(ins_oc)), &schema).unwrap();
    assert!(p_ins.probe_query.is_some());

    // 3. System column `ctid` on LEFT JOIN (nullable) vs base table (non-nullable).
    let mut left_sys = base_select("room");
    left_sys.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("dorm".into()),
        table: "booking".into(),
        alias: Some("b".into()),
        condition: JoinCondition::On(vec![(
            "room".into(),
            "room_id".into(),
            "b".into(),
            "room_id".into(),
        )]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    left_sys.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "ctid")),
            op: BinOp::Ne,
            right: Box::new(txt_p("(0,1)")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("b"), "ctid")),
            op: BinOp::Ne,
            right: Box::new(txt_p("(0,1)")),
        }),
    });
    let p_sys = compile_coverage_probe(&QueryAst::Select(Box::new(left_sys)), &schema).unwrap();
    let ctid_unk: Vec<_> = p_sys
        .branches
        .iter()
        .filter(|b| b.outcome == "unknown" && b.sql_fragment.contains("ctid"))
        .collect();
    // Base table `room.ctid` is NOT NULL (no unknown), LEFT JOIN `b.ctid` IS nullable (has unknown).
    assert_eq!(ctid_unk.len(), 1);
    assert!(ctid_unk[0].sql_fragment.contains("b.ctid"));

    // 4. Correlated subquery inside WITH / UNION and MERGE with shadowed unconditional arm.
    let mut union_inner = base_select("booking");
    union_inner.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("room"), "room_id")),
    });
    let mut outer_lat_union = base_select("room");
    outer_lat_union.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("lu".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::SetOp(Box::new(SetOpStmt {
            left: QueryAst::Select(Box::new(union_inner.clone())),
            op: SetOpKind::UnionAll,
            right: QueryAst::Select(Box::new(union_inner)),
            order_by: Vec::new(),
            limit: None,
            tag: None,
        })))),
        unnest: None,
        origin: None,
    });
    assert!(compile_coverage_probe(&QueryAst::Select(Box::new(outer_lat_union)), &schema).is_ok());

    let merge_shadow = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("dorm".into()),
            table: "room_stage".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::DoNothing,
            },
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: Some(like_esc),
                action: MergeAction::Delete,
            },
        ],
        returning: Vec::new(),
        tag: None,
    };
    let p_ms = compile_coverage_probe(&QueryAst::Merge(Box::new(merge_shadow)), &schema).unwrap();
    assert!(p_ms.probe_query.is_some());

    // 5. Two correlated LEFT JOIN LATERAL (WITH _lim AS (... WHERE b.room_id = room.room_id LIMIT 1) ...)
    //    must keep each `_lim` CTE scoped INSIDE its own LATERAL (never hoisted to top-level WITH).
    let make_lat_with = |alias: &str, min_cents: i32| {
        let mut cte_sel = base_select("booking");
        cte_sel.table_alias = Some("b".into());
        cte_sel.items = vec![sel_col("booking_id")];
        cte_sel.filter = Some(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("b"), "room_id")),
                op: BinOp::Eq,
                right: Box::new(col(Some("room"), "room_id")),
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(col(Some("b"), "total_cents")),
                op: BinOp::Gt,
                right: Box::new(i32_p(min_cents)),
            }),
        });
        cte_sel.limit = Some(1);

        let mut main_sel = base_select("_lim");
        main_sel.schema = None;
        main_sel.is_cte_ref = true;
        main_sel.items = vec![SelectItem::Expr {
            expr: func("coalesce", vec![col(None, "booking_id"), i32_p(0)]),
            alias: Some("bid".into()),
        }];

        JoinClause {
            kind: JoinKind::Left,
            schema: None,
            table: String::new(),
            alias: Some(alias.into()),
            condition: JoinCondition::None,
            extra_filter: None,
            lateral_subquery: Some(Box::new(QueryAst::With(Box::new(WithStmt {
                ctes: vec![CteDef {
                    name: "_lim".into(),
                    columns: Vec::new(),
                    recursive: false,
                    materialized: None,
                    base: QueryAst::Select(Box::new(cte_sel)),
                    recursive_step: None,
                    search: None,
                    cycle: None,
                }],
                main: QueryAst::Select(Box::new(main_sel)),
                tag: None,
            })))),
            unnest: None,
            origin: None,
        }
    };
    let mut outer_two_lims = base_select("room");
    outer_two_lims.joins.push(make_lat_with("_inc_a", 100));
    outer_two_lims.joins.push(make_lat_with("_inc_b", 500));
    let p_lims =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_two_lims)), &schema).unwrap();
    let lim_sql = &p_lims.probe_query.as_ref().unwrap().sql;
    // `_lim` must NEVER be hoisted to the top-level WITH clause before `_cov_p0`.
    assert!(
        !lim_sql.starts_with("WITH _lim AS"),
        "correlated _lim CTE was wrongly hoisted to top-level WITH:\n{lim_sql}"
    );
    // Both correlated laterals keep their own lateral-scoped `WITH _lim AS`.
    assert!(
        lim_sql.matches("WITH _lim AS").count() >= 2,
        "expected lateral-scoped WITH _lim in both laterals:\n{lim_sql}"
    );
}

#[test]
fn coalesce_stops_after_non_null_argument() {
    let schema = dorm_schema();
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Leading NOT NULL column (`dorm.room.name`) stops immediately: emits only `arg[0]`
    //    and skips both unreachable `arg[1]` and any nested branches inside the fallback.
    let unreachable_case = Expr::Case {
        whens: vec![(col(Some("room"), "notes"), txt_p("flagged"))],
        else_expr: Some(Box::new(txt_p("fallback"))),
    };
    let mut non_null_first = base_select("room");
    non_null_first.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![col(Some("room"), "name"), unreachable_case],
        ),
        alias: Some("label".into()),
    }];
    let p_nn =
        compile_coverage_probe(&QueryAst::Select(Box::new(non_null_first)), &schema).unwrap();
    let outcomes_nn: Vec<(SqlBranchKind, &str)> = p_nn
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(outcomes_nn, vec![(SqlBranchKind::CoalesceArg, "arg[0]")]);

    // 2) Nullable first arg + NOT NULL fallback parameter probes `arg[0]` and `arg[1]` (no `all_null`).
    let mut nullable_first = base_select("room");
    nullable_first.items = vec![SelectItem::Expr {
        expr: func("coalesce", vec![col(Some("room"), "notes"), txt_p("none")]),
        alias: Some("note".into()),
    }];
    let p_null =
        compile_coverage_probe(&QueryAst::Select(Box::new(nullable_first)), &schema).unwrap();
    let outcomes_null: Vec<(SqlBranchKind, &str)> = p_null
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(
        outcomes_null,
        vec![
            (SqlBranchKind::CoalesceArg, "arg[0]"),
            (SqlBranchKind::CoalesceArg, "arg[1]"),
        ]
    );

    // 3) Nullable arg[0] + NOT NULL arg[1] (`room.name`) + trailing fallback stops at `arg[1]`.
    let mut middle_non_null = base_select("room");
    middle_non_null.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![
                col(Some("room"), "notes"),
                col(Some("room"), "name"),
                txt_p("unreachable"),
            ],
        ),
        alias: Some("display".into()),
    }];
    let p_mid =
        compile_coverage_probe(&QueryAst::Select(Box::new(middle_non_null)), &schema).unwrap();
    let outcomes_mid: Vec<(SqlBranchKind, &str)> = p_mid
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(
        outcomes_mid,
        vec![
            (SqlBranchKind::CoalesceArg, "arg[0]"),
            (SqlBranchKind::CoalesceArg, "arg[1]"),
        ]
    );

    // 4) All-nullable arguments still emit `arg[0]`, `arg[1]`, and `all_null`.
    let mut all_nullable = base_select("room");
    all_nullable.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![col(Some("room"), "nickname"), col(Some("room"), "notes")],
        ),
        alias: Some("opt_label".into()),
    }];
    let p_all = compile_coverage_probe(&QueryAst::Select(Box::new(all_nullable)), &schema).unwrap();
    let outcomes_all: Vec<(SqlBranchKind, &str)> = p_all
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(
        outcomes_all,
        vec![
            (SqlBranchKind::CoalesceArg, "arg[0]"),
            (SqlBranchKind::CoalesceArg, "arg[1]"),
            (SqlBranchKind::CoalesceArg, "all_null"),
        ]
    );
}

#[test]
fn probes_jsonb_nullability_custom_operators_and_from_function_sources() {
    use pgdorm_compiler::FromSource;

    let schema = SchemaNullability::from_not_null([(
        "core.room".into(),
        vec!["room_id".into(), "meta".into(), "embedding".into()],
    )]);
    let str_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };

    // 1) JSONB `->` / `->>` on a NOT NULL column can still yield NULL -> emits `unknown` branch.
    let mut sel_json_get = base_select("room");
    sel_json_get.schema = Some("core".into());
    sel_json_get.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "meta")),
            op: BinOp::JsonGetText,
            right: Box::new(str_p("tier")),
        }),
        op: BinOp::Eq,
        right: Box::new(str_p("vip")),
    });
    let p_get = compile_coverage_probe(&QueryAst::Select(Box::new(sel_json_get)), &schema).unwrap();
    assert!(
        p_get.branches.iter().any(|b| b.outcome == "unknown"),
        "JSONB ->> must retain unknown outcome even on NOT NULL column"
    );

    // 2) JSONB `?` and custom operator `<->` on NOT NULL columns omit impossible `unknown`.
    let mut sel_json_has = base_select("room");
    sel_json_has.schema = Some("core".into());
    sel_json_has.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "meta")),
            op: BinOp::JsonHasKey,
            right: Box::new(str_p("tier")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "embedding")),
                op: BinOp::custom("<->").unwrap(),
                right: Box::new(str_p("[0,1]")),
            }),
            op: BinOp::Lt,
            right: Box::new(i32_p(1)),
        }),
    });
    let p_has = compile_coverage_probe(&QueryAst::Select(Box::new(sel_json_has)), &schema).unwrap();
    assert!(!p_has.branches.iter().any(|b| b.outcome == "unknown"));

    // 3) Built-in SRF `FROM generate_series(...) AS g` is probeable (with slots, arg branches, and LEFT JOIN).
    let mut from_srf = base_select("");
    from_srf.schema = None;
    from_srf.from_source = Some(FromSource::Function {
        func: FuncExpr {
            name: FuncName::parse("generate_series").unwrap(),
            args: vec![
                func("coalesce", vec![Expr::Null, i32_p(1)]),
                Expr::ParamSlot {
                    name: "hi".into(),
                    pg_type: PgType::Int4,
                },
            ],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        },
        alias: "g".into(),
    });
    from_srf.items = vec![SelectItem::Column(SelectColumn {
        table: None,
        name: "g".into(),
    })];
    from_srf.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("core".into()),
        table: "room".into(),
        alias: None,
        condition: JoinCondition::On(vec![(
            "g".into(),
            "g".into(),
            "room".into(),
            "room_id".into(),
        )]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    from_srf.filter = Some(Expr::Binary {
        left: Box::new(col(Some("g"), "g")),
        op: BinOp::Gt,
        right: Box::new(i32_p(2)),
    });
    let mut slots = HashMap::new();
    slots.insert("hi".into(), Value::Int4(5));
    let p_srf =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(from_srf)), &schema, &slots)
            .unwrap();
    let probe_sql = &p_srf.probe_query.as_ref().unwrap().sql;
    assert!(probe_sql.contains("FROM generate_series("));
    assert!(probe_sql.contains("AS g"));
    assert!(p_srf
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CoalesceArg));
    assert!(p_srf
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate));

    // 4) Unknown user/extension SRF in `FROM` is safely skipped as VolatileFunction.
    let mut from_unknown = base_select("");
    from_unknown.schema = None;
    from_unknown.from_source = Some(FromSource::Function {
        func: FuncExpr {
            name: FuncName::parse("my_custom_srf").unwrap(),
            args: vec![i32_p(1)],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        },
        alias: "x".into(),
    });
    assert_eq!(
        compile_coverage_probe(&QueryAst::Select(Box::new(from_unknown)), &schema).unwrap_err(),
        ProbeSkipReason::VolatileFunction("my_custom_srf".into())
    );
}

#[test]
fn cte_not_null_propagation_prunes_unknown_while_respecting_outer_joins_and_shadowing() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let schema = SchemaNullability::from_not_null([
        ("node".into(), vec!["node_id".into(), "parent_id".into()]),
        ("cte:gp".into(), vec!["node_id".into(), "parent_id".into()]),
        (
            "room".into(),
            vec!["room_id".into(), "dormitory_id".into(), "floor".into()],
        ),
        ("cte:room".into(), vec!["dormitory_id".into()]),
    ]);

    let has_unknown_where = |ast: &QueryAst| {
        let probe = compile_coverage_probe(ast, &schema).unwrap();
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown")
    };

    // 1) UPDATE ... FROM CTE `gp` with NOT NULL projected columns prunes `where_predicate:unknown`.
    let gp_base = {
        let mut s = base_select("node");
        s.schema = None;
        s.items = vec![
            SelectItem::Column(SelectColumn {
                table: Some("node".into()),
                name: "node_id".into(),
            }),
            SelectItem::Column(SelectColumn {
                table: Some("node".into()),
                name: "parent_id".into(),
            }),
        ];
        s
    };
    let upd_with_gp = WithStmt {
        ctes: vec![CteDef {
            name: "gp".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(gp_base.clone())),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Update(Box::new(UpdateStmt {
            schema: None,
            table: "node".into(),
            table_alias: None,
            sets: vec![(
                "parent_id".into(),
                UpdateValue::Expr(col(Some("gp"), "parent_id")),
            )],
            from: vec![FromTable {
                schema: None,
                table: "gp".into(),
                alias: None,
                is_cte_ref: true,
            }],
            filter: Some(Expr::Binary {
                left: Box::new(Expr::Binary {
                    left: Box::new(col(Some("node"), "parent_id")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("gp"), "node_id")),
                }),
                op: BinOp::And,
                right: Box::new(Expr::Binary {
                    left: Box::new(col(Some("gp"), "parent_id")),
                    op: BinOp::Ne,
                    right: Box::new(col(Some("node"), "parent_id")),
                }),
            }),
            returning: vec![],
            tag: None,
            origin: None,
        })),
        tag: None,
    };
    assert!(!has_unknown_where(&QueryAst::With(Box::new(upd_with_gp))));

    // 2) Unqualified column in `SELECT ... FROM gp WHERE node_id = 1` resolves via `cte:gp`.
    let mut from_gp = base_select("gp");
    from_gp.schema = None;
    from_gp.is_cte_ref = true;
    from_gp.filter = Some(Expr::Binary {
        left: Box::new(col(None, "node_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(!has_unknown_where(&QueryAst::Select(Box::new(from_gp))));

    // 3) INNER JOIN CTE prunes unknown; LEFT JOIN CTE keeps unknown; correlated outer CTE propagates.
    let make_join_cte = |kind: JoinKind| {
        let mut s = base_select("node");
        s.schema = None;
        s.joins.push(JoinClause {
            kind,
            schema: None,
            table: "gp".into(),
            alias: None,
            condition: JoinCondition::On(vec![(
                "node".into(),
                "parent_id".into(),
                "gp".into(),
                "node_id".into(),
            )]),
            extra_filter: None,
            lateral_subquery: None,
            unnest: None,
            origin: None,
        });
        s.filter = Some(Expr::Binary {
            left: Box::new(col(Some("gp"), "parent_id")),
            op: BinOp::Eq,
            right: Box::new(i32_p(1)),
        });
        QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "gp".into(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(gp_base.clone())),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(s)),
            tag: None,
        }))
    };
    assert!(!has_unknown_where(&make_join_cte(JoinKind::Inner)));
    assert!(has_unknown_where(&make_join_cte(JoinKind::Left)));

    let mut corr_sub = base_select("node");
    corr_sub.schema = None;
    corr_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("node"), "node_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("gp"), "parent_id")),
    });
    let mut outer_gp = base_select("gp");
    outer_gp.schema = None;
    outer_gp.is_cte_ref = true;
    outer_gp.filter = Some(Expr::Exists {
        subquery: Box::new(corr_sub),
        negated: false,
    });
    let corr_probe = compile_coverage_probe(
        &QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "gp".into(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(gp_base)),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(outer_gp)),
            tag: None,
        })),
        &schema,
    )
    .unwrap();
    assert!(!corr_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 4) CTE named `room` uses `cte:room` (`dormitory_id` NOT NULL, `floor` nullable), NOT table `room`.
    let mut shadow_floor = base_select("room");
    shadow_floor.schema = None;
    shadow_floor.is_cte_ref = true;
    shadow_floor.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "floor")),
        op: BinOp::Gt,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&QueryAst::Select(Box::new(shadow_floor))));

    let mut shadow_dorm = base_select("room");
    shadow_dorm.schema = None;
    shadow_dorm.is_cte_ref = true;
    shadow_dorm.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "dormitory_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(!has_unknown_where(&QueryAst::Select(Box::new(shadow_dorm))));
}

#[test]
fn merge_cte_on_never_and_source_returning_probe_and_writable_cte_skip() {
    let schema = dorm_schema();

    // 1) Read-only CTE -> MERGE USING cte AS s ON FALSE RETURNING t.room_id, s.code
    let src_sel = base_select("guest");
    let merge_cte = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Cte("input_rows".into()),
        on: vec![],
        on_never: true,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::NotMatchedByTarget,
            condition: Some(Expr::Binary {
                left: Box::new(col(Some("input_rows"), "capacity")),
                op: BinOp::Gt,
                right: Box::new(Expr::ParamSlot {
                    name: "min_cap".into(),
                    pg_type: PgType::Int4,
                }),
            }),
            action: MergeAction::Insert {
                columns: vec![("capacity".into(), MergeValue::SourceCol("capacity".into()))],
            },
        }],
        returning: vec![
            MergeReturningItem::TargetCol("room_id".into()),
            MergeReturningItem::SourceCol("source_key".into()),
        ],
        tag: None,
    };
    let with_ro = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "input_rows".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(src_sel)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_cte.clone())),
        tag: None,
    }));
    let slots = HashMap::from([("min_cap".into(), Value::Int4(2))]);
    let probe = compile_coverage_probe_with_slots(&with_ro, &schema, &slots).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("SELECT * FROM input_rows AS _ms"),
        "{probe_sql}"
    );
    assert!(
        probe_sql.contains("LEFT JOIN dorm.room AS t ON FALSE"),
        "{probe_sql}"
    );
    assert!(probe_sql.contains("s.capacity > $1"), "{probe_sql}");
    insta::assert_snapshot!("cov_merge_cte_on_never_probe", probe_sql);

    // 2) Writable CTE -> MERGE USING cte AS s ON FALSE skips cleanly as WritableCte.
    let ins_base = InsertStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        columns: vec!["email".into()],
        values: vec![InsertValue::Param(
            Value::Text("a@dorm.io".into()),
            PgType::Text,
        )],
        on_conflict: None,
        returning: vec![ReturningItem::Column("guest_id".into())],
        tag: None,
    };
    let with_writable = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "input_rows".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Insert(Box::new(ins_base)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_cte)),
        tag: None,
    }));
    assert_eq!(
        compile_coverage_probe(&with_writable, &schema).unwrap_err(),
        ProbeSkipReason::WritableCte
    );
}

#[test]
fn merge_on_never_skips_target_filter_and_preserves_same_name_source_alias() {
    let schema = SchemaNullability::from_not_null([
        ("dorm.room".into(), vec!["room_id".into(), "active".into()]),
        ("staging.room".into(), vec!["room_id".into()]),
    ]);
    let eq_bool = |lhs: Expr, v: bool| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Bool(v),
            pg_type: PgType::Bool,
        }),
    };
    let gt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };

    // 1) MERGE ON FALSE with target_filter: skips target_filter stage and omits AND (<tf>).
    let merge_on_never_tf = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Cte("room".into()),
        on: vec![],
        on_never: true,
        target_filter: Some(eq_bool(col(Some("t"), "active"), true)),
        clauses: vec![MergeClause {
            kind: MergeMatchKind::NotMatchedByTarget,
            condition: Some(gt_i32(col(Some("s"), "capacity"), 0)),
            action: MergeAction::Insert {
                columns: vec![("capacity".into(), MergeValue::SourceCol("capacity".into()))],
            },
        }],
        returning: vec![MergeReturningItem::TargetCol("room_id".into())],
        tag: None,
    };
    let with_same_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "room".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(SelectStmt {
                schema: Some("dorm".into()),
                table: "room".into(),
                table_alias: None,
                is_cte_ref: false,
                unnest_from: None,
                from_source: None,
                items: vec![SelectItem::Column(SelectColumn {
                    table: None,
                    name: "capacity".into(),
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
            })),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_on_never_tf)),
        tag: None,
    }));
    let probe = compile_coverage_probe(&with_same_cte, &schema).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        !probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::JoinPredicate),
        "on_never must skip target_filter JoinPredicate stage: {:?}",
        probe.branches
    );
    assert!(
        probe_sql.contains("LEFT JOIN dorm.room AS t ON FALSE"),
        "on_never must emit ON FALSE:\n{probe_sql}"
    );
    assert!(
        !probe_sql.contains("ON FALSE AND"),
        "on_never must not append AND (<tf>) after ON FALSE:\n{probe_sql}"
    );
    // CTE "room" aliased as "s" is shadowed (not falling back to dorm.room), so s.capacity is nullable.
    assert!(
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"),
        "same-name CTE source alias `s` must shadow physical table nullability: {:?}",
        probe.branches
    );

    // 2) Cross-schema same-table-name MERGE: staging.room -> dorm.room preserves src_schema on `s`.
    let merge_cross_schema = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("staging".into()),
            table: "room".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::Matched,
            // `active` is NOT NULL on dorm.room (t) but NULLABLE on staging.room (s).
            condition: Some(eq_bool(col(Some("s"), "active"), true)),
            action: MergeAction::DoNothing,
        }],
        returning: vec![],
        tag: None,
    };
    let probe_cs =
        compile_coverage_probe(&QueryAst::Merge(Box::new(merge_cross_schema)), &schema).unwrap();
    assert!(
        probe_cs
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"),
        "cross-schema source alias `s` must use staging.room nullability (active nullable): {:?}",
        probe_cs.branches
    );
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

#[test]
fn transparent_ast_provenance_seek_table_filter_and_dml() {
    let schema = dorm_schema();
    let eq_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };
    let gt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };
    let lt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Lt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };

    // 1) Transparency: Expr::Annotated produces byte-identical SQL and ShapeHash.
    let seek_raw = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Ge,
            right: Box::new(Expr::Param {
                value: Value::Int4(4),
                pg_type: PgType::Int4,
            }),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(gt_i32(col(Some("room"), "capacity"), 4)),
            op: BinOp::Or,
            right: Box::new(lt_i32(col(Some("room"), "room_id"), 99)),
        }),
    };
    let mut sel_plain = base_select("room");
    sel_plain.filter = Some(seek_raw.clone());
    let mut sel_seek = base_select("room");
    sel_seek.filter = Some(Expr::Annotated {
        expr: Box::new(seek_raw),
        origin: ExprOrigin::SeekCursor,
    });
    let q_plain = compile_select(&sel_plain);
    let q_seek = compile_select(&sel_seek);
    assert_eq!(q_plain.sql, q_seek.sql);
    assert_eq!(q_plain.shape_hash, q_seek.shape_hash);
    assert_eq!(
        sel_seek.filter.as_ref().unwrap().referenced_tables(),
        vec!["room"]
    );

    // 2) SeekCursor collapses multi-column tie-breaker tree from 8 branches -> 2.
    let p_plain = compile_coverage_probe(&QueryAst::Select(Box::new(sel_plain)), &schema).unwrap();
    let p_seek = compile_coverage_probe(&QueryAst::Select(Box::new(sel_seek)), &schema).unwrap();
    assert_eq!(p_plain.branches.len(), 8);
    assert_eq!(p_seek.branches.len(), 2);
    assert_eq!(p_seek.branches[0].kind, SqlBranchKind::SeekCursor);
    assert_eq!(p_seek.branches[0].outcome, "kept");
    assert_eq!(p_seek.branches[0].origin.as_deref(), Some("seek_cursor"));
    assert_eq!(p_seek.branches[1].outcome, "filtered_out");

    // 3) TableFilter (DefaultFilter + StiDiscriminator) tags rollup_key cleanly.
    let mut sel_tf = base_select("room");
    sel_tf.filter = Some(Expr::Binary {
        left: Box::new(Expr::Annotated {
            expr: Box::new(gt_i32(col(Some("room"), "capacity"), 0)),
            origin: ExprOrigin::TableFilter {
                table_key: "dorm.room".into(),
                kind: TableFilterKind::DefaultFilter,
            },
        }),
        op: BinOp::And,
        right: Box::new(Expr::Annotated {
            expr: Box::new(eq_i32(col(Some("room"), "room_id"), 1)),
            origin: ExprOrigin::TableFilter {
                table_key: "dorm.room".into(),
                kind: TableFilterKind::StiDiscriminator,
            },
        }),
    });
    let p_tf = compile_coverage_probe(&QueryAst::Select(Box::new(sel_tf)), &schema).unwrap();
    assert!(p_tf.branches.iter().any(|b| {
        b.origin.as_deref() == Some("default_filter")
            && b.rollup_key.as_deref() == Some("table_filter:dorm.room:default_filter")
    }));
    assert!(p_tf.branches.iter().any(|b| {
        b.origin.as_deref() == Some("sti_discriminator")
            && b.rollup_key.as_deref() == Some("table_filter:dorm.room:sti_discriminator")
    }));

    // 4) OptimisticLock UPDATE drops from 8 branches -> 2 (`optimistic_lock:matched` / `conflict`).
    let opt_lock_pred = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(eq_i32(col(None, "xmin"), 123)),
            op: BinOp::And,
            right: Box::new(eq_i32(col(None, "room_id"), 1)),
        }),
        origin: ExprOrigin::OptimisticLock,
    };
    let upd_opt = UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "capacity".into(),
            UpdateValue::Param(Value::Int4(5), PgType::Int4),
        )],
        from: vec![],
        filter: Some(opt_lock_pred),
        returning: vec![ReturningItem::Column("room_id".into())],
        tag: None,
        origin: Some(DmlOrigin::OptimisticLockUpdate),
    };
    let p_opt = compile_coverage_probe(&QueryAst::Update(Box::new(upd_opt)), &schema).unwrap();
    assert_eq!(p_opt.branches.len(), 2, "{:?}", p_opt.branches);
    assert_eq!(p_opt.branches[0].kind, SqlBranchKind::OptimisticLock);
    assert_eq!(p_opt.branches[0].outcome, "matched");
    assert_eq!(p_opt.branches[0].origin.as_deref(), Some("optimistic_lock"));
    assert_eq!(p_opt.branches[1].outcome, "conflict");
    assert!(p_opt.probe_query.is_none());
    assert_eq!(
        finalize_probe_hits(&p_opt, &[], Some(1), None),
        vec![true, false]
    );
    assert_eq!(
        finalize_probe_hits(&p_opt, &[], Some(0), None),
        vec![false, true]
    );
}

#[test]
fn transparent_ast_provenance_include_knn_and_semi_join() {
    let schema = dorm_schema();
    let gt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };

    // 1) Include: 1 IncludeChildren decision (2 branches) + user where only (skips correlation & coalesce).
    let corr_inc = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        origin: ExprOrigin::SemiJoinCorrelation,
    };
    let mut inc_inner = base_select("booking");
    inc_inner.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![
                func("jsonb_agg", vec![col(Some("booking"), "booking_id")]),
                func("jsonb_build_array", vec![]),
            ],
        ),
        alias: Some("items".into()),
    }];
    inc_inner.filter = Some(corr_inc.clone());
    let mut sel_inc = base_select("room");
    sel_inc.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: Some("_inc_booking".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(inc_inner.clone())))),
        unnest: None,
        origin: Some(JoinOrigin::Include),
    });
    let p_inc = compile_coverage_probe(&QueryAst::Select(Box::new(sel_inc)), &schema).unwrap();
    assert_eq!(p_inc.branches.len(), 2, "{:?}", p_inc.branches);
    assert_eq!(p_inc.branches[0].kind, SqlBranchKind::IncludeChildren);
    assert_eq!(p_inc.branches[0].outcome, "has_children");
    assert_eq!(p_inc.branches[0].origin.as_deref(), Some("include"));
    assert_eq!(p_inc.branches[1].outcome, "empty");

    // Include with user where emits IncludeChildren (2) + user where (2) = 4 branches.
    inc_inner.filter = Some(Expr::Binary {
        left: Box::new(corr_inc),
        op: BinOp::And,
        right: Box::new(gt_i32(col(Some("booking"), "booking_id"), 10)),
    });
    let mut sel_inc_where = base_select("room");
    sel_inc_where.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: Some("_inc_booking".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(inc_inner)))),
        unnest: None,
        origin: Some(JoinOrigin::Include),
    });
    let p_inc_w =
        compile_coverage_probe(&QueryAst::Select(Box::new(sel_inc_where)), &schema).unwrap();
    assert_eq!(p_inc_w.branches.len(), 4, "{:?}", p_inc_w.branches);

    // 2) KnnJoin drops UNION ALL + <=/> explosion to just 2 JoinMatch branches.
    let make_knn_arm = |op: BinOp| {
        let corr = Expr::Annotated {
            expr: Box::new(Expr::Binary {
                left: Box::new(col(Some("booking"), "room_id")),
                op,
                right: Box::new(col(Some("room"), "room_id")),
            }),
            origin: ExprOrigin::SemiJoinCorrelation,
        };
        let mut arm = base_select("booking");
        arm.filter = Some(corr);
        arm
    };
    let knn_union = QueryAst::SetOp(Box::new(SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(make_knn_arm(BinOp::Le))),
        right: QueryAst::Select(Box::new(make_knn_arm(BinOp::Gt))),
        order_by: vec![],
        limit: Some(1),
        tag: None,
    }));
    let mut sel_knn = base_select("room");
    sel_knn.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("booking".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(knn_union)),
        unnest: None,
        origin: Some(JoinOrigin::KnnJoin),
    });
    let p_knn = compile_coverage_probe(&QueryAst::Select(Box::new(sel_knn)), &schema).unwrap();
    assert_eq!(p_knn.branches.len(), 2, "{:?}", p_knn.branches);
    assert_eq!(p_knn.branches[0].kind, SqlBranchKind::JoinMatch);
    assert_eq!(p_knn.branches[0].origin.as_deref(), Some("knn_join"));

    // 3) SemiJoin with synthesized correlation emits ONLY 2 EXISTS branches (true / false).
    let mut semi_sub = base_select("booking");
    semi_sub.filter = Some(Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        origin: ExprOrigin::SemiJoinCorrelation,
    });
    let mut sel_semi = base_select("room");
    sel_semi.filter = Some(Expr::Exists {
        subquery: Box::new(semi_sub),
        negated: false,
    });
    let p_semi = compile_coverage_probe(&QueryAst::Select(Box::new(sel_semi)), &schema).unwrap();
    assert_eq!(p_semi.branches.len(), 2, "{:?}", p_semi.branches);
    assert_eq!(p_semi.branches[0].kind, SqlBranchKind::WherePredicate);
}

#[test]
fn dynamic_safe_function_catalog_and_unknown_func_names() {
    use pgdorm_compiler::{query_unknown_func_names, BuiltinKind};

    let mut sel = base_select("room");
    sel.items = vec![SelectItem::Expr {
        expr: func("ext.my_agg", vec![col(Some("room"), "capacity")]),
        alias: Some("agg_val".into()),
    }];
    sel.filter = Some(Expr::Binary {
        left: Box::new(func(
            "pg_trgm.similarity",
            vec![
                col(Some("room"), "name"),
                Expr::Param {
                    value: Value::Text("loft".into()),
                    pg_type: PgType::Text,
                },
            ],
        )),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Float8(0.3),
            pg_type: PgType::Float8,
        }),
    });
    let ast = QueryAst::Select(Box::new(sel));

    // Sorted, deduplicated non-builtin function names.
    assert_eq!(
        query_unknown_func_names(&ast),
        vec!["ext.my_agg", "pg_trgm.similarity"]
    );

    // Without dynamic safe_functions, rejected as VolatileFunction.
    assert!(matches!(
        compile_coverage_probe(&ast, &dorm_schema()).unwrap_err(),
        ProbeSkipReason::VolatileFunction(_)
    ));

    // With dynamic safe_functions, accepted; external scalar defaults to AlwaysCanBeNull (emits unknown)
    // and external Aggregate is recognized as grouping.
    let dynamic_schema = dorm_schema().with_safe_functions([
        ("pg_trgm.similarity".into(), BuiltinKind::Scalar),
        ("ext.my_agg".into(), BuiltinKind::Aggregate),
        ("statement_timestamp".into(), BuiltinKind::Scalar),
        ("setseed".into(), BuiltinKind::Scalar),
    ]);
    let probe = compile_coverage_probe(&ast, &dynamic_schema).unwrap();
    assert!(
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"),
        "external scalar must default to AlwaysCanBeNull: {:?}",
        probe.branches
    );

    // Hard-blocked deceptive-stable & session-mutating built-ins can NEVER be whitelisted.
    for blocked in ["statement_timestamp", "setseed", "lo_open"] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: func(blocked, vec![]),
            alias: Some("x".into()),
        }];
        assert_eq!(
            compile_coverage_probe(&QueryAst::Select(Box::new(s)), &dynamic_schema).unwrap_err(),
            ProbeSkipReason::VolatileFunction(blocked.into())
        );
    }
}

#[test]
fn greatest_least_core_and_strict_profile_branches() {
    let schema = dorm_schema();
    let strict_schema = dorm_schema().with_strict(true);

    // 1) Core default: GREATEST(nullable, nullable) emits arg[0], arg[1], all_null;
    //    LEAST(nullable, not_null) omits all_null.
    let mut sel_gl = base_select("room");
    sel_gl.items = vec![
        SelectItem::Expr {
            expr: func(
                "greatest",
                vec![col(Some("room"), "notes"), col(Some("room"), "subtitle")],
            ),
            alias: Some("g".into()),
        },
        SelectItem::Expr {
            expr: func(
                "least",
                vec![col(Some("room"), "notes"), col(Some("room"), "name")],
            ),
            alias: Some("l".into()),
        },
    ];
    let p_gl = compile_coverage_probe(&QueryAst::Select(Box::new(sel_gl)), &schema).unwrap();
    let gl_outcomes: Vec<&str> = p_gl
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::GreatestLeastArg)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(
        gl_outcomes,
        vec!["arg[0]", "arg[1]", "all_null", "arg[0]", "arg[1]"]
    );

    // 2) Strict profile: INNER JOIN, LIMIT/OFFSET, DISTINCT/DISTINCT ON, EqAny/NeAll/NOT IN.
    let mut sel_strict = base_select("room");
    sel_strict.items = vec![
        SelectItem::Distinct(vec![col(Some("room"), "capacity")]),
        SelectItem::Column(SelectColumn {
            table: Some("room".into()),
            name: "room_id".into(),
        }),
    ];
    sel_strict.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "booking".into(),
        alias: None,
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    sel_strict.filter = Some(Expr::Binary {
        left: Box::new(Expr::EqAny {
            expr: Box::new(col(Some("room"), "room_id")),
            elem_type: PgType::Int8,
            values: vec![Value::Int8(1), Value::Int8(2)],
        }),
        op: BinOp::And,
        right: Box::new(Expr::InList {
            expr: Box::new(col(Some("room"), "capacity")),
            list: vec![Expr::Param {
                value: Value::Int4(4),
                pg_type: PgType::Int4,
            }],
            negated: true,
        }),
    });
    sel_strict.limit = Some(10);
    sel_strict.offset = Some(5);

    let ast = QueryAst::Select(Box::new(sel_strict));
    // Default (strict = false) emits none of the strict-only branch kinds.
    let p_default = compile_coverage_probe(&ast, &schema).unwrap();
    assert!(!p_default.branches.iter().any(|b| matches!(
        b.kind,
        SqlBranchKind::JoinMatch
            | SqlBranchKind::LimitOffset
            | SqlBranchKind::DistinctOutcome
            | SqlBranchKind::ArrayPredOutcome
    )));

    // Strict (strict = true) emits INNER JOIN JoinMatch, DistinctOutcome, LimitOffset, ArrayPredOutcome.
    let p_strict = compile_coverage_probe(&ast, &strict_schema).unwrap();
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinMatch && b.outcome == "empty"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::DistinctOutcome && b.outcome == "deduplicated"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::LimitOffset && b.outcome == "truncated"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::ArrayPredOutcome && b.outcome == "empty_array"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::ArrayPredOutcome && b.outcome == "has_null"));
    let strict_sql = &p_strict.probe_query.as_ref().unwrap().sql;
    assert!(strict_sql.contains("cardinality("), "{strict_sql}");
    assert!(
        strict_sql.contains("EXISTS (SELECT 1 FROM unnest("),
        "{strict_sql}"
    );
}

#[test]
fn provenance_enum_roundtrips_and_shortcut_annotations() {
    use pgdorm_compiler::{compile_ddl_expr, BuiltinKind};

    // 1) Provenance & BuiltinKind key roundtrips + DDL transparency.
    assert_eq!(
        TableFilterKind::from_key("default_filter"),
        Some(TableFilterKind::DefaultFilter)
    );
    assert_eq!(
        TableFilterKind::from_key("sti_discriminator"),
        Some(TableFilterKind::StiDiscriminator)
    );
    assert_eq!(TableFilterKind::from_key("other"), None);
    assert_eq!(ExprOrigin::SeekCursor.as_str(), "seek_cursor");
    assert_eq!(
        ExprOrigin::SemiJoinCorrelation.as_str(),
        "semi_join_correlation"
    );
    assert_eq!(ExprOrigin::OptimisticLock.as_str(), "optimistic_lock");
    assert_eq!(ExprOrigin::ShortcutPkMatch.as_str(), "shortcut_pk_match");
    assert_eq!(ExprOrigin::SeekCursor.rollup_key(), None);
    for (k, v) in [
        ("include", JoinOrigin::Include),
        ("asof_join", JoinOrigin::AsofJoin),
        ("knn_join", JoinOrigin::KnnJoin),
    ] {
        assert_eq!(JoinOrigin::from_key(k), Some(v));
        assert_eq!(v.as_str(), k);
    }
    assert_eq!(JoinOrigin::from_key("other"), None);
    for (k, v) in [
        ("shortcut_update_by_pk", DmlOrigin::ShortcutUpdateByPk),
        ("optimistic_lock_update", DmlOrigin::OptimisticLockUpdate),
    ] {
        assert_eq!(DmlOrigin::from_key(k), Some(v));
        assert_eq!(v.as_str(), k);
    }
    assert_eq!(DmlOrigin::from_key("other"), None);
    for (k, v) in [
        ("scalar", BuiltinKind::Scalar),
        ("aggregate", BuiltinKind::Aggregate),
        ("window", BuiltinKind::Window),
        ("set_returning", BuiltinKind::SetReturning),
    ] {
        assert_eq!(BuiltinKind::from_key(k), Some(v));
    }
    assert_eq!(BuiltinKind::from_key("unknown"), None);

    let ann_ddl = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(None, "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            }),
        }),
        origin: ExprOrigin::ShortcutPkMatch,
    };
    assert_eq!(compile_ddl_expr(&ann_ddl).unwrap(), "capacity > 0");
}

#[test]
fn shortcut_update_and_annotated_select_table_filter_branches() {
    // ShortcutUpdateByPk + ShortcutPkMatch + OptimisticLock in SELECT + TableFilter standalone & in CASE.
    let schema = dorm_schema();
    let pk_match = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(None, "room_id")),
            op: BinOp::Eq,
            right: Box::new(Expr::ParamSlot {
                name: "rid".into(),
                pg_type: PgType::Int8,
            }),
        }),
        origin: ExprOrigin::ShortcutPkMatch,
    };
    let tf_filter = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(None, "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            }),
        }),
        origin: ExprOrigin::TableFilter {
            table_key: "dorm.room".into(),
            kind: TableFilterKind::DefaultFilter,
        },
    };
    let upd_sc = UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "capacity".into(),
            UpdateValue::Param(Value::Int4(3), PgType::Int4),
        )],
        from: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(tf_filter.clone()),
            op: BinOp::And,
            right: Box::new(pk_match.clone()),
        }),
        returning: vec![],
        tag: None,
        origin: Some(DmlOrigin::ShortcutUpdateByPk),
    };
    let slots = HashMap::from([("rid".into(), Value::Int8(7))]);
    let p_sc =
        compile_coverage_probe_with_slots(&QueryAst::Update(Box::new(upd_sc)), &schema, &slots)
            .unwrap();
    assert!(p_sc
        .branches
        .iter()
        .any(|b| b.origin.as_deref() == Some("shortcut_update_by_pk")));
    assert!(p_sc
        .branches
        .iter()
        .any(|b| b.rollup_key.as_deref() == Some("table_filter:dorm.room:default_filter")));

    let mut sel_ann = base_select("room");
    sel_ann.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                tf_filter.clone(),
                Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                },
            )],
            else_expr: Some(Box::new(Expr::Annotated {
                expr: Box::new(func(
                    "coalesce",
                    vec![
                        col(Some("room"), "notes"),
                        Expr::Param {
                            value: Value::Text("x".into()),
                            pg_type: PgType::Text,
                        },
                    ],
                )),
                origin: ExprOrigin::TableFilter {
                    table_key: "dorm.room".into(),
                    kind: TableFilterKind::DefaultFilter,
                },
            })),
        },
        alias: Some("c".into()),
    }];
    sel_ann.filter = Some(Expr::Binary {
        left: Box::new(pk_match),
        op: BinOp::Or,
        right: Box::new(Expr::Annotated {
            expr: Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Int4(2),
                    pg_type: PgType::Int4,
                }),
            }),
            origin: ExprOrigin::OptimisticLock,
        }),
    });
    let p_ann =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(sel_ann)), &schema, &slots)
            .unwrap();
    assert!(p_ann
        .branches
        .iter()
        .any(|b| b.origin.as_deref() == Some("shortcut_pk_match")));
    assert!(p_ann
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::OptimisticLock));

    // Top-level standalone TableFilter clause.
    let mut sel_tf_only = base_select("room");
    sel_tf_only.filter = Some(tf_filter);
    let p_tf_only =
        compile_coverage_probe(&QueryAst::Select(Box::new(sel_tf_only)), &schema).unwrap();
    assert!(p_tf_only
        .branches
        .iter()
        .all(|b| b.rollup_key.as_deref() == Some("table_filter:dorm.room:default_filter")));
}

#[test]
fn dynamic_srf_and_insert_many_comment_default_safety() {
    use pgdorm_compiler::{BuiltinKind, FromSource};

    let schema = dorm_schema();
    // Dynamic SRF safety + dynamic FROM function + comments/escaped-quotes in default SQL +
    // omitted server default referenced in ON CONFLICT DO UPDATE.
    let srf_schema = dorm_schema().with_safe_functions([
        ("ext.my_srf".into(), BuiltinKind::SetReturning),
        ("ext.my_fn".into(), BuiltinKind::Scalar),
    ]);
    let mut sel_srf_expr = base_select("room");
    sel_srf_expr.items = vec![SelectItem::Expr {
        expr: func("ext.my_srf", vec![]),
        alias: Some("s".into()),
    }];
    assert_eq!(
        compile_coverage_probe(&QueryAst::Select(Box::new(sel_srf_expr)), &srf_schema).unwrap_err(),
        ProbeSkipReason::SetReturningExpr("ext.my_srf".into())
    );
    let mut sel_from_srf = base_select("");
    sel_from_srf.schema = None;
    sel_from_srf.from_source = Some(FromSource::Function {
        func: FuncExpr {
            name: FuncName::parse("ext.my_srf").unwrap(),
            args: vec![],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        },
        alias: "s".into(),
    });
    assert!(compile_coverage_probe(&QueryAst::Select(Box::new(sel_from_srf)), &srf_schema).is_ok());

    let ins_comments = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Null],
            vec![Value::Text("a".into()), Value::Null],
        ],
        column_defaults: vec![
            Some((vec![true, false], None)),
            Some((
                vec![true, false],
                Some("/* block */ 'it''s random()' -- line\n".into()),
            )),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["name".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "capacity".into(),
                    UpdateValue::Expr(Expr::Between {
                        expr: Box::new(Expr::Excluded("room_id".into())),
                        low: Box::new(Expr::Param {
                            value: Value::Int8(1),
                            pg_type: PgType::Int8,
                        }),
                        high: Box::new(Expr::Param {
                            value: Value::Int8(10),
                            pg_type: PgType::Int8,
                        }),
                        negated: false,
                    }),
                )],
                where_clause: None,
            },
        }),
        returning: vec![],
        tag: None,
    };
    assert!(matches!(
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_comments)), &schema).unwrap_err(),
        ProbeSkipReason::UnsupportedSql(_)
    ));
}

#[test]
fn include_limit_asof_inner_knn_where_and_strict_plain_distinct_offset_slots() {
    let schema = dorm_schema();
    let strict_schema = dorm_schema().with_strict(true);
    let gt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };

    // 1) Include with _lim CTE (`limit=`) + AsofJoin (INNER) + KnnJoin with user where.
    let corr = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        origin: ExprOrigin::SemiJoinCorrelation,
    };
    let mut lim_sub = base_select("booking");
    lim_sub.filter = Some(corr.clone());
    lim_sub.limit = Some(2);
    let inc_with = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "_lim".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(lim_sub)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(base_select("_lim"))),
        tag: None,
    }));
    let mut asof_sub = base_select("booking");
    asof_sub.filter = Some(corr.clone());
    asof_sub.limit = Some(1);
    let make_knn_w = |op: BinOp| {
        let c = Expr::Annotated {
            expr: Box::new(Expr::Binary {
                left: Box::new(col(Some("booking"), "room_id")),
                op,
                right: Box::new(col(Some("room"), "room_id")),
            }),
            origin: ExprOrigin::SemiJoinCorrelation,
        };
        let mut arm = base_select("booking");
        arm.filter = Some(Expr::Binary {
            left: Box::new(c),
            op: BinOp::And,
            right: Box::new(gt_i32(col(Some("booking"), "booking_id"), 5)),
        });
        arm
    };
    let knn_w = QueryAst::SetOp(Box::new(SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(make_knn_w(BinOp::Le))),
        right: QueryAst::Select(Box::new(make_knn_w(BinOp::Gt))),
        order_by: vec![],
        limit: Some(1),
        tag: None,
    }));
    let mut sel_multi = base_select("room");
    sel_multi.joins = vec![
        JoinClause {
            kind: JoinKind::Cross,
            schema: None,
            table: String::new(),
            alias: Some("_inc_booking".into()),
            condition: JoinCondition::None,
            extra_filter: None,
            lateral_subquery: Some(Box::new(inc_with)),
            unnest: None,
            origin: Some(JoinOrigin::Include),
        },
        JoinClause {
            kind: JoinKind::Inner,
            schema: None,
            table: String::new(),
            alias: Some("asof_b".into()),
            condition: JoinCondition::None,
            extra_filter: None,
            lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(asof_sub)))),
            unnest: None,
            origin: Some(JoinOrigin::AsofJoin),
        },
        JoinClause {
            kind: JoinKind::Left,
            schema: None,
            table: String::new(),
            alias: Some("knn_b".into()),
            condition: JoinCondition::None,
            extra_filter: None,
            lateral_subquery: Some(Box::new(knn_w)),
            unnest: None,
            origin: Some(JoinOrigin::KnnJoin),
        },
    ];
    let p_multi = compile_coverage_probe(&QueryAst::Select(Box::new(sel_multi)), &schema).unwrap();
    assert!(p_multi
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::IncludeChildren));
    assert!(p_multi
        .branches
        .iter()
        .any(|b| b.origin.as_deref() == Some("asof_join")));
    assert!(p_multi
        .branches
        .iter()
        .any(|b| b.origin.as_deref() == Some("knn_join")));
    assert!(p_multi
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.sql_fragment.contains("booking_id")));

    // 2) Strict mode: plain DISTINCT (with Col + Expr), OFFSET-only, EqAnySlot, NeAll, empty NOT IN.
    let mut sel_s2 = base_select("room");
    sel_s2.items = vec![
        SelectItem::Distinct(vec![]),
        SelectItem::Column(SelectColumn {
            table: Some("room".into()),
            name: "room_id".into(),
        }),
        SelectItem::Expr {
            expr: col(Some("room"), "name"),
            alias: Some("n".into()),
        },
    ];
    sel_s2.filter = Some(Expr::Binary {
        left: Box::new(Expr::EqAnySlot {
            expr: Box::new(col(Some("room"), "room_id")),
            name: "ids".into(),
            elem_type: PgType::Int8,
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::NeAll {
                expr: Box::new(col(Some("room"), "capacity")),
                elem_type: PgType::Int4,
                values: vec![Value::Int4(0)],
            }),
            op: BinOp::And,
            right: Box::new(Expr::InList {
                expr: Box::new(col(Some("room"), "capacity")),
                list: vec![],
                negated: true,
            }),
        }),
    });
    sel_s2.offset = Some(3);
    let p_s2 = compile_coverage_probe(&QueryAst::Select(Box::new(sel_s2)), &strict_schema).unwrap();
    assert!(p_s2
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::DistinctOutcome && b.outcome == "unique"));
    assert!(p_s2
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::LimitOffset && b.outcome == "not_truncated"));
    assert!(p_s2
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::ArrayPredOutcome && b.outcome == "empty_array"));

    // 3) MERGE with Select(is_cte_ref=true) and Select(table) sources.
    let merge_sel_cte = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Select(Box::new(SelectStmt {
            schema: None,
            table: "src_cte".into(),
            table_alias: None,
            is_cte_ref: true,
            unnest_from: None,
            from_source: None,
            items: vec![SelectItem::Column(SelectColumn {
                table: None,
                name: "room_id".into(),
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
        })),
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::Matched,
            condition: None,
            action: MergeAction::DoNothing,
        }],
        returning: vec![],
        tag: None,
    };
    assert!(compile_coverage_probe(&QueryAst::Merge(Box::new(merge_sel_cte)), &schema).is_ok());
}

#[test]
fn probe_deduplicates_repeated_binds_and_isolates_distinct_types() {
    let schema = dorm_schema();
    let mut sel = base_select("room");
    sel.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(None, "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(4),
                pg_type: PgType::Int4,
            }),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(None, "notes")),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Text("loft".into()),
                    pg_type: PgType::Text,
                }),
            }),
            op: BinOp::Or,
            right: Box::new(Expr::IsNotNull(Box::new(col(None, "notes")))),
        }),
    });

    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(sel)), &schema).unwrap();
    let pq = probe.probe_query.as_ref().unwrap();
    let placeholder_refs = pq.sql.matches('$').count();
    assert_eq!(placeholder_refs, 16);
    assert_eq!(pq.params.len(), 2);
    assert_eq!(pq.params, vec![Value::Int4(4), Value::Text("loft".into())]);
    assert_eq!(pq.param_types, vec![PgType::Int4, PgType::Text]);

    let mut typed_sel = base_select("room");
    let cmp_param = |col_name: &str, value: Value, pg_type: PgType| Expr::Binary {
        left: Box::new(col(None, col_name)),
        op: BinOp::Eq,
        right: Box::new(Expr::Param { value, pg_type }),
    };
    typed_sel.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(cmp_param("capacity", Value::Int4(1), PgType::Int4)),
            op: BinOp::And,
            right: Box::new(cmp_param("capacity", Value::Int8(1), PgType::Int8)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(cmp_param(
                "notes",
                Value::Text("english".into()),
                PgType::Text,
            )),
            op: BinOp::And,
            right: Box::new(cmp_param(
                "notes",
                Value::Text("english".into()),
                PgType::Regconfig,
            )),
        }),
    });
    let typed_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(typed_sel)), &schema).unwrap();
    let tpq = typed_probe.probe_query.as_ref().unwrap();
    assert_eq!(tpq.params.len(), 4);
    assert_eq!(
        tpq.param_types,
        vec![PgType::Int4, PgType::Int8, PgType::Text, PgType::Regconfig]
    );
    assert!(tpq.sql.matches('$').count() > tpq.params.len());

    let mut dup_sel = base_select("room");
    dup_sel.filter = Some(Expr::Binary {
        left: Box::new(cmp_param("capacity", Value::Int4(4), PgType::Int4)),
        op: BinOp::And,
        right: Box::new(cmp_param("capacity", Value::Int4(4), PgType::Int4)),
    });
    let prod_q = compile_select(&dup_sel);
    assert_eq!(prod_q.params.len(), 2);
    assert!(prod_q.sql.contains("$1") && prod_q.sql.contains("$2"));
}
