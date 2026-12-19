//! RLS policy subquery metadata extraction tests.

use pgdorm_compiler::{
    collect_policy_subqueries, BinOp, CteDef, Expr, FuncExpr, FuncName, GroupByItem, JoinClause,
    JoinCondition, JoinKind, OrderBy, PolicySubqueryRef, QueryAst, SelectColumn, SelectItem,
    SetOpKind, SetOpStmt, UnnestTable, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{call, col, empty_select, int8, text};

#[test]
fn collects_policy_subquery_metadata_for_correlated_joined_and_nested_queries() {
    assert!(collect_policy_subqueries(&col("page", "page_id")).is_empty());

    let mut joined = empty_select(Some("wiki"), "page_share");
    joined.table_alias = Some("ps".to_owned());
    joined.joins = vec![JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: "team_member".to_owned(),
        alias: None,
        condition: JoinCondition::Using(vec!["team_id".to_owned()]),
        extra_filter: Some(Expr::Binary {
            left: Box::new(col("team_member", "active")),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Bool(true),
                pg_type: PgType::Bool,
            }),
        }),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    }];
    joined.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("ps", "page_id")),
            op: BinOp::Eq,
            right: Box::new(col("page", "page_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col("team_member", "member_id")),
            op: BinOp::Eq,
            right: Box::new(int8(7)),
        }),
    });

    let subs = collect_policy_subqueries(&Expr::Exists {
        subquery: Box::new(joined),
        negated: false,
    });
    assert_eq!(
        subs,
        vec![
            PolicySubqueryRef {
                schema: Some("wiki".to_owned()),
                table: "page_share".to_owned(),
                filtered_cols: vec!["page_id".to_owned(), "team_id".to_owned()],
                is_correlated: true,
            },
            PolicySubqueryRef {
                schema: Some("wiki".to_owned()),
                table: "team_member".to_owned(),
                filtered_cols: vec![
                    "member_id".to_owned(),
                    "team_id".to_owned(),
                    "active".to_owned(),
                ],
                is_correlated: true,
            },
        ]
    );

    // Uncorrelated subquery with ON join, GROUP BY, ORDER BY, lateral SetOp + With
    let mut uncorr = empty_select(Some("core"), "flag");
    uncorr.unnest_from = None;
    uncorr.items = vec![
        SelectItem::Distinct(vec![col("flag", "flag_id")]),
        SelectItem::Column(SelectColumn {
            table: Some("flag".to_owned()),
            name: "flag_id".to_owned(),
        }),
        SelectItem::Expr {
            expr: call("coalesce", vec![col("flag", "code"), text("x")]),
            alias: Some("c".to_owned()),
        },
    ];
    uncorr.filter = Some(Expr::Between {
        expr: Box::new(Expr::Column {
            table: None,
            name: "flag_id".to_owned(),
        }),
        low: Box::new(int8(1)),
        high: Box::new(int8(10)),
        negated: false,
    });
    uncorr.group_by = vec![
        GroupByItem::Expr(col("flag", "flag_id")),
        GroupByItem::Rollup(vec![col("flag", "code")]),
        GroupByItem::GroupingSets(vec![vec![col("flag", "code")]]),
    ];
    uncorr.having = Some(Expr::IsNotNull(Box::new(col("flag", "code"))));
    uncorr.order_by = vec![OrderBy {
        table: Some("flag".to_owned()),
        column: "flag_id".to_owned(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: None,
    }];
    let mut lat_left = empty_select(Some("core"), "audit_a");
    lat_left.filter = Some(Expr::IsNotNull(Box::new(col("audit_a", "id"))));
    let lat_right = empty_select(Some("core"), "audit_b");
    let cte_main = empty_select(Some("core"), "audit_c");
    uncorr.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: "lat".to_owned(),
        alias: Some("lat".to_owned()),
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col("flag", "flag_id")),
            op: BinOp::Eq,
            right: Box::new(col("lat", "id")),
        }),
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "c".to_owned(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::SetOp(Box::new(SetOpStmt {
                    op: SetOpKind::UnionAll,
                    left: QueryAst::Select(Box::new(lat_left)),
                    right: QueryAst::Select(Box::new(lat_right)),
                    order_by: vec![],
                    limit: None,
                    tag: None,
                })),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(cte_main)),
            tag: None,
        })))),
        unnest: None,
        origin: None,
    });
    uncorr.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: None,
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: Some(UnnestTable {
            alias: "u".to_owned(),
            columns: vec!["x".to_owned()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)]],
        }),
        origin: None,
    });

    let uncorr_subs = collect_policy_subqueries(&Expr::Case {
        whens: vec![(
            Expr::Not(Box::new(Expr::Exists {
                subquery: Box::new(uncorr),
                negated: false,
            })),
            Expr::Param {
                value: Value::Bool(false),
                pg_type: PgType::Bool,
            },
        )],
        else_expr: Some(Box::new(Expr::Param {
            value: Value::Bool(true),
            pg_type: PgType::Bool,
        })),
    });
    assert_eq!(uncorr_subs.len(), 4);
    assert_eq!(uncorr_subs[0].table, "flag");
    assert!(!uncorr_subs[0].is_correlated);
    assert_eq!(uncorr_subs[1].table, "audit_a");
    assert_eq!(uncorr_subs[2].table, "audit_b");
    assert_eq!(uncorr_subs[3].table, "audit_c");

    // Exercise remaining expression wrappers & ON join pairs in subquery collection
    let mut sub_on = empty_select(Some("wiki"), "page_share");
    sub_on.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("wiki".to_owned()),
        table: "member".to_owned(),
        alias: Some("m".to_owned()),
        condition: JoinCondition::On(vec![(
            "page_share".to_owned(),
            "member_id".to_owned(),
            "m".to_owned(),
            "member_id".to_owned(),
        )]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    let win_func = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("count").unwrap(),
        args: vec![col("wiki.page_share", "page_id")],
        distinct: false,
        order_by: vec![OrderBy {
            table: Some("m".to_owned()),
            column: "member_id".to_owned(),
            descending: false,
            nulls_first: false,
            nulls_last: false,
            expr: Some(col("m", "email")),
        }],
        within_group: vec![OrderBy {
            table: None,
            column: String::new(),
            descending: false,
            nulls_first: false,
            nulls_last: false,
            expr: Some(col("m", "role")),
        }],
        filter: Some(Box::new(Expr::InList {
            expr: Box::new(col("m", "status")),
            list: vec![text("ok")],
            negated: false,
        })),
        over: Some(WindowSpec {
            partition_by: vec![col("m", "tenant_id")],
            order_by: vec![OrderBy {
                table: Some("m".to_owned()),
                column: "created_at".to_owned(),
                descending: true,
                nulls_first: false,
                nulls_last: false,
                expr: None,
            }],
            frame: None,
        }),
    }));
    sub_on.filter = Some(Expr::Binary {
        left: Box::new(Expr::Case {
            whens: vec![(
                Expr::IsNull(Box::new(col("m", "deleted_at"))),
                Expr::Tuple(vec![col("page_share", "kind"), win_func]),
            )],
            else_expr: Some(Box::new(Expr::Null)),
        }),
        op: BinOp::IsNotDistinctFrom,
        right: Box::new(Expr::Null),
    });

    let wrapped = Expr::InSubquery {
        expr: Box::new(Expr::Tuple(vec![
            Expr::Between {
                expr: Box::new(col("page", "page_id")),
                low: Box::new(int8(1)),
                high: Box::new(Expr::ScalarSubquery(Box::new(empty_select(
                    Some("wiki"),
                    "quota",
                )))),
                negated: false,
            },
            Expr::InList {
                expr: Box::new(col("page", "slug")),
                list: vec![call(
                    "coalesce",
                    vec![Expr::ScalarSubquery(Box::new(empty_select(
                        Some("wiki"),
                        "fallback",
                    )))],
                )],
                negated: false,
            },
        ])),
        subquery: Box::new(sub_on),
        negated: false,
    };
    let wrapped_subs = collect_policy_subqueries(&wrapped);
    assert_eq!(wrapped_subs.len(), 4);
    assert_eq!(wrapped_subs[0].table, "quota");
    assert_eq!(wrapped_subs[1].table, "fallback");
    assert_eq!(wrapped_subs[2].table, "page_share");
    assert!(wrapped_subs[2]
        .filtered_cols
        .contains(&"page_id".to_owned()));
    assert!(wrapped_subs[2]
        .filtered_cols
        .contains(&"member_id".to_owned()));
    assert_eq!(wrapped_subs[3].table, "member");
    assert!(wrapped_subs[3]
        .filtered_cols
        .contains(&"tenant_id".to_owned()));
}
