use pgdorm_compiler::{
    compile_explain, compile_explain_opts, compile_select, compile_set_op, compile_with_ctes,
    validate_func_name, BinOp, CteCycle, CteDef, CteMaterialized, CteSearch, Expr, FrameBound,
    FrameUnits, GroupByItem, JoinClause, JoinCondition, JoinKind, LockMode, OrderBy, QueryAst,
    RowLock, RowLockWait, SearchOrder, SelectColumn, SelectItem, SelectStmt, SetOpKind, SetOpStmt,
    WindowFrame, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_string),
        name: name.to_string(),
    }
}

fn base_select(table: &str) -> SelectStmt {
    SelectStmt {
        schema: Some("dorm".into()),
        table: table.into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: format!("{table}_id"),
            }),
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: "name".into(),
            }),
        ],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

#[test]
fn golden_select_joins_predicates_and_row_locks() {
    let sub = base_select("booking");
    let mut stmt = base_select("guest");
    stmt.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "room".into(),
        alias: None,
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    stmt.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("dorm".into()),
        table: "region".into(),
        alias: Some("parent".into()),
        condition: JoinCondition::On(vec![(
            "guest".into(),
            "region_id".into(),
            "parent".into(),
            "region_id".into(),
        )]),
        extra_filter: Some(Expr::IsNotNull(Box::new(col(Some("parent"), "code")))),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::EqAny {
            expr: Box::new(col(Some("guest"), "guest_id")),
            elem_type: PgType::Int8,
            values: vec![Value::Int8(1), Value::Int8(2)],
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::NeAll {
                expr: Box::new(col(Some("guest"), "country")),
                elem_type: PgType::Text,
                values: vec![Value::Text("XX".into())],
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(Expr::Between {
                    expr: Box::new(col(Some("guest"), "peanut_points")),
                    low: Box::new(Expr::Param {
                        value: Value::Int8(10),
                        pg_type: PgType::Int8,
                    }),
                    high: Box::new(Expr::Param {
                        value: Value::Int8(500),
                        pg_type: PgType::Int8,
                    }),
                    negated: false,
                }),
                op: BinOp::And,
                right: Box::new(Expr::Exists {
                    subquery: Box::new(sub),
                    negated: false,
                }),
            }),
        }),
    });
    stmt.order_by.push(OrderBy {
        table: Some("guest".into()),
        column: "guest_id".into(),
        descending: true,
        nulls_first: false,
        nulls_last: true,
        expr: None,
    });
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

fn fn_name(s: &str) -> pgdorm_compiler::FuncName {
    match pgdorm_compiler::FuncName::parse(s) {
        Ok(n) => n,
        Err(e) => panic!("invalid test func name {s:?}: {e}"),
    }
}

#[test]
fn golden_select_rollup_windows() {
    let win = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: fn_name("LAG"),
        args: vec![col(Some("charge"), "amount")],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: Some(WindowSpec {
            partition_by: vec![col(Some("charge"), "booking_id")],
            order_by: vec![OrderBy {
                table: Some("charge".into()),
                column: "charge_id".into(),
                descending: false,
                nulls_first: false,
                nulls_last: false,
                expr: None,
            }],
            frame: Some(WindowFrame {
                units: FrameUnits::Rows,
                start: FrameBound::UnboundedPreceding,
                end: Some(FrameBound::CurrentRow),
            }),
        }),
    }));
    let filtered_sum = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: fn_name("SUM"),
        args: vec![col(Some("charge"), "amount")],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: Some(Box::new(Expr::IsBool {
            expr: Box::new(col(Some("charge"), "paid")),
            expected: true,
            negated: false,
        })),
        over: None,
    }));

    let stmt = SelectStmt {
        schema: None,
        table: "charge".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("charge".into()),
                name: "booking_id".into(),
            }),
            SelectItem::Expr {
                expr: filtered_sum,
                alias: Some("paid_sum".into()),
            },
            SelectItem::Expr {
                expr: win,
                alias: Some("prev_amt".into()),
            },
        ],
        joins: vec![],
        filter: None,
        group_by: vec![GroupByItem::Rollup(vec![col(Some("charge"), "booking_id")])],
        having: Some(Expr::Binary {
            left: Box::new(Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
                name: fn_name("COUNT"),
                args: vec![Expr::Star],
                distinct: false,
                order_by: vec![],
                within_group: vec![],
                filter: None,
                over: None,
            }))),
            op: BinOp::Ge,
            right: Box::new(Expr::Param {
                value: Value::Int8(1),
                pg_type: PgType::Int8,
            }),
        }),
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };

    let compiled = compile_select(&stmt);
    assert!(!compiled.requires_pg19);
    insta::assert_snapshot!("select_rollup_windows", compiled.sql);
}

