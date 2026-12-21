mod common;

use common::{
    base_select as mk_select, bin, col, cte_def, func_expr, join_table, order_col, p_i32, p_i64,
    p_text, qcol, select_col, ucol,
};
use pgdorm_compiler::{
    compile_ddl_expr, compile_explain, compile_explain_opts, compile_select, compile_set_op,
    compile_with_ctes, query_referenced_functions, validate_func_name, BinOp, CompileError,
    CteCycle, CteMaterialized, CteSearch, Expr, FrameBound, FrameUnits, FromSource, GroupByItem,
    JoinCondition, JoinKind, LockMode, OrderBy, QueryAst, RowLock, RowLockWait, SearchOrder,
    SelectItem, SelectStmt, SetOpKind, SetOpStmt, WindowFrame, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

fn dorm_select(table: &str) -> SelectStmt {
    let id_col = format!("{table}_id");
    mk_select(Some("dorm"), table, &[&id_col, "name"])
}

#[test]
fn golden_select_joins_predicates_and_row_locks() {
    let sub = dorm_select("booking");
    let mut stmt = dorm_select("guest");
    stmt.joins.push(join_table(
        JoinKind::Inner,
        Some("dorm"),
        "room",
        None,
        JoinCondition::Using(vec!["room_id".into()]),
    ));
    let mut reg_join = join_table(
        JoinKind::Left,
        Some("dorm"),
        "region",
        Some("parent"),
        JoinCondition::On(vec![(
            "guest".into(),
            "region_id".into(),
            "parent".into(),
            "region_id".into(),
        )]),
    );
    reg_join.extra_filter = Some(Expr::IsNotNull(Box::new(qcol("parent", "code"))));
    stmt.joins.push(reg_join);
    stmt.filter = Some(bin(
        Expr::EqAny {
            expr: Box::new(qcol("guest", "guest_id")),
            elem_type: PgType::Int8,
            values: vec![Value::Int8(1), Value::Int8(2)],
        },
        BinOp::And,
        bin(
            Expr::NeAll {
                expr: Box::new(qcol("guest", "country")),
                elem_type: PgType::Text,
                values: vec![Value::Text("XX".into())],
            },
            BinOp::And,
            bin(
                Expr::Between {
                    expr: Box::new(qcol("guest", "peanut_points")),
                    low: Box::new(p_i64(10)),
                    high: Box::new(p_i64(500)),
                    negated: false,
                },
                BinOp::And,
                Expr::Exists {
                    subquery: Box::new(sub),
                    negated: false,
                },
            ),
        ),
    ));
    let mut ord = order_col(Some("guest"), "guest_id", true);
    ord.nulls_last = true;
    stmt.order_by.push(ord);
    stmt.limit = Some(25);
    stmt.for_lock = Some(RowLock {
        mode: LockMode::ForUpdate,
        of_tables: vec!["guest".into()],
        wait: RowLockWait::SkipLocked,
    });
    stmt.tag = Some("dorm.list_guests".into());

    let compiled = compile_select(&stmt);
    insta::assert_snapshot!("select_joins_predicates_and_row_locks", compiled.sql);
    assert!(compiled.is_safe_to_cache_prepared);
    assert!(!compiled.requires_pg19);
    assert_eq!(compiled.param_types.len(), 5);
}

#[test]
fn golden_select_rollup_windows() {
    let mut lag = func_expr("LAG", vec![qcol("charge", "amount")]);
    lag.over = Some(WindowSpec {
        partition_by: vec![qcol("charge", "booking_id")],
        order_by: vec![order_col(Some("charge"), "charge_id", false)],
        frame: Some(WindowFrame {
            units: FrameUnits::Rows,
            start: FrameBound::UnboundedPreceding,
            end: Some(FrameBound::CurrentRow),
        }),
    });
    let mut filtered_sum = func_expr("SUM", vec![qcol("charge", "amount")]);
    filtered_sum.filter = Some(Box::new(Expr::IsBool {
        expr: Box::new(qcol("charge", "paid")),
        expected: true,
        negated: false,
    }));

    let mut stmt = mk_select(None, "charge", &[]);
    stmt.items = vec![
        select_col(Some("charge"), "booking_id"),
        SelectItem::Expr {
            expr: Expr::Func(Box::new(filtered_sum)),
            alias: Some("paid_sum".into()),
        },
        SelectItem::Expr {
            expr: Expr::Func(Box::new(lag)),
            alias: Some("prev_amt".into()),
        },
    ];
    stmt.group_by = vec![GroupByItem::Rollup(vec![qcol("charge", "booking_id")])];
    stmt.having = Some(bin(
        Expr::Func(Box::new(func_expr("COUNT", vec![Expr::Star]))),
        BinOp::Ge,
        p_i64(1),
    ));

    let compiled = compile_select(&stmt);
    assert!(!compiled.requires_pg19);
    insta::assert_snapshot!("select_rollup_windows", compiled.sql);
}

#[test]
fn golden_set_op_recursive_cte_lateral_nested_and_explain() {
    let s1 = dorm_select("region");
    let set_op = SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(s1.clone())),
        right: QueryAst::Select(Box::new(dorm_select("region"))),
        order_by: vec![order_col(None, "name", false)],
        limit: Some(10),
        tag: Some("graph.union".into()),
    };
    let c_set = compile_set_op(&set_op);
    insta::assert_snapshot!("set_op_union_all", c_set.sql);

    let mut tree_cte = cte_def("tree", QueryAst::Select(Box::new(s1.clone())));
    tree_cte.columns = vec!["region_id".into(), "name".into()];
    tree_cte.recursive = true;
    tree_cte.materialized = Some(CteMaterialized::NotMaterialized);
    tree_cte.recursive_step = Some((true, QueryAst::Select(Box::new(s1.clone()))));
    tree_cte.search = Some(CteSearch {
        order: SearchOrder::Depth,
        by_columns: vec!["region_id".into()],
        set_column: "ord_col".into(),
    });
    tree_cte.cycle = Some(CteCycle {
        columns: vec!["region_id".into()],
        set_column: "is_cycle".into(),
        using_column: "path".into(),
    });
    let with_stmt = WithStmt {
        ctes: vec![tree_cte],
        main: QueryAst::Select(Box::new(SelectStmt {
            is_cte_ref: true,
            table: "tree".into(),
            schema: None,
            ..s1
        })),
        tag: None,
    };
    insta::assert_snapshot!(
        "recursive_cte_search_and_cycle",
        compile_with_ctes(&with_stmt).sql
    );

    let explained = compile_explain(&c_set, true, true);
    insta::assert_snapshot!("explain_analyze_buffers", explained.sql);
    assert!(!explained.is_safe_to_cache_prepared);

    let explained_gp = compile_explain_opts(&c_set, false, false, true);
    assert!(explained_gp
        .sql
        .starts_with("EXPLAIN (FORMAT JSON, GENERIC_PLAN)\n"));
    assert!(explained_gp.params.is_empty() && explained_gp.param_types.is_empty());

    assert!(validate_func_name("pg_catalog.now").is_ok());
    for bad in ["a.b.c", "1bad", ""] {
        assert!(validate_func_name(bad).is_err());
    }
}

