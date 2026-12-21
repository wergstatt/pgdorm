//! Six-stage SELECT pipelines and INCLUDE/ASOF/KNN/DISTINCT offset tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, ExprOrigin, GroupByItem, JoinCondition, JoinKind,
    JoinOrigin, MergeAction, MergeMatchKind, MergeSource, OrderBy, QueryAst, SelectItem, SetOpKind,
    SetOpStmt, SqlBranchKind, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::common::{
    base_select as mk_select, bin, cte_def, func_expr, join_lateral, join_table, merge_clause,
    merge_stmt, order_col, p_bool, p_i32, p_text, qcol, select_col,
};
use crate::helpers::{base_select, dorm_schema, func};

#[test]
fn soundness_six_stage_select_distinct_qualify_and_join_on() {
    let schema = dorm_schema();

    // 1) Aggregate internals inside HAVING, QUALIFY, and complex expressions (Between, AtTimeZone, Tuple, Cast, Window).
    let mut filtered_cnt_fe = func_expr("count", vec![Expr::Star]);
    filtered_cnt_fe.filter = Some(Box::new(bin(qcol("room", "capacity"), BinOp::Gt, p_i32(2))));
    let filtered_cnt = Expr::Func(Box::new(filtered_cnt_fe));
    let sum_case = func(
        "sum",
        vec![Expr::Case {
            whens: vec![(bin(qcol("room", "capacity"), BinOp::Gt, p_i32(5)), p_i32(1))],
            else_expr: Some(Box::new(p_i32(0))),
        }],
    );
    let mut max_win = func_expr("max", vec![qcol("room", "name")]);
    max_win.over = Some(WindowSpec {
        partition_by: vec![sum_case.clone()],
        order_by: vec![OrderBy {
            expr: Some(sum_case.clone()),
            ..order_col(None, "", false)
        }],
        frame: None,
    });
    let mut agg_sel = base_select("room");
    agg_sel.items = vec![
        SelectItem::Expr {
            expr: func("coalesce", vec![sum_case.clone(), p_i32(0)]),
            alias: Some("sc".into()),
        },
        SelectItem::Expr {
            expr: Expr::Between {
                expr: Box::new(Expr::Cast {
                    expr: Box::new(sum_case),
                    pg_type: PgType::Int8,
                }),
                low: Box::new(p_i32(0)),
                high: Box::new(p_i32(100)),
                negated: false,
            },
            alias: None,
        },
        SelectItem::Expr {
            expr: Expr::Tuple(vec![Expr::AtTimeZone {
                expr: Box::new(Expr::Func(Box::new(max_win))),
                tz: Box::new(p_text("UTC")),
            }]),
            alias: None,
        },
    ];
    agg_sel.group_by = vec![GroupByItem::Expr(qcol("room", "name"))];
    agg_sel.having = Some(bin(filtered_cnt, BinOp::Gt, p_i32(0)));
    let mut ord_agg = order_col(Some("room"), "name", true);
    ord_agg.nulls_first = true;
    agg_sel.order_by = vec![ord_agg];
    agg_sel.limit = Some(2);
    let p_agg = compile_coverage_probe(&QueryAst::Select(Box::new(agg_sel)), &schema).unwrap();
    let agg_sql = &p_agg.probe_query.as_ref().unwrap().sql;
    assert!(agg_sql.contains("NULLS FIRST"));

    // 2) SELECT DISTINCT with ORDER BY (both unbounded and LIMIT 1 -> projects user items).
    let mut dist_lim = base_select("room");
    dist_lim.items = vec![
        SelectItem::Distinct(Vec::new()),
        select_col(Some("room"), "name"),
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    bin(qcol("room", "capacity"), BinOp::Gt, p_i32(3)),
                    p_text("big"),
                )],
                else_expr: Some(Box::new(p_text("small"))),
            },
            alias: Some("sz".into()),
        },
        SelectItem::Expr {
            expr: qcol("room", "room_id"),
            alias: Some("_c9".into()),
        },
    ];
    let mut ord_dl = order_col(Some("room"), "name", false);
    ord_dl.nulls_last = true;
    dist_lim.order_by = vec![ord_dl];
    dist_lim.limit = Some(1);
    let p_dl = compile_coverage_probe(&QueryAst::Select(Box::new(dist_lim)), &schema).unwrap();
    let dl_sql = &p_dl.probe_query.as_ref().unwrap().sql;
    assert!(dl_sql.contains("SELECT DISTINCT"));
    assert!(dl_sql.contains("AS _cov_u1"));
    assert!(dl_sql.contains("AS sz"));
    assert!(dl_sql.contains("AS _cov_u3"));

    // 3) ORDER BY CASE under GROUP BY + HAVING + LIMIT 1 (runs in WindowQualify without LIMIT!).
    let mut ob_grp = base_select("room");
    ob_grp.group_by = vec![GroupByItem::Expr(qcol("room", "name"))];
    ob_grp.order_by = vec![OrderBy {
        expr: Some(Expr::Case {
            whens: vec![(
                bin(func("count", vec![Expr::Star]), BinOp::Gt, p_i32(1)),
                p_i32(1),
            )],
            else_expr: Some(Box::new(p_i32(2))),
        }),
        ..order_col(None, "", false)
    }];
    ob_grp.limit = Some(1);
    let p_ob = compile_coverage_probe(&QueryAst::Select(Box::new(ob_grp)), &schema).unwrap();
    assert!(!p_ob.probe_query.as_ref().unwrap().sql.contains("LIMIT"));

    // 4) LEFT JOIN ON CASE (OnExpr AND On(pairs) + extra_filter) -> pre-join CROSS JOIN probe!
    let mut lj_on = base_select("room");
    let mut j_booking = join_table(
        JoinKind::Left,
        Some("dorm"),
        "booking",
        None,
        JoinCondition::OnExpr(bin(
            bin(
                qcol("room", "room_id"),
                BinOp::Eq,
                qcol("booking", "room_id"),
            ),
            BinOp::And,
            Expr::Case {
                whens: vec![(
                    bin(qcol("booking", "booking_id"), BinOp::Gt, p_i32(0)),
                    p_bool(true),
                )],
                else_expr: Some(Box::new(p_bool(false))),
            },
        )),
    );
    j_booking.extra_filter = Some(func(
        "coalesce",
        vec![qcol("booking", "notes"), p_text("ok")],
    ));
    let mut j_res = join_table(
        JoinKind::Left,
        Some("dorm"),
        "resident",
        Some("res"),
        JoinCondition::On(vec![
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
    );
    j_res.extra_filter = Some(bin(
        func("nullif", vec![qcol("res", "resident_id"), p_i32(0)]),
        BinOp::Gt,
        p_i32(0),
    ));
    lj_on.joins = vec![j_booking, j_res];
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

    // 1) Include with _lim CTE (`limit=`) + AsofJoin (INNER) + KnnJoin with user where.
    let corr = Expr::Annotated {
        expr: Box::new(bin(
            qcol("booking", "room_id"),
            BinOp::Eq,
            qcol("room", "room_id"),
        )),
        origin: ExprOrigin::SemiJoinCorrelation,
    };
    let mut lim_sub = base_select("booking");
    lim_sub.filter = Some(corr.clone());
    lim_sub.limit = Some(2);
    let inc_with = QueryAst::With(Box::new(WithStmt {
        ctes: vec![cte_def("_lim", QueryAst::Select(Box::new(lim_sub)))],
        main: QueryAst::Select(Box::new(base_select("_lim"))),
        tag: None,
    }));
    let mut asof_sub = base_select("booking");
    asof_sub.filter = Some(corr);
    asof_sub.limit = Some(1);
    let make_knn_w = |op: BinOp| {
        let c = Expr::Annotated {
            expr: Box::new(bin(qcol("booking", "room_id"), op, qcol("room", "room_id"))),
            origin: ExprOrigin::SemiJoinCorrelation,
        };
        let mut arm = base_select("booking");
        arm.filter = Some(bin(
            c,
            BinOp::And,
            bin(qcol("booking", "booking_id"), BinOp::Gt, p_i32(5)),
        ));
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
        join_lateral(
            JoinKind::Cross,
            "_inc_booking",
            inc_with,
            Some(JoinOrigin::Include),
        ),
        join_lateral(
            JoinKind::Inner,
            "asof_b",
            QueryAst::Select(Box::new(asof_sub)),
            Some(JoinOrigin::AsofJoin),
        ),
        join_lateral(JoinKind::Left, "knn_b", knn_w, Some(JoinOrigin::KnnJoin)),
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
        select_col(Some("room"), "room_id"),
        SelectItem::Expr {
            expr: qcol("room", "name"),
            alias: Some("n".into()),
        },
    ];
    sel_s2.filter = Some(bin(
        Expr::EqAnySlot {
            expr: Box::new(qcol("room", "room_id")),
            name: "ids".into(),
            elem_type: PgType::Int8,
        },
        BinOp::And,
        bin(
            Expr::NeAll {
                expr: Box::new(qcol("room", "capacity")),
                elem_type: PgType::Int4,
                values: vec![Value::Int4(0)],
            },
            BinOp::And,
            Expr::InList {
                expr: Box::new(qcol("room", "capacity")),
                list: vec![],
                negated: true,
            },
        ),
    ));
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
    let mut src_sel = mk_select(None, "src_cte", &[]);
    src_sel.is_cte_ref = true;
    src_sel.items = vec![select_col(None, "room_id")];
    let merge_sel_cte = merge_stmt(
        Some("dorm"),
        "room",
        MergeSource::Select(Box::new(src_sel)),
        &[("room_id", "room_id")],
        vec![merge_clause(
            MergeMatchKind::Matched,
            None,
            MergeAction::DoNothing,
        )],
    );
    assert!(compile_coverage_probe(&QueryAst::Merge(Box::new(merge_sel_cte)), &schema).is_ok());
}
