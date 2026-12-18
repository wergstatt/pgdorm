#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use pgdorm_compiler::{
    collect_policy_subqueries, compile_ddl_expr, compile_policy_expr, BinOp, CteDef, Expr,
    FuncExpr, FuncName, GroupByItem, JoinClause, JoinCondition, JoinKind, OrderBy,
    PolicySubqueryRef, QueryAst, SelectColumn, SelectItem, SelectStmt, SetOpKind, SetOpStmt,
    UnnestTable, WindowSpec, WithStmt,
};
use pgdorm_ir::{IrError, PgNumeric, PgRange, PgType, RangeSubType, Value};

fn col(table: &str, name: &str) -> Expr {
    Expr::Column {
        table: Some(table.to_string()),
        name: name.to_string(),
    }
}

fn int8(n: i64) -> Expr {
    Expr::Param {
        value: Value::Int8(n),
        pg_type: PgType::Int8,
    }
}

fn text(s: &str) -> Expr {
    Expr::Param {
        value: Value::Text(s.to_string()),
        pg_type: PgType::Text,
    }
}

#[test]
fn compiles_unqualified_predicates_and_arithmetic() {
    let check = Expr::Binary {
        left: Box::new(col("job", "retries")),
        op: BinOp::Ge,
        right: Box::new(int8(0)),
    };
    assert_eq!(compile_ddl_expr(&check).unwrap(), r#"retries >= 0"#);

    let compound = Expr::Binary {
        left: Box::new(check),
        op: BinOp::And,
        right: Box::new(Expr::IsNull(Box::new(col("job", "deleted_at")))),
    };
    assert_eq!(
        compile_ddl_expr(&compound).unwrap(),
        r#"(retries >= 0) AND (deleted_at IS NULL)"#
    );

    let gen = Expr::Binary {
        left: Box::new(col("invoice", "subtotal")),
        op: BinOp::Add,
        right: Box::new(col("invoice", "tax")),
    };
    assert_eq!(compile_ddl_expr(&gen).unwrap(), r#"subtotal + tax"#);
}

#[test]
fn compiles_text_escaping_and_any_all_and_funcs() {
    let eq_str = Expr::Binary {
        left: Box::new(col("room", "label")),
        op: BinOp::Eq,
        right: Box::new(text("o'hare")),
    };
    assert_eq!(compile_ddl_expr(&eq_str).unwrap(), r#"label = 'o''hare'"#);

    let eq_any = Expr::EqAny {
        expr: Box::new(col("room", "status")),
        elem_type: PgType::Text,
        values: vec![
            Value::Text("open".to_string()),
            Value::Text("closed".to_string()),
        ],
    };
    assert_eq!(
        compile_ddl_expr(&eq_any).unwrap(),
        r#"status = ANY (ARRAY['open', 'closed']::TEXT[])"#
    );

    let lower = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: pgdorm_compiler::FuncName::parse("lower").unwrap(),
        args: vec![col("resident", "email")],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    assert_eq!(compile_ddl_expr(&lower).unwrap(), r#"lower(email)"#);
}

#[test]
fn compiles_rich_pg_literals() {
    let e_num = Expr::Param {
        value: Value::Numeric("12.50".parse::<PgNumeric>().unwrap()),
        pg_type: PgType::Numeric {
            precision: None,
            scale: None,
        },
    };
    assert_eq!(compile_ddl_expr(&e_num).unwrap(), "12.50");

    let e_date = Expr::Param {
        value: Value::DateDays(0),
        pg_type: PgType::Date,
    };
    assert_eq!(compile_ddl_expr(&e_date).unwrap(), "'2000-01-01'::date");

    let e_bytes = Expr::Param {
        value: Value::Bytea(vec![0xde, 0xad]),
        pg_type: PgType::Bytea,
    };
    assert_eq!(compile_ddl_expr(&e_bytes).unwrap(), r"'\xdead'::bytea");

    let e_inet = Expr::Param {
        value: Value::Inet {
            family: 2,
            bits: 24,
            addr: vec![10, 0, 0, 1],
        },
        pg_type: PgType::Inet,
    };
    assert_eq!(compile_ddl_expr(&e_inet).unwrap(), "'10.0.0.1/24'::inet");

    let e_range = Expr::Param {
        value: Value::Range(
            RangeSubType::Int4,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Int4(1))),
                upper: Some(Box::new(Value::Int4(10))),
                lower_inc: true,
                upper_inc: false,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Int4),
    };
    assert_eq!(compile_ddl_expr(&e_range).unwrap(), "'[1,10)'::int4range");

    let e_numrange = Expr::Param {
        value: Value::Range(
            RangeSubType::Numeric,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Numeric("1.5".parse().unwrap()))),
                upper: Some(Box::new(Value::Numeric("9.25".parse().unwrap()))),
                lower_inc: true,
                upper_inc: false,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Numeric),
    };
    assert_eq!(
        compile_ddl_expr(&e_numrange).unwrap(),
        "'[1.5,9.25)'::numrange"
    );

    let e_tsrange = Expr::Param {
        value: Value::Range(
            RangeSubType::Timestamp,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::TimestampMicros(0))),
                upper: Some(Box::new(Value::TimestampMicros(86_400_000_000))),
                lower_inc: true,
                upper_inc: true,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Timestamp),
    };
    assert_eq!(
        compile_ddl_expr(&e_tsrange).unwrap(),
        "'[2000-01-01 00:00:00,2000-01-02 00:00:00]'::tsrange"
    );
}