#[test]
fn compiles_jsonb_custom_ops_and_custom_casts() -> Result<(), Box<dyn std::error::Error>> {
    let l2 = BinOp::custom("<->")?;
    let cos = BinOp::custom("<=>")?;
    assert_eq!(
        (l2.as_sql(), cos.as_sql(), l2.precedence()),
        ("<->", "<=>", 6)
    );
    for bad in ["", "--", "/*", "*/", "+-", "=; DROP TABLE x", "AND", " = "] {
        assert!(matches!(
            BinOp::custom(bad),
            Err(CompileError::InvalidOperator { .. })
        ));
    }

    let txt_arr = |s: &str| Expr::Param {
        value: Value::Array(PgType::Text, vec![Value::Text(s.into())]),
        pg_type: PgType::Array(Box::new(PgType::Text)),
    };
    let json_chain = bin(
        bin(
            bin(ucol("meta"), BinOp::JsonGet, p_text("address")),
            BinOp::JsonGetText,
            p_text("city"),
        ),
        BinOp::Eq,
        p_text("Berlin"),
    );
    let has_keys = bin(
        bin(ucol("meta"), BinOp::JsonHasKey, p_text("tier")),
        BinOp::And,
        bin(
            bin(ucol("meta"), BinOp::JsonHasAnyKey, txt_arr("a")),
            BinOp::And,
            bin(ucol("meta"), BinOp::JsonHasAllKeys, txt_arr("b")),
        ),
    );
    let dist_expr = bin(
        ucol("embedding"),
        l2,
        Expr::Cast {
            expr: Box::new(p_text("[0.1,0.2]")),
            pg_type: PgType::Custom("vector(8)".into()),
        },
    );
    let geo_cast = Expr::Cast {
        expr: Box::new(ucol("area_wkt")),
        pg_type: PgType::Custom("geometry(Polygon, 4326)".into()),
    };
    assert_eq!(
        compile_ddl_expr(&geo_cast)?,
        "cast(area_wkt AS geometry(Polygon, 4326))"
    );
    assert_eq!(
        compile_ddl_expr(&bin(ucol("a"), cos, ucol("b")))?,
        "a <=> b"
    );

    let mut sel = dorm_select("room");
    sel.items = vec![
        SelectItem::Expr {
            expr: dist_expr.clone(),
            alias: Some("dist".into()),
        },
        SelectItem::Expr {
            expr: geo_cast,
            alias: Some("geom".into()),
        },
    ];
    sel.filter = Some(bin(json_chain, BinOp::And, has_keys));
    sel.order_by = vec![OrderBy {
        expr: Some(dist_expr),
        ..order_col(None, "", false)
    }];
    sel.limit = Some(5);
    insta::assert_snapshot!(
        "select_jsonb_custom_ops_and_casts",
        compile_select(&sel).sql
    );
    Ok(())
}

