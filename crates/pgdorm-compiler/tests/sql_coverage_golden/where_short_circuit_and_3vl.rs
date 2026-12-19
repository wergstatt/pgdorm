//! WHERE short-circuiting and 3VL nullability gating tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, GroupByItem, JoinClause, JoinCondition, JoinKind, OrderBy,
    ProbeTiming, QueryAst, SelectItem, SqlBranchKind,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
    assert_golden_snapshot!("where_compound_short_circuit", q.sql);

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