#[test]
fn compiles_pg_infinity_and_cidr_ddl_literals() {
    let cases: &[(Value, PgType, &str)] = &[
        (Value::DateDays(i32::MAX), PgType::Date, "'infinity'::date"),
        (Value::DateDays(i32::MIN), PgType::Date, "'-infinity'::date"),
        (
            Value::TimestampMicros(i64::MAX),
            PgType::Timestamp,
            "'infinity'::timestamp",
        ),
        (
            Value::TimestampMicros(i64::MIN),
            PgType::Timestamp,
            "'-infinity'::timestamp",
        ),
        (
            Value::TimestampMicros(0),
            PgType::Timestamp,
            "'2000-01-01 00:00:00'::timestamp",
        ),
        (
            Value::TimestamptzMicros(i64::MAX),
            PgType::Timestamptz,
            "'infinity'::timestamptz",
        ),
        (
            Value::TimestamptzMicros(i64::MIN),
            PgType::Timestamptz,
            "'-infinity'::timestamptz",
        ),
        (
            Value::TimestamptzMicros(0),
            PgType::Timestamptz,
            "'2000-01-01 00:00:00+00'::timestamptz",
        ),
        (
            Value::Cidr {
                family: 2,
                bits: 8,
                addr: vec![10, 0, 0, 0],
            },
            PgType::Cidr,
            "'10.0.0.0/8'::cidr",
        ),
        (
            Value::Cidr {
                family: 3,
                bits: 32,
                addr: std::net::Ipv6Addr::new(0x2001, 0x0db8, 0, 0, 0, 0, 0, 0)
                    .octets()
                    .to_vec(),
            },
            PgType::Cidr,
            "'2001:db8::/32'::cidr",
        ),
        (
            Value::Inet {
                family: 3,
                bits: 128,
                addr: std::net::Ipv6Addr::LOCALHOST.octets().to_vec(),
            },
            PgType::Inet,
            "'::1/128'::inet",
        ),
    ];
    for (value, pg_type, expected) in cases {
        let expr = Expr::Param {
            value: value.clone(),
            pg_type: pg_type.clone(),
        };
        assert_eq!(compile_ddl_expr(&expr).unwrap(), *expected);
    }

    let bad_cidr = Expr::Param {
        value: Value::Cidr {
            family: 9,
            bits: 8,
            addr: vec![1, 2, 3],
        },
        pg_type: PgType::Cidr,
    };
    assert!(matches!(
        compile_ddl_expr(&bad_cidr),
        Err(IrError::InvalidDdlExpression { .. })
    ));
}