#[test]
fn compiles_from_function_source_and_collects_referenced_functions() {
    let mut stmt = mk_select(None, "", &[]);
    stmt.from_source = Some(FromSource::Function {
        func: func_expr("generate_series", vec![p_i32(1), p_i32(5)]),
        alias: "g".into(),
    });
    stmt.items = vec![select_col(None, "g")];
    stmt.filter = Some(bin(ucol("g"), BinOp::Gt, p_i32(2)));
    insta::assert_snapshot!("select_from_function_source", compile_select(&stmt).sql);
    assert_eq!(
        query_referenced_functions(&QueryAst::Select(Box::new(stmt))),
        vec!["generate_series"]
    );
}

#[test]
fn golden_window_frame_value_offsets() -> Result<(), Box<dyn std::error::Error>> {
    let win_col = |name: &str, ord: &str, part: Vec<Expr>, frame: WindowFrame| {
        let mut fe = func_expr(name, vec![col(Some("door_event"), "weight")]);
        fe.over = Some(WindowSpec {
            partition_by: part,
            order_by: vec![order_col(Some("door_event"), ord, false)],
            frame: Some(frame),
        });
        Expr::Func(Box::new(fe))
    };
    let interval_sum = win_col(
        "sum",
        "recorded_at",
        vec![qcol("door_event", "room_id")],
        WindowFrame {
            units: FrameUnits::Range,
            start: FrameBound::PrecedingValue(
                Value::Interval {
                    micros: 0,
                    days: 7,
                    months: 0,
                },
                PgType::Interval,
            ),
            end: Some(FrameBound::CurrentRow),
        },
    );
    let numeric_avg = win_col(
        "avg",
        "weight",
        vec![],
        WindowFrame {
            units: FrameUnits::Range,
            start: FrameBound::PrecedingValue(
                Value::Numeric("2.50".parse()?),
                PgType::Numeric {
                    precision: None,
                    scale: None,
                },
            ),
            end: Some(FrameBound::FollowingValue(
                Value::Float8(5.0),
                PgType::Float8,
            )),
        },
    );
    let mut stmt = mk_select(Some("dorm"), "door_event", &[]);
    stmt.items = vec![
        SelectItem::Expr {
            expr: interval_sum,
            alias: Some("rolling_7d".into()),
        },
        SelectItem::Expr {
            expr: numeric_avg,
            alias: Some("band_avg".into()),
        },
    ];
    stmt.tag = Some("analytics.window_range".into());
    let compiled = compile_select(&stmt);
    assert_eq!(compiled.params.len(), 3);
    assert_eq!(
        compiled.param_types,
        vec![
            PgType::Interval,
            PgType::Numeric {
                precision: None,
                scale: None
            },
            PgType::Float8,
        ]
    );
    insta::assert_snapshot!("select_window_frame_value_offsets", compiled.sql);
    Ok(())
}
