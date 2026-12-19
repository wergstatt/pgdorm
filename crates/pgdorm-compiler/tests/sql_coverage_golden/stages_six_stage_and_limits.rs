//! Six-stage SELECT pipelines and INCLUDE/ASOF/KNN/DISTINCT offset tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteDef, Expr, ExprOrigin, FuncExpr, FuncName, GroupByItem,
    JoinClause, JoinCondition, JoinKind, JoinOrigin, MergeAction, MergeClause, MergeMatchKind,
    MergeSource, MergeStmt, OrderBy, QueryAst, SelectColumn, SelectItem, SelectStmt, SetOpKind,
    SetOpStmt, SqlBranchKind, WindowSpec, WithStmt,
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
