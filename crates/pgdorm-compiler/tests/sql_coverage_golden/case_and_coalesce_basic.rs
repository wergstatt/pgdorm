//! Golden CASE, COALESCE, NULLIF, aggregate FILTER, and OID0 bind tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, FuncExpr, FuncName, GroupByItem, LockMode, OrderBy,
    QueryAst, RowLock, RowLockWait, SelectItem, SqlBranchKind, WindowSpec,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
    assert_golden_snapshot!("case_coalesce_nullif_flat", sql);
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
    assert_golden_snapshot!("select_multi_stage_pipeline", staged_sql);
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
