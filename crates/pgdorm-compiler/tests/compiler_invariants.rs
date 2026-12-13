#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use pgdorm_compiler::{
    compile_ddl, compile_ddl_expr, compile_lateral_jsonb, compile_merge, compile_plpgsql_expr,
    compile_raw, compile_select, compile_with_ctes, ddl_ops::PlpgsqlStmt, BinOp, CteDef, DdlStmt,
    Expr, ExtractField, FrameUnits, FuncExpr, FuncName, JoinClause, JoinCondition, JoinKind,
    LateralJsonbStmt, LockMode, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem,
    MergeSource, MergeStmt, MergeValue, OrderBy, QueryAst, SelectColumn, SelectItem, SelectStmt,
    WithStmt,
};
use pgdorm_ir::{PgRange, PgType, RangeSubType, Value};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

fn bare_select(table: &str) -> SelectStmt {
    SelectStmt {
        schema: Some("public".into()),
        table: table.into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        items: vec![SelectItem::Column(SelectColumn {
            table: None,
            name: "id".into(),
        })],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        qualify: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

#[test]
fn all_sql_enum_variants_roundtrip() {
    for f in [
        "century",
        "day",
        "decade",
        "dow",
        "doy",
        "epoch",
        "hour",
        "isodow",
        "isoyear",
        "julian",
        "microseconds",
        "millennium",
        "milliseconds",
        "minute",
        "month",
        "quarter",
        "second",
        "timezone",
        "timezone_hour",
        "timezone_minute",
        "week",
        "year",
    ] {
        let parsed: ExtractField = f.parse().unwrap();
        assert_eq!(parsed.as_sql(), f.to_ascii_uppercase());
    }
    for j in ["inner", "left", "right", "full", "cross"] {
        assert!(!JoinKind::from_key(j).unwrap().as_sql().is_empty());
    }
    for l in ["update", "no_key_update", "share", "key_share"] {
        assert!(!LockMode::from_key(l).unwrap().as_sql().is_empty());
    }
    for op in [
        "=",
        "<>",
        "IS DISTINCT FROM",
        "IS NOT DISTINCT FROM",
        "<",
        "<=",
        ">",
        ">=",
        "LIKE",
        "NOT LIKE",
        "ILIKE",
        "NOT ILIKE",
        "~",
        "~*",
        "!~",
        "!~*",
        "AND",
        "OR",
        "&&",
        "@>",
        "<@",
        "<<",
        "<<=",
        ">>",
        ">>=",
        "||",
        "->",
        "->>",
        "#>",
        "#>>",
        "?",
        "?|",
        "?&",
        "json_minus",
        "#-",
        "@?",
        "@@",
        "+",
        "-",
        "*",
        "/",
        "%",
    ] {
        assert!(!BinOp::from_key(op).unwrap().as_sql().is_empty());
    }
    assert!("not_a_field".parse::<ExtractField>().is_err());
}

#[test]
fn enum_from_key_and_shape_hash_and_tag_sanitization() {
    assert_eq!(FrameUnits::from_key("rows"), Some(FrameUnits::Rows));
    assert_eq!(FrameUnits::from_key("range"), Some(FrameUnits::Range));
    assert_eq!(FrameUnits::from_key("groups"), Some(FrameUnits::Groups));
    assert_eq!(FrameUnits::from_key("bad"), None);
    assert_eq!(JoinKind::from_key("inner"), Some(JoinKind::Inner));
    assert_eq!(JoinKind::from_key("cross"), Some(JoinKind::Cross));
    assert_eq!(JoinKind::from_key("bad"), None);
    assert_eq!(BinOp::from_key("="), Some(BinOp::Eq));
    assert_eq!(BinOp::from_key("json_minus"), Some(BinOp::JsonMinus));
    assert_eq!(BinOp::from_key("bad"), None);
    assert_eq!(LockMode::from_key("update"), Some(LockMode::ForUpdate));
    assert_eq!(LockMode::from_key("bad"), None);
    let fn_name: FuncName = "lower".parse().unwrap();
    assert_eq!(fn_name.to_string(), "lower");
    assert!("a.".parse::<FuncName>().is_err());
    assert_eq!(BinOp::Mul.precedence(), 8);

    // Distinct custom PG types and arrays must hash distinctly
    let hash_for =
        |ty: PgType| compile_raw("SELECT $1".into(), vec![Value::Null], vec![ty], true).shape_hash;
    let h1 = hash_for(PgType::Custom("citext".into()));
    let h2 = hash_for(PgType::Custom("ltree".into()));
    let h3 = hash_for(PgType::Array(Box::new(PgType::Custom("citext".into()))));
    let h4 = hash_for(PgType::Array(Box::new(PgType::Custom("ltree".into()))));
    assert_ne!(h1, h2);
    assert_ne!(h3, h4);
    assert_ne!(h1, h3);

    // Iterative tag sanitization eliminates nested comment breakouts
    let mut s = bare_select("guest");
    s.tag = Some("a**//b/*c*/\nd\0e".into());
    let compiled = compile_select(&s);
    let comment = compiled.sql.rsplit_once("/* op:").unwrap().1;
    let tag_body = comment.strip_suffix(" */").unwrap();
    assert!(!tag_body.contains("*/") && !tag_body.contains("/*") && !tag_body.contains('\n'));
}

#[test]
fn plpgsql_expr_preserves_record_refs_and_subquery_joins_and_inf_ranges() {
    let sub = SelectStmt {
        joins: vec![
            JoinClause {
                kind: JoinKind::Inner,
                schema: Some("public".into()),
                table: "room".into(),
                alias: Some("r".into()),
                condition: JoinCondition::Using(vec!["room_id".into(), "floor".into()]),
                extra_filter: None,
                lateral_subquery: None,
                unnest: None,
            },
            JoinClause {
                kind: JoinKind::Left,
                schema: Some("public".into()),
                table: "dorm".into(),
                alias: Some("d".into()),
                condition: JoinCondition::On(vec![
                    ("r".into(), "dorm_id".into(), "d".into(), "dorm_id".into()),
                    ("r".into(), "tenant".into(), "d".into(), "tenant".into()),
                ]),
                extra_filter: Some(Expr::Binary {
                    left: Box::new(col(Some("d"), "open")),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Param {
                        value: Value::Bool(true),
                        pg_type: PgType::Bool,
                    }),
                }),
                lateral_subquery: None,
                unnest: None,
            },
            JoinClause {
                kind: JoinKind::Inner,
                schema: Some("public".into()),
                table: "tier".into(),
                alias: None,
                condition: JoinCondition::OnExpr(Expr::Binary {
                    left: Box::new(col(Some("d"), "tier_id")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("tier"), "id")),
                }),
                extra_filter: Some(Expr::Binary {
                    left: Box::new(col(Some("tier"), "active")),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Param {
                        value: Value::Bool(true),
                        pg_type: PgType::Bool,
                    }),
                }),
                lateral_subquery: None,
                unnest: None,
            },
            JoinClause {
                kind: JoinKind::Cross,
                schema: Some("public".into()),
                table: "cfg".into(),
                alias: None,
                condition: JoinCondition::None,
                extra_filter: Some(Expr::Binary {
                    left: Box::new(col(Some("cfg"), "ok")),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Param {
                        value: Value::Bool(true),
                        pg_type: PgType::Bool,
                    }),
                }),
                lateral_subquery: None,
                unnest: None,
            },
        ],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("r"), "dorm_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("NEW"), "dorm_id")),
        }),
        ..bare_select("booking")
    };

    let complex_expr = Expr::Binary {
        left: Box::new(Expr::Not(Box::new(Expr::IsNull(Box::new(col(
            Some("NEW"),
            "email",
        )))))),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::IsNotNull(Box::new(col(Some("OLD"), "email")))),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(Expr::Between {
                    expr: Box::new(Expr::Extract {
                        field: ExtractField::Year,
                        source: Box::new(Expr::Cast {
                            expr: Box::new(col(Some("NEW"), "created_at")),
                            pg_type: PgType::Date,
                        }),
                    }),
                    low: Box::new(Expr::Param {
                        value: Value::Int4(2020),
                        pg_type: PgType::Int4,
                    }),
                    high: Box::new(Expr::Param {
                        value: Value::Int4(2030),
                        pg_type: PgType::Int4,
                    }),
                    negated: false,
                }),
                op: BinOp::And,
                right: Box::new(Expr::Binary {
                    left: Box::new(Expr::Case {
                        whens: vec![(
                            Expr::IsBool {
                                expr: Box::new(col(Some("NEW"), "active")),
                                expected: true,
                                negated: false,
                            },
                            Expr::Func(Box::new(FuncExpr {
                                name: FuncName::parse("lower").unwrap(),
                                args: vec![col(Some("NEW"), "code")],
                                distinct: false,
                                order_by: vec![],
                                within_group: vec![],
                                filter: None,
                                over: None,
                            })),
                        )],
                        else_expr: Some(Box::new(col(Some("OLD"), "code"))),
                    }),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Collate {
                        expr: Box::new(Expr::AtTimeZone {
                            expr: Box::new(col(Some("NEW"), "ts")),
                            tz: Box::new(Expr::Param {
                                value: Value::Text("UTC".into()),
                                pg_type: PgType::Text,
                            }),
                        }),
                        collation: "C".into(),
                    }),
                }),
            }),
        }),
    };
    let sql = compile_plpgsql_expr(&complex_expr).unwrap();
    assert!(sql.contains("NEW.email IS NULL"));
    assert!(sql.contains("OLD.email IS NOT NULL"));
    assert!(sql.contains("lower(NEW.code)"));

    let exists_sql = compile_plpgsql_expr(&Expr::Exists {
        subquery: Box::new(sub.clone()),
        negated: true,
    })
    .unwrap();
    assert!(exists_sql.starts_with("NOT EXISTS ("));
    assert!(exists_sql.contains("JOIN public.room AS r"));

    assert!(compile_plpgsql_expr(&Expr::ScalarSubquery(Box::new(sub.clone()))).is_err());

    let in_sub_sql = compile_plpgsql_expr(&Expr::InSubquery {
        expr: Box::new(col(Some("NEW"), "id")),
        subquery: Box::new(sub),
        negated: false,
    });
    assert!(in_sub_sql.is_err());

    let any_sql = compile_plpgsql_expr(&Expr::EqAny {
        expr: Box::new(col(Some("NEW"), "id")),
        elem_type: PgType::Int4,
        values: vec![Value::Int4(1), Value::Int4(2)],
    })
    .unwrap();
    assert!(any_sql.contains("NEW.id") && any_sql.contains("ANY"));

    let ne_all_sql = compile_plpgsql_expr(&Expr::NeAll {
        expr: Box::new(col(Some("NEW"), "id")),
        elem_type: PgType::Int4,
        values: vec![Value::Int4(3)],
    })
    .unwrap();
    assert!(ne_all_sql.contains("NEW.id") && ne_all_sql.contains("ALL"));

    let tup_sql = compile_plpgsql_expr(&Expr::Tuple(vec![
        col(Some("NEW"), "a"),
        col(Some("OLD"), "b"),
    ]))
    .unwrap();
    assert_eq!(tup_sql, "(NEW.a, OLD.b)");

    // PgInfinity in daterange and tstzrange DDL literals
    let d_rng = compile_ddl_expr(&Expr::Param {
        value: Value::Range(
            RangeSubType::Date,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::DateDays(i32::MIN))),
                upper: Some(Box::new(Value::DateDays(i32::MAX))),
                lower_inc: true,
                upper_inc: false,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Date),
    })
    .unwrap();
    assert_eq!(d_rng, "'[-infinity,infinity)'::daterange");

    let ts_rng = compile_ddl_expr(&Expr::Param {
        value: Value::Range(
            RangeSubType::Timestamptz,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::TimestamptzMicros(i64::MIN))),
                upper: Some(Box::new(Value::TimestamptzMicros(i64::MAX))),
                lower_inc: false,
                upper_inc: true,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Timestamptz),
    })
    .unwrap();
    assert_eq!(ts_rng, "'(-infinity,infinity]'::tstzrange");

    // PG 17+ INTERVAL +/-infinity DDL literals
    let pos_iv = compile_ddl_expr(&Expr::Param {
        value: Value::Interval {
            micros: i64::MAX,
            days: i32::MAX,
            months: i32::MAX,
        },
        pg_type: PgType::Interval,
    })
    .unwrap();
    assert_eq!(pos_iv, "'infinity'::interval");

    let neg_iv = compile_ddl_expr(&Expr::Param {
        value: Value::Interval {
            micros: i64::MIN,
            days: i32::MIN,
            months: i32::MIN,
        },
        pg_type: PgType::Interval,
    })
    .unwrap();
    assert_eq!(neg_iv, "'-infinity'::interval");

    // Dollar delimiter collision avoidance across $$, $pgdorm$, $pgdorm_1$
    let fn_sql = compile_ddl(&DdlStmt::CreateTriggerFunction {
        schema: "public".into(),
        name: "tr_fn".into(),
        stmts: vec![PlpgsqlStmt::RaiseException {
            message: "contains $$ and $pgdorm$ and $pgdorm_1$".into(),
            args_sql: vec![],
            errcode: None,
        }],
        or_replace: true,
        security_definer: false,
    });
    assert!(fn_sql.contains("$pgdorm_2$"));
}