#[test]
fn golden_set_op_recursive_cte_lateral_nested_and_explain() {
    let s1 = base_select("region");
    let s2 = base_select("region");
    let set_op = SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(s1.clone())),
        right: QueryAst::Select(Box::new(s2)),
        order_by: vec![OrderBy {
            table: None,
            column: "name".into(),
            descending: false,
            nulls_first: false,
            nulls_last: false,
            expr: None,
        }],
        limit: Some(10),
        tag: Some("graph.union".into()),
    };
    let c_set = compile_set_op(&set_op);
    insta::assert_snapshot!("set_op_union_all", c_set.sql);

    let with_stmt = WithStmt {
        ctes: vec![CteDef {
            name: "tree".into(),
            columns: vec!["region_id".into(), "name".into()],
            recursive: true,
            materialized: Some(CteMaterialized::NotMaterialized),
            base: QueryAst::Select(Box::new(s1.clone())),
            recursive_step: Some((true, QueryAst::Select(Box::new(s1.clone())))),
            search: Some(CteSearch {
                order: SearchOrder::Depth,
                by_columns: vec!["region_id".into()],
                set_column: "ord_col".into(),
            }),
            cycle: Some(CteCycle {
                columns: vec!["region_id".into()],
                set_column: "is_cycle".into(),
                using_column: "path".into(),
            }),
        }],
        main: QueryAst::Select(Box::new(SelectStmt {
            is_cte_ref: true,
            unnest_from: None,
            from_source: None,
            table: "tree".into(),
            schema: None,
            ..s1
        })),
        tag: None,
    };
    let c_with = compile_with_ctes(&with_stmt);
    insta::assert_snapshot!("recursive_cte_search_and_cycle", c_with.sql);

    let explained = compile_explain(&c_set, true, true);
    insta::assert_snapshot!("explain_analyze_buffers", explained.sql);
    assert!(!explained.is_safe_to_cache_prepared);

    let explained_gp = compile_explain_opts(&c_set, false, false, true);
    assert!(explained_gp
        .sql
        .starts_with("EXPLAIN (FORMAT JSON, GENERIC_PLAN)\n"));
    assert!(explained_gp.params.is_empty());
    assert!(explained_gp.param_types.is_empty());

    assert!(validate_func_name("pg_catalog.now").is_ok());
    assert!(validate_func_name("a.b.c").is_err());
    assert!(validate_func_name("1bad").is_err());
    assert!(validate_func_name("").is_err());
}

