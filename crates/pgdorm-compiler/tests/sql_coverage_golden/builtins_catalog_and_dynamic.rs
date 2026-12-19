//! Builtin catalog nullability, dynamic functions, and SRF safety tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, FuncExpr, FuncName, InsertManyStmt, OnConflict,
    OnConflictAction, ProbeSkipReason, QueryAst, SchemaNullability, SelectItem, SqlBranchKind,
    UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn builtins_catalog_ntile_srf_and_unknown_func_nullability() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) `has_database_privilege` is now probe-safe (0 branches on scalar select).
    let mut priv_sel = base_select("");
    priv_sel.items = vec![SelectItem::Expr {
        expr: func(
            "has_database_privilege",
            vec![func("current_database", vec![]), txt_p("CREATE")],
        ),
        alias: Some("can_create".into()),
    }];
    let p_priv =
        compile_coverage_probe(&QueryAst::Select(Box::new(priv_sel)), &dorm_schema()).unwrap();
    assert!(p_priv.branches.is_empty());

    // 2) `ntile` is Strict: `ntile(4)` prunes `unknown`; `ntile(nullable_col)` retains `unknown`.
    let nonnull_guard = Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    };
    let mut ntile_nonnull = base_select("room");
    ntile_nonnull.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(func("ntile", vec![i32_p(4)])),
                        op: BinOp::Eq,
                        right: Box::new(i32_p(1)),
                    }),
                    op: BinOp::And,
                    right: Box::new(nonnull_guard.clone()),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(0))),
        },
        alias: Some("q".into()),
    }];
    let p_ntile_nn =
        compile_coverage_probe(&QueryAst::Select(Box::new(ntile_nonnull)), &dorm_schema()).unwrap();
    assert!(!p_ntile_nn
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CasePredicate && b.outcome == "unknown"));

    let mut ntile_nullable = base_select("room");
    ntile_nullable.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(func("ntile", vec![col(Some("room"), "notes")])),
                        op: BinOp::Eq,
                        right: Box::new(i32_p(1)),
                    }),
                    op: BinOp::And,
                    right: Box::new(nonnull_guard),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(0))),
        },
        alias: Some("q".into()),
    }];
    let p_ntile_null =
        compile_coverage_probe(&QueryAst::Select(Box::new(ntile_nullable)), &dorm_schema())
            .unwrap();
    assert!(p_ntile_null
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CasePredicate && b.outcome == "unknown"));

    // 3) Deceptive STABLE built-ins are rejected as VolatileFunction.
    for trap in [
        "txid_current_snapshot",
        "pg_cursor",
        "pg_prepared_statement",
    ] {
        let mut trap_sel = base_select("room");
        trap_sel.items = vec![SelectItem::Expr {
            expr: func(trap, vec![]),
            alias: Some("x".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(trap_sel)), &dorm_schema())
            .unwrap_err();
        assert_eq!(err, ProbeSkipReason::VolatileFunction(trap.to_owned()));
    }

    // 4) Newly cataloged SRFs report SetReturningExpr instead of VolatileFunction.
    for srf_name in ["generate_series", "string_to_table"] {
        let mut srf_sel = base_select("room");
        srf_sel.items = vec![SelectItem::Expr {
            expr: func(srf_name, vec![i32_p(1), i32_p(3)]),
            alias: Some("x".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(srf_sel)), &dorm_schema())
            .unwrap_err();
        assert_eq!(err, ProbeSkipReason::SetReturningExpr(srf_name.to_owned()));
    }

    // 5) External/unknown function fallback in `expr_can_be_null` defaults to AlwaysCanBeNull.
    let room_schema = SchemaNullability::from_not_null([(
        "dorm.room".to_owned(),
        vec!["room_id".to_owned(), "name".to_owned()],
    )]);
    let env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &room_schema,
        Some("dorm"),
        "room",
        None,
    );
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("unknown_ext_fn", vec![col(Some("room"), "name")]),
        &env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("unknown_ext_fn", vec![col(Some("room"), "notes")]),
        &env,
    ));
}

