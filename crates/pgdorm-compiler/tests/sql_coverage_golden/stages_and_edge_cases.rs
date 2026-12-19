//! Six-stage SELECT pipelines, LIKE/ESCAPE edge cases, and ASOF/KNN/INCLUDE limit tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteDef, DeleteStmt, Expr, ExprOrigin, FuncExpr, FuncName,
    GroupByItem, InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind, JoinOrigin,
    MergeAction, MergeClause, MergeMatchKind, MergeSource, MergeStmt, OnConflict, OnConflictAction,
    OrderBy, QueryAst, ReturningItem, SelectColumn, SelectItem, SelectStmt, SetOpKind, SetOpStmt,
    SqlBranchKind, UpdateStmt, UpdateValue, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
