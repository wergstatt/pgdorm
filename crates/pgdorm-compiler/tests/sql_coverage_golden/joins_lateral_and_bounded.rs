//! Correlated/LATERAL probe staging and bounded lateral soundness tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, BinOp, CteCycle, CteDef, Expr,
    GroupByItem, JoinClause, JoinCondition, JoinKind, QueryAst, SelectColumn, SelectItem,
    SelectStmt, SetOpKind, SetOpStmt, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