#[test]
fn dynamic_safe_function_catalog_and_unknown_func_names() {
    use pgdorm_compiler::{query_unknown_func_names, BuiltinKind};

    let mut sel = base_select("room");
    sel.items = vec![SelectItem::Expr {
        expr: func("ext.my_agg", vec![col(Some("room"), "capacity")]),
        alias: Some("agg_val".into()),
    }];
    sel.filter = Some(Expr::Binary {
        left: Box::new(func(
            "pg_trgm.similarity",
            vec![
                col(Some("room"), "name"),
                Expr::Param {
                    value: Value::Text("loft".into()),
                    pg_type: PgType::Text,
                },
            ],
        )),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Float8(0.3),
            pg_type: PgType::Float8,
        }),
    });
    let ast = QueryAst::Select(Box::new(sel));

    // Sorted, deduplicated non-builtin function names.
    assert_eq!(
        query_unknown_func_names(&ast),
        vec!["ext.my_agg", "pg_trgm.similarity"]
    );

    // Without dynamic safe_functions, rejected as VolatileFunction.
    assert!(matches!(
        compile_coverage_probe(&ast, &dorm_schema()).unwrap_err(),
        ProbeSkipReason::VolatileFunction(_)
    ));

    // With dynamic safe_functions, accepted; external scalar defaults to AlwaysCanBeNull (emits unknown)
    // and external Aggregate is recognized as grouping.
    let dynamic_schema = dorm_schema().with_safe_functions([
        ("pg_trgm.similarity".into(), BuiltinKind::Scalar),
        ("ext.my_agg".into(), BuiltinKind::Aggregate),
        ("statement_timestamp".into(), BuiltinKind::Scalar),
        ("setseed".into(), BuiltinKind::Scalar),
    ]);
    let probe = compile_coverage_probe(&ast, &dynamic_schema).unwrap();
    assert!(
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"),
        "external scalar must default to AlwaysCanBeNull: {:?}",
        probe.branches
    );

    // Hard-blocked deceptive-stable & session-mutating built-ins can NEVER be whitelisted.
    for blocked in ["statement_timestamp", "setseed", "lo_open"] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: func(blocked, vec![]),
            alias: Some("x".into()),
        }];
        assert_eq!(
            compile_coverage_probe(&QueryAst::Select(Box::new(s)), &dynamic_schema).unwrap_err(),
            ProbeSkipReason::VolatileFunction(blocked.into())
        );
    }
}

#[test]
fn dynamic_srf_and_insert_many_comment_default_safety() {
    use pgdorm_compiler::{BuiltinKind, FromSource};

    let schema = dorm_schema();
    // Dynamic SRF safety + dynamic FROM function + comments/escaped-quotes in default SQL +
    // omitted server default referenced in ON CONFLICT DO UPDATE.
    let srf_schema = dorm_schema().with_safe_functions([
        ("ext.my_srf".into(), BuiltinKind::SetReturning),
        ("ext.my_fn".into(), BuiltinKind::Scalar),
    ]);
    let mut sel_srf_expr = base_select("room");
    sel_srf_expr.items = vec![SelectItem::Expr {
        expr: func("ext.my_srf", vec![]),
        alias: Some("s".into()),
    }];
    assert_eq!(
        compile_coverage_probe(&QueryAst::Select(Box::new(sel_srf_expr)), &srf_schema).unwrap_err(),
        ProbeSkipReason::SetReturningExpr("ext.my_srf".into())
    );
    let mut sel_from_srf = base_select("");
    sel_from_srf.schema = None;
    sel_from_srf.from_source = Some(FromSource::Function {
        func: FuncExpr {
            name: FuncName::parse("ext.my_srf").unwrap(),
            args: vec![],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        },
        alias: "s".into(),
    });
    assert!(compile_coverage_probe(&QueryAst::Select(Box::new(sel_from_srf)), &srf_schema).is_ok());

    let ins_comments = InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        column_types: vec![PgType::Int8, PgType::Text],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Null],
            vec![Value::Text("a".into()), Value::Null],
        ],
        column_defaults: vec![
            Some((vec![true, false], None)),
            Some((
                vec![true, false],
                Some("/* block */ 'it''s random()' -- line\n".into()),
            )),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["name".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "capacity".into(),
                    UpdateValue::Expr(Expr::Between {
                        expr: Box::new(Expr::Excluded("room_id".into())),
                        low: Box::new(Expr::Param {
                            value: Value::Int8(1),
                            pg_type: PgType::Int8,
                        }),
                        high: Box::new(Expr::Param {
                            value: Value::Int8(10),
                            pg_type: PgType::Int8,
                        }),
                        negated: false,
                    }),
                )],
                where_clause: None,
            },
        }),
        returning: vec![],
        tag: None,
    };
    assert!(matches!(
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_comments)), &schema).unwrap_err(),
        ProbeSkipReason::UnsupportedSql(_)
    ));
}