#[test]
fn compiles_jsonb_custom_ops_and_custom_casts() -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_compiler::{compile_ddl_expr, CompileError};

    let l2 = BinOp::custom("<->")?;
    let cos = BinOp::custom("<=>")?;
    assert_eq!(l2.as_sql(), "<->");
    assert_eq!(cos.as_sql(), "<=>");
    assert_eq!(l2.precedence(), 6);
    for bad in ["", "--", "/*", "*/", "+-", "=; DROP TABLE x", "AND", " = "] {
        assert!(matches!(
            BinOp::custom(bad),
            Err(CompileError::InvalidOperator { .. })
        ));
    }

    let col = |name: &str| Expr::Column {
        table: None,
        name: name.into(),
    };
    let txt = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let txt_arr = |s: &str| Expr::Param {
        value: Value::Array(PgType::Text, vec![Value::Text(s.into())]),
        pg_type: PgType::Array(Box::new(PgType::Text)),
    };
    let bin = |l: Expr, op: BinOp, r: Expr| Expr::Binary {
        left: Box::new(l),
        op,
        right: Box::new(r),
    };

    let json_chain = bin(
        bin(
            bin(col("meta"), BinOp::JsonGet, txt("address")),
            BinOp::JsonGetText,
            txt("city"),
        ),
        BinOp::Eq,
        txt("Berlin"),
    );
    let has_keys = bin(
        bin(col("meta"), BinOp::JsonHasKey, txt("tier")),
        BinOp::And,
        bin(
            bin(col("meta"), BinOp::JsonHasAnyKey, txt_arr("a")),
            BinOp::And,
            bin(col("meta"), BinOp::JsonHasAllKeys, txt_arr("b")),
        ),
    );
    let dist_expr = bin(
        col("embedding"),
        l2,
        Expr::Cast {
            expr: Box::new(txt("[0.1,0.2]")),
            pg_type: PgType::Custom("vector(8)".into()),
        },
    );
    let geo_cast = Expr::Cast {
        expr: Box::new(col("area_wkt")),
        pg_type: PgType::Custom("geometry(Polygon, 4326)".into()),
    };
    assert_eq!(
        compile_ddl_expr(&geo_cast)?,
        "cast(area_wkt AS geometry(Polygon, 4326))"
    );
    assert_eq!(compile_ddl_expr(&bin(col("a"), cos, col("b")))?, "a <=> b");

    let sel = SelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        items: vec![
            SelectItem::Expr {
                expr: dist_expr.clone(),
                alias: Some("dist".into()),
            },
            SelectItem::Expr {
                expr: geo_cast,
                alias: Some("geom".into()),
            },
        ],
        filter: Some(bin(json_chain, BinOp::And, has_keys)),
        order_by: vec![OrderBy {
            table: None,
            column: String::new(),
            descending: false,
            nulls_first: false,
            nulls_last: false,
            expr: Some(dist_expr),
        }],
        limit: Some(5),
        ..base_select("room")
    };
    let compiled = compile_select(&sel);
    insta::assert_snapshot!("select_jsonb_custom_ops_and_casts", compiled.sql);
    Ok(())
}

#[test]
fn compiles_from_function_source_and_collects_referenced_functions(
) -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_compiler::{query_referenced_functions, FromSource, FuncExpr, FuncName};

    let from_fn_stmt = SelectStmt {
        schema: None,
        table: String::new(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: Some(FromSource::Function {
            func: FuncExpr {
                name: FuncName::parse("generate_series")?,
                args: vec![
                    Expr::Param {
                        value: Value::Int4(1),
                        pg_type: PgType::Int4,
                    },
                    Expr::Param {
                        value: Value::Int4(5),
                        pg_type: PgType::Int4,
                    },
                ],
                distinct: false,
                order_by: vec![],
                within_group: vec![],
                filter: None,
                over: None,
            },
            alias: "g".into(),
        }),
        items: vec![SelectItem::Column(SelectColumn {
            table: None,
            name: "g".into(),
        })],
        joins: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Column {
                table: None,
                name: "g".into(),
            }),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(2),
                pg_type: PgType::Int4,
            }),
        }),
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };
    let compiled_fn = compile_select(&from_fn_stmt);
    insta::assert_snapshot!("select_from_function_source", compiled_fn.sql);
    assert_eq!(
        query_referenced_functions(&QueryAst::Select(Box::new(from_fn_stmt))),
        vec!["generate_series"]
    );
    Ok(())
}

#[test]
fn golden_window_frame_value_offsets() -> Result<(), Box<dyn std::error::Error>> {
    let win_col = |func_name: &str, order_col: &str, part: Vec<Expr>, frame: WindowFrame| {
        Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
            name: fn_name(func_name),
            args: vec![col(Some("door_event"), "weight")],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: Some(WindowSpec {
                partition_by: part,
                order_by: vec![OrderBy {
                    table: Some("door_event".into()),
                    column: order_col.into(),
                    descending: false,
                    nulls_first: false,
                    nulls_last: false,
                    expr: None,
                }],
                frame: Some(frame),
            }),
        }))
    };
    let interval_sum = win_col(
        "sum",
        "recorded_at",
        vec![col(Some("door_event"), "room_id")],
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
    let stmt = SelectStmt {
        schema: Some("dorm".into()),
        table: "door_event".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Expr {
                expr: interval_sum,
                alias: Some("rolling_7d".into()),
            },
            SelectItem::Expr {
                expr: numeric_avg,
                alias: Some("band_avg".into()),
            },
        ],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: Some("analytics.window_range".into()),
    };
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
