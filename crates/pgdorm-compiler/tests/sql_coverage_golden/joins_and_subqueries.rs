//! Outer joins, correlated subqueries, and LATERAL join probe tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, BinOp, CteCycle, CteDef, Expr,
    GroupByItem, InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind, OnConflict,
    OnConflictAction, OrderBy, QueryAst, SelectColumn, SelectItem, SelectStmt, SetOpKind,
    SetOpStmt, UnnestTable, UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
    assert_golden_snapshot!("outer_joins_and_subqueries", sql);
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