#[test]
fn join_extra_filter_qualify_dedup_merge_array_and_with_merge_and_lateral() {
    // 1. CROSS JOIN with extra_filter + OnExpr with extra_filter
    let mut s = bare_select("a");
    s.joins = vec![
        JoinClause {
            kind: JoinKind::Cross,
            schema: Some("public".into()),
            table: "b".into(),
            alias: None,
            condition: JoinCondition::None,
            extra_filter: Some(Expr::Binary {
                left: Box::new(col(Some("a"), "x")),
                op: BinOp::Eq,
                right: Box::new(col(Some("b"), "x")),
            }),
            lateral_subquery: None,
            unnest: None,
        },
        JoinClause {
            kind: JoinKind::Left,
            schema: Some("public".into()),
            table: "c".into(),
            alias: None,
            condition: JoinCondition::OnExpr(Expr::Binary {
                left: Box::new(Expr::Binary {
                    left: Box::new(col(Some("a"), "id")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("c"), "a_id")),
                }),
                op: BinOp::Or,
                right: Box::new(Expr::Binary {
                    left: Box::new(col(Some("a"), "id")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("c"), "b_id")),
                }),
            }),
            extra_filter: Some(Expr::Binary {
                left: Box::new(col(Some("c"), "ok")),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Bool(true),
                    pg_type: PgType::Bool,
                }),
            }),
            lateral_subquery: None,
            unnest: None,
        },
    ];
    let sql = compile_select(&s).sql;
    assert!(sql.contains("JOIN public.b ON a.x = b.x"));
    assert!(sql.contains("LEFT JOIN public.c ON (a.id = c.a_id OR a.id = c.b_id) AND c.ok = $1"));

    // 2. QUALIFY with duplicate joined column names + unprojected ORDER BY
    let q_stmt = SelectStmt {
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("a".into()),
                name: "id".into(),
            }),
            SelectItem::Column(SelectColumn {
                table: Some("b".into()),
                name: "id".into(),
            }),
            SelectItem::Expr {
                expr: col(Some("a"), "name"),
                alias: Some("nm".into()),
            },
            SelectItem::Expr {
                expr: col(Some("b"), "name"),
                alias: None,
            },
        ],
        qualify: Some(Expr::Binary {
            left: Box::new(Expr::Func(Box::new(FuncExpr {
                name: FuncName::parse("row_number").unwrap(),
                args: vec![],
                distinct: false,
                order_by: vec![],
                within_group: vec![],
                filter: None,
                over: Some(pgdorm_compiler::WindowSpec {
                    partition_by: vec![col(Some("a"), "id")],
                    order_by: vec![],
                    frame: None,
                }),
            }))),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Int4(1),
                pg_type: PgType::Int4,
            }),
        }),
        order_by: vec![
            OrderBy {
                table: Some("a".into()),
                column: "score".into(),
                descending: true,
                nulls_first: false,
                nulls_last: false,
                expr: None,
            },
            OrderBy {
                table: None,
                column: String::new(),
                descending: false,
                nulls_first: true,
                nulls_last: false,
                expr: Some(col(Some("a"), "id")),
            },
        ],
        ..bare_select("a")
    };
    let q_sql = compile_select(&q_stmt).sql;
    assert!(q_sql.contains("_q_c1"));
    assert!(q_sql.contains("_q_o0"));
    assert!(q_sql.contains("ORDER BY _q_o0 DESC"));

    // Also test QUALIFY with an unaliased non-column expression (outer_proj = None)
    let q_unaliased = SelectStmt {
        items: vec![SelectItem::Expr {
            expr: Expr::Param {
                value: Value::Int4(1),
                pg_type: PgType::Int4,
            },
            alias: None,
        }],
        ..q_stmt
    };
    assert!(compile_select(&q_unaliased).sql.contains("SELECT *"));

    // 3. MERGE UNNEST with array column (VALUES fallback) + self-merge + WITH CTE wrapping Merge
    let merge_arr = MergeStmt {
        target_schema: Some("public".into()),
        target_table: "item".into(),
        source: MergeSource::Unnest {
            table: Some("item".into()),
            columns: vec!["id".into(), "tags".into()],
            column_types: vec![PgType::Int4, PgType::Array(Box::new(PgType::Text))],
            column_arrays: vec![
                vec![Value::Int4(1), Value::Int4(2)],
                vec![
                    Value::Array(PgType::Text, vec![Value::Text("a".into())]),
                    Value::Array(PgType::Text, vec![Value::Text("b".into())]),
                ],
            ],
        },
        on: vec![("id".into(), "id".into())],
        target_filter: Some(Expr::Binary {
            left: Box::new(col(Some("item"), "active")),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Bool(true),
                pg_type: PgType::Bool,
            }),
        }),
        clauses: vec![MergeClause {
            kind: MergeMatchKind::Matched,
            condition: None,
            action: MergeAction::Update {
                sets: vec![("tags".into(), MergeValue::SourceCol("tags".into()))],
            },
        }],
        returning: vec![MergeReturningItem::TargetCol("id".into())],
        tag: None,
    };
    let m_sql = compile_merge(&merge_arr).sql;
    assert!(m_sql.contains("VALUES"));
    assert!(m_sql.contains("t.active = "));

    // Self-merge using table keeps target_filter qualified as "t"
    let self_merge = MergeStmt {
        source: MergeSource::Table {
            schema: Some("public".into()),
            table: "item".into(),
            is_temp: false,
        },
        ..merge_arr.clone()
    };
    assert!(compile_merge(&self_merge).sql.contains("t.active = "));

    // WITH CTE wrapping QueryAst::Merge
    let with_merge = compile_with_ctes(&WithStmt {
        ctes: vec![CteDef {
            name: "seed".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(bare_select("item"))),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_arr)),
        tag: None,
    });
    assert!(with_merge.sql.contains("WITH seed AS"));
    assert!(with_merge.sql.contains("MERGE INTO public.item"));

    // 4. LATERAL JSONB with parent_filter + unprojected order_by column
    let lat = compile_lateral_jsonb(&LateralJsonbStmt {
        parent_schema: Some("public".into()),
        parent_table: "dorm".into(),
        parent_cols: vec!["dorm_id".into(), "name".into()],
        parent_key: "dorm_id".into(),
        child_schema: Some("public".into()),
        child_table: "room".into(),
        child_fk: "dorm_id".into(),
        json_fields: vec![("room_id".into(), "room_id".into())],
        alias: "rooms".into(),
        child_order_by: vec![],
        parent_filter: Some(Expr::Binary {
            left: Box::new(col(Some("dorm"), "active")),
            op: BinOp::Eq,
            right: Box::new(Expr::Param {
                value: Value::Bool(true),
                pg_type: PgType::Bool,
            }),
        }),
        child_filter: None,
        order_by: vec![OrderBy {
            table: Some("dorm".into()),
            column: "opened_on".into(),
            descending: true,
            nulls_first: false,
            nulls_last: false,
            expr: None,
        }],
        limit: Some(5),
        tag: None,
        use_json: true,
    });
    assert!(lat.sql.contains("opened_on"));
    assert!(lat.sql.contains("json_build_object"));

    // 5. QUALIFY with SelectItem::Distinct + duplicate Expr alias + expr OrderBy
    let mut q_stmt = bare_select("room");
    q_stmt.items = vec![
        SelectItem::Distinct(vec![col(Some("room"), "room_id")]),
        SelectItem::Column(SelectColumn {
            table: Some("room".into()),
            name: "id".into(),
        }),
        SelectItem::Expr {
            expr: col(Some("room"), "floor"),
            alias: Some("id".into()),
        },
        SelectItem::Expr {
            expr: col(Some("room"), "number"),
            alias: None,
        },
    ];
    q_stmt.qualify = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "floor")),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(0),
            pg_type: PgType::Int4,
        }),
    });
    q_stmt.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(col(Some("room"), "max_weight_kg")),
    }];
    let q_sql = compile_select(&q_stmt).sql;
    assert!(q_sql.contains("_q_c2") && q_sql.contains("_q_o0"));
}