#[test]
fn rejects_non_ddl_expressions() {
    let slot = Expr::ParamSlot {
        name: "x".to_string(),
        pg_type: PgType::Int8,
    };
    assert!(matches!(
        compile_ddl_expr(&slot),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let excl = Expr::Excluded("retries".to_string());
    assert!(matches!(
        compile_ddl_expr(&excl),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let nul = text("bad\0str");
    assert!(matches!(
        compile_ddl_expr(&nul),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let win = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: pgdorm_compiler::FuncName::parse("row_number").unwrap(),
        args: vec![],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: Some(WindowSpec {
            partition_by: vec![],
            order_by: vec![],
            frame: None,
        }),
    }));
    assert!(matches!(
        compile_ddl_expr(&win),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let sub = Expr::Exists {
        subquery: Box::new(SelectStmt {
            schema: None,
            table: "x".to_string(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![],
            joins: vec![],
            filter: None,
            group_by: vec![],
            having: None,
            order_by: vec![],
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        }),
        negated: false,
    };
    assert!(matches!(
        compile_ddl_expr(&sub),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let in_sub = Expr::InSubquery {
        expr: Box::new(col("page", "page_id")),
        subquery: Box::new(empty_select(Some("wiki"), "page_share")),
        negated: false,
    };
    assert!(matches!(
        compile_ddl_expr(&in_sub),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let scalar_sub = Expr::ScalarSubquery(Box::new(empty_select(Some("wiki"), "member")));
    assert!(matches!(
        compile_ddl_expr(&scalar_sub),
        Err(IrError::InvalidDdlExpression { .. })
    ));
}

fn empty_select(schema: Option<&str>, table: &str) -> SelectStmt {
    SelectStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![],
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

fn call(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse(name).unwrap(),
        args,
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }))
}

#[test]
fn compiles_like_escape_in_ddl_and_policy_expr() {
    let like_expr = Expr::LikeEscape {
        expr: Box::new(col("guest", "name")),
        pattern: Box::new(text("%100\\%%")),
        escape: Box::new(text("\\")),
        negated: false,
        case_insensitive: false,
    };
    assert_eq!(
        compile_ddl_expr(&like_expr).unwrap(),
        "name LIKE '%100\\%%' ESCAPE '\\'"
    );
    let not_ilike = Expr::LikeEscape {
        expr: Box::new(col("guest", "name")),
        pattern: Box::new(text("adm%")),
        escape: Box::new(text("\\")),
        negated: true,
        case_insensitive: true,
    };
    assert_eq!(
        compile_policy_expr(&not_ilike).unwrap(),
        "name NOT ILIKE 'adm%' ESCAPE '\\'"
    );
}

#[test]
fn golden_policy_expr_correlated_exists_and_variants() {
    let member_setting = Expr::Cast {
        expr: Box::new(call(
            "current_setting",
            vec![
                text("app.member_id"),
                Expr::Param {
                    value: Value::Bool(false),
                    pg_type: PgType::Bool,
                },
            ],
        )),
        pg_type: PgType::Int4,
    };

    let mut share_sub = empty_select(Some("wiki"), "page_share");
    share_sub.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("wiki.page_share", "page_id")),
            op: BinOp::Eq,
            right: Box::new(col("wiki.page", "page_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col("wiki.page_share", "member_id")),
            op: BinOp::Eq,
            right: Box::new(member_setting.clone()),
        }),
    });
    let exists_expr = Expr::Exists {
        subquery: Box::new(share_sub),
        negated: false,
    };
    insta::assert_snapshot!(
        "policy_correlated_exists",
        compile_policy_expr(&exists_expr).unwrap()
    );

    let mut ban_sub = empty_select(Some("wiki"), "page_ban");
    ban_sub.filter = Some(Expr::Binary {
        left: Box::new(col("page_ban", "page_id")),
        op: BinOp::Eq,
        right: Box::new(col("page", "page_id")),
    });
    let combined = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("page", "owner_id")),
            op: BinOp::Eq,
            right: Box::new(member_setting.clone()),
        }),
        op: BinOp::Or,
        right: Box::new(Expr::Exists {
            subquery: Box::new(ban_sub),
            negated: true,
        }),
    };
    insta::assert_snapshot!(
        "policy_or_not_exists",
        compile_policy_expr(&combined).unwrap()
    );

    let mut in_sel = empty_select(Some("wiki"), "page_share");
    in_sel.items = vec![SelectItem::Column(SelectColumn {
        table: Some("wiki.page_share".to_owned()),
        name: "page_id".to_owned(),
    })];
    in_sel.filter = Some(Expr::EqAny {
        expr: Box::new(col("wiki.page_share", "role")),
        elem_type: PgType::Text,
        values: vec![
            Value::Text("editor".to_owned()),
            Value::Text("owner".to_owned()),
        ],
    });
    let in_sub = Expr::InSubquery {
        expr: Box::new(col("page", "page_id")),
        subquery: Box::new(in_sel),
        negated: false,
    };
    insta::assert_snapshot!(
        "policy_in_subquery_eq_any",
        compile_policy_expr(&in_sub).unwrap()
    );

    let mut scalar_sel = empty_select(Some("wiki"), "member");
    scalar_sel.items = vec![SelectItem::Column(SelectColumn {
        table: Some("member".to_owned()),
        name: "tenant_id".to_owned(),
    })];
    scalar_sel.filter = Some(Expr::Binary {
        left: Box::new(col("member", "member_id")),
        op: BinOp::Eq,
        right: Box::new(member_setting),
    });
    scalar_sel.limit = Some(1);
    let scalar_eq = Expr::Binary {
        left: Box::new(col("page", "tenant_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::ScalarSubquery(Box::new(scalar_sel))),
    };
    insta::assert_snapshot!(
        "policy_scalar_subquery",
        compile_policy_expr(&scalar_eq).unwrap()
    );

    let mut inner_team = empty_select(Some("wiki"), "team_member");
    inner_team.filter = Some(Expr::Binary {
        left: Box::new(col("team_member", "team_id")),
        op: BinOp::Eq,
        right: Box::new(col("team_page", "team_id")),
    });
    let mut outer_team = empty_select(Some("wiki"), "team_page");
    outer_team.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("team_page", "page_id")),
            op: BinOp::Eq,
            right: Box::new(col("page", "page_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Exists {
            subquery: Box::new(inner_team),
            negated: false,
        }),
    });
    let nested_exists = Expr::Exists {
        subquery: Box::new(outer_team),
        negated: false,
    };
    insta::assert_snapshot!(
        "policy_nested_exists",
        compile_policy_expr(&nested_exists).unwrap()
    );
}

