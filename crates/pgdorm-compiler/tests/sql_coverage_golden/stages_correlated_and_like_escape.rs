//! Correlated subquery and LIKE/ESCAPE probe edge-case tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteDef, DeleteStmt, Expr, GroupByItem, InsertStmt, InsertValue,
    JoinClause, JoinCondition, JoinKind, MergeAction, MergeClause, MergeMatchKind, MergeSource,
    MergeStmt, OnConflict, OnConflictAction, QueryAst, ReturningItem, SelectColumn, SelectItem,
    SetOpKind, SetOpStmt, UpdateStmt, UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
