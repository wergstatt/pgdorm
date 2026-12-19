#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use pgdorm_compiler::{
    compile_ddl_expr, compile_merge, compile_raw, compile_select, compile_with_ctes, BinOp, CteDef,
    Expr, ExtractField, FrameUnits, FuncExpr, FuncName, JoinClause, JoinCondition, JoinKind,
    LockMode, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, QueryAst, SelectColumn, SelectItem, SelectStmt, WithStmt,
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
        from_source: None,
        items: vec![SelectItem::Column(SelectColumn {
            table: None,
            name: "id".into(),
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
fn ddl_expr_handles_complex_expressions_and_inf_ranges() {
    let complex_expr = Expr::Binary {
        left: Box::new(Expr::Not(Box::new(Expr::IsNull(Box::new(col(
            None, "email",
        )))))),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::IsNotNull(Box::new(col(None, "backup_email")))),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(Expr::Between {
                    expr: Box::new(Expr::Extract {
                        field: ExtractField::Year,
                        source: Box::new(Expr::Cast {
                            expr: Box::new(col(None, "created_at")),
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
                                expr: Box::new(col(None, "active")),
                                expected: true,
                                negated: false,
                            },
                            Expr::Func(Box::new(FuncExpr {
                                name: FuncName::parse("lower").unwrap(),
                                args: vec![col(None, "code")],
                                distinct: false,
                                order_by: vec![],
                                within_group: vec![],
                                filter: None,
                                over: None,
                            })),
                        )],
                        else_expr: Some(Box::new(col(None, "fallback_code"))),
                    }),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Collate {
                        expr: Box::new(Expr::AtTimeZone {
                            expr: Box::new(col(None, "ts")),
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
    let sql = compile_ddl_expr(&complex_expr).unwrap();
    assert!(sql.contains("email IS NULL"));
    assert!(sql.contains("backup_email IS NOT NULL"));
    assert!(sql.contains("lower(code)"));

    let any_sql = compile_ddl_expr(&Expr::EqAny {
        expr: Box::new(col(None, "id")),
        elem_type: PgType::Int4,
        values: vec![Value::Int4(1), Value::Int4(2)],
    })
    .unwrap();
    assert!(any_sql.contains("id") && any_sql.contains("ANY"));

    let ne_all_sql = compile_ddl_expr(&Expr::NeAll {
        expr: Box::new(col(None, "id")),
        elem_type: PgType::Int4,
        values: vec![Value::Int4(3)],
    })
    .unwrap();
    assert!(ne_all_sql.contains("id") && ne_all_sql.contains("ALL"));

    let tup_sql = compile_ddl_expr(&Expr::Tuple(vec![col(None, "a"), col(None, "b")])).unwrap();
    assert_eq!(tup_sql, "(a, b)");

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
            origin: None,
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
            origin: None,
        },
    ];
    let sql = compile_select(&s).sql;
    assert!(sql.contains("JOIN public.b ON a.x = b.x"));
    assert!(sql.contains("LEFT JOIN public.c ON (a.id = c.a_id OR a.id = c.b_id) AND c.ok = $1"));

    // 2. MERGE UNNEST with array column (VALUES fallback) + self-merge + WITH CTE wrapping Merge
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
            column_defaults: vec![],
        },
        on: vec![("id".into(), "id".into())],
        on_never: false,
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
}

#[test]
fn unary_minus_precedence_and_double_negation() {
    let neg = |e: Expr| Expr::UnaryMinus(Box::new(e));
    let add = |l: Expr, r: Expr| Expr::Binary {
        left: Box::new(l),
        op: BinOp::Add,
        right: Box::new(r),
    };
    let coalesce = |a: Expr, b: Expr| {
        Expr::Func(Box::new(FuncExpr {
            name: FuncName::parse("coalesce").unwrap(),
            args: vec![a, b],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        }))
    };

    let mut stmt = bare_select("charge");
    stmt.items = vec![
        SelectItem::Expr {
            expr: neg(col(None, "amount")),
            alias: None,
        },
        SelectItem::Expr {
            expr: neg(add(col(None, "a"), col(None, "b"))),
            alias: None,
        },
        SelectItem::Expr {
            expr: coalesce(col(None, "a"), neg(col(None, "b"))),
            alias: None,
        },
        SelectItem::Expr {
            expr: neg(neg(col(None, "amount"))),
            alias: None,
        },
    ];
    let sql = compile_select(&stmt).sql;
    assert!(sql.contains("-amount,"), "expected `-amount`: {sql}");
    assert!(sql.contains("-(a + b),"), "expected `-(a + b)`: {sql}");
    assert!(
        sql.contains("coalesce(a, -b),"),
        "expected `coalesce(a, -b)`: {sql}"
    );
    assert!(
        sql.contains("-(-amount)"),
        "expected `-(-amount)` without SQL comment `--`: {sql}"
    );

    assert_eq!(
        compile_ddl_expr(&neg(col(None, "amount"))).unwrap(),
        "-amount"
    );
    assert_eq!(
        compile_ddl_expr(&neg(add(col(None, "a"), col(None, "b")))).unwrap(),
        "-(a + b)"
    );
    assert_eq!(
        compile_ddl_expr(&coalesce(col(None, "a"), neg(col(None, "b")))).unwrap(),
        "coalesce(a, -b)"
    );
    assert_eq!(
        compile_ddl_expr(&neg(neg(col(None, "amount")))).unwrap(),
        "-(-amount)"
    );
}