#[test]
fn policy_expr_rejects_param_slots_and_invalid_subquery_constructs() {
    let top_slot = Expr::ParamSlot {
        name: "tenant".to_owned(),
        pg_type: PgType::Int8,
    };
    let err = compile_policy_expr(&top_slot).unwrap_err();
    assert!(
        err.to_string()
            .contains("parameter slots ($N) are not valid in RLS policy expressions"),
        "unexpected error: {err}"
    );

    let mut sub_with_slot = empty_select(Some("wiki"), "page_share");
    sub_with_slot.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "member_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::ParamSlot {
            name: "uid".to_owned(),
            pg_type: PgType::Int8,
        }),
    });
    let err_sub_slot = compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_slot),
        negated: false,
    })
    .unwrap_err();
    assert!(err_sub_slot
        .to_string()
        .contains("parameter slots ($N) are not valid in RLS policy expressions"));

    let mut sub_with_eq_any_slot = empty_select(Some("wiki"), "page_share");
    sub_with_eq_any_slot.filter = Some(Expr::EqAnySlot {
        expr: Box::new(col("page_share", "role")),
        name: "roles".to_owned(),
        elem_type: PgType::Text,
    });
    let err_eq_slot = compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_eq_any_slot),
        negated: false,
    })
    .unwrap_err();
    assert!(err_eq_slot
        .to_string()
        .contains("parameter slots ($N) are not valid in RLS policy expressions"));

    let mut sub_with_excluded = empty_select(Some("wiki"), "page_share");
    sub_with_excluded.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "page_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::Excluded("page_id".to_owned())),
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_excluded),
        negated: false,
    })
    .is_err());

    let mut sub_with_currval = empty_select(Some("wiki"), "page_share");
    sub_with_currval.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "page_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::Currval {
            schema: Some("wiki".to_owned()),
            table: "page".to_owned(),
            column: "page_id".to_owned(),
        }),
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_currval),
        negated: false,
    })
    .is_err());

    let mut sub_with_nul = empty_select(Some("wiki"), "page_share");
    sub_with_nul.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "role")),
        op: BinOp::Eq,
        right: Box::new(text("bad\0val")),
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_nul),
        negated: false,
    })
    .is_err());

    let mut sub_with_record = empty_select(Some("wiki"), "page_share");
    sub_with_record.filter = Some(Expr::EqAny {
        expr: Box::new(col("page_share", "role")),
        elem_type: PgType::Text,
        values: vec![Value::Record(vec![])],
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_record),
        negated: false,
    })
    .is_err());
}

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
