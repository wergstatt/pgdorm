//! Builtin 3VL nullability, SRF classification, and volatility allowlist tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteDef, DeleteStmt, Expr, FuncExpr, FuncName, InsertManyStmt,
    InsertStmt, InsertValue, LockMode, OnConflict, OnConflictAction, ProbeSkipReason, QueryAst,
    ReturningItem, RowLock, RowLockWait, SchemaNullability, SelectItem, SqlBranchKind, UpdateValue,
    WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn volatility_allowlist_pg_catalog_and_unprobeable_guards() {
    let schema = dorm_schema();
    // All 22 PostgreSQL read-only STABLE pg_catalog inspection functions MUST be probe-safe!
    let catalog_funcs = [
        "format_type",
        "pg_get_expr",
        "pg_get_indexdef",
        "pg_get_constraintdef",
        "pg_get_viewdef",
        "pg_get_functiondef",
        "pg_get_function_identity_arguments",
        "pg_get_function_result",
        "pg_get_triggerdef",
        "pg_get_partkeydef",
        "pg_get_serial_sequence",
        "pg_get_userbyid",
        "obj_description",
        "col_description",
        "shobj_description",
        "to_regclass",
        "to_regtype",
        "current_schema",
        "current_schemas",
        "current_database",
        "current_user",
        "current_setting",
        "pg_catalog.format_type",
    ];
    for fname in catalog_funcs {
        let mut stmt = base_select("room");
        stmt.filter = Some(Expr::IsNotNull(Box::new(func(
            fname,
            vec![col(Some("room"), "name")],
        ))));
        let res = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema);
        assert!(res.is_ok(), "expected `{fname}` to be probe-safe");
    }

    // Side-effecting / volatile functions MUST be rejected as unprobeable!
    let volatile_funcs = [
        "pg_try_advisory_lock",
        "pg_try_advisory_xact_lock",
        "pg_advisory_lock",
        "pg_advisory_xact_lock",
        "set_config",
        "nextval",
        "setval",
        "currval",
        "pg_notify",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "random",
        "uuidv7",
        "clock_timestamp",
        "unknown_user_fn",
    ];
    for fname in volatile_funcs {
        let mut stmt = base_select("room");
        stmt.filter = Some(Expr::IsNotNull(Box::new(func(fname, Vec::new()))));
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(stmt)), &schema).unwrap_err();
        assert_eq!(
            err.reason_string(),
            format!("volatile_function:{fname}"),
            "expected `{fname}` to be rejected"
        );
    }

    // Writable CTE -> WritableCte
    let writable_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "ins".into(),
            columns: Vec::new(),
            recursive: false,
            materialized: None,
            base: QueryAst::Delete(Box::new(DeleteStmt {
                schema: Some("dorm".into()),
                table: "room".into(),
                table_alias: None,
                using: Vec::new(),
                filter: None,
                returning: vec![ReturningItem::Column("room_id".into())],
                tag: None,
            })),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(base_select("ins"))),
        tag: None,
    }));
    assert_eq!(
        compile_coverage_probe(&writable_cte, &schema).unwrap_err(),
        ProbeSkipReason::WritableCte
    );

    // FOR UPDATE SKIP LOCKED -> SkipLocked
    let mut skip_locked = base_select("room");
    skip_locked.for_lock = Some(RowLock {
        mode: LockMode::ForUpdate,
        of_tables: Vec::new(),
        wait: RowLockWait::SkipLocked,
    });
    assert_eq!(
        compile_coverage_probe(&QueryAst::Select(Box::new(skip_locked)), &schema).unwrap_err(),
        ProbeSkipReason::SkipLocked
    );

    // InsertValue::Currval -> VolatileFunction("currval")
    let currval_ins = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "booking".into(),
        columns: vec!["room_id".into()],
        values: vec![InsertValue::Currval {
            schema: Some("dorm".into()),
            table: "room".into(),
            column: "room_id".into(),
        }],
        on_conflict: None,
        returning: Vec::new(),
        tag: None,
    }));
    assert_eq!(
        compile_coverage_probe(&currval_ins, &schema)
            .unwrap_err()
            .reason_string(),
        "volatile_function:currval"
    );
}

#[test]
fn unified_builtins_3vl_nullability_and_srf_classification() {
    let schema = SchemaNullability::from_not_null([(
        "dorm.room".into(),
        vec!["room_id".into(), "capacity".into(), "name".into()],
    )]);
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) All 12 statistical aggregates are recognized as aggregates (not placed in Stage 1 FILTER);
    //    `corr` emits `unknown` on NOT NULL cols, while `regr_count` prunes `unknown` (NeverNull).
    for stat_agg in [
        "corr",
        "covar_pop",
        "covar_samp",
        "regr_avgx",
        "regr_avgy",
        "regr_intercept",
        "regr_r2",
        "regr_slope",
        "regr_sxx",
        "regr_sxy",
        "regr_syy",
    ] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(func(
                            stat_agg,
                            vec![col(Some("room"), "capacity"), col(Some("room"), "room_id")],
                        )),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    txt_p("pos"),
                )],
                else_expr: Some(Box::new(txt_p("neg"))),
            },
            alias: Some("stat_lbl".into()),
        }];
        s.having = Some(Expr::Binary {
            left: Box::new(func(
                stat_agg,
                vec![col(Some("room"), "capacity"), col(Some("room"), "room_id")],
            )),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        });
        let p = compile_coverage_probe(&QueryAst::Select(Box::new(s)), &schema).unwrap();
        let sql = &p.probe_query.as_ref().unwrap().sql;
        assert!(
            sql.contains("_cov_g") && !sql.contains("_cov_b"),
            "{stat_agg} must fuse post-agg probes into single _cov_g stage, got:\n{sql}"
        );
        assert!(
            p.branches
                .iter()
                .any(|b| b.kind == SqlBranchKind::HavingPredicate && b.outcome == "unknown"),
            "{stat_agg} must emit reachable `unknown` branch"
        );
    }

    let mut s_rc = base_select("room");
    s_rc.having = Some(Expr::Binary {
        left: Box::new(func(
            "regr_count",
            vec![col(Some("room"), "capacity"), col(Some("room"), "room_id")],
        )),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let p_rc = compile_coverage_probe(&QueryAst::Select(Box::new(s_rc)), &schema).unwrap();
    assert!(
        !p_rc.branches.iter().any(|b| b.outcome == "unknown"),
        "regr_count is NeverNull and must prune `unknown`"
    );

    // 2) PG 3VL nullability fixes (false-nullable -> 2VL, false-non-null -> 3VL).
    let where_has_unknown = |pred: Expr| {
        let mut s = base_select("room");
        s.filter = Some(pred);
        let p = compile_coverage_probe(&QueryAst::Select(Box::new(s)), &schema).unwrap();
        p.branches.iter().any(|b| b.outcome == "unknown")
    };
    let eq_txt = |lhs: Expr| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Eq,
        right: Box::new(txt_p("x")),
    };
    let gt_zero = |lhs: Expr| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    };

    // Non-nullable outcomes (no impossible `unknown`):
    assert!(!where_has_unknown(eq_txt(func(
        "greatest",
        vec![col(Some("room"), "notes"), txt_p("fallback")],
    ))));
    assert!(where_has_unknown(eq_txt(func(
        "greatest",
        vec![col(Some("room"), "notes"), col(Some("room"), "other_null")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "least",
        vec![col(Some("room"), "notes"), txt_p("fallback")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "array_cat",
        vec![col(Some("room"), "notes"), txt_p("{a}")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "format",
        vec![txt_p("%s"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "string_to_array",
        vec![col(Some("room"), "name"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "quote_nullable",
        vec![col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "pg_typeof",
        vec![col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "jsonb_build_object",
        vec![txt_p("k"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "array_append",
        vec![col(Some("room"), "notes"), col(Some("room"), "notes")],
    ))));
    assert!(!where_has_unknown(eq_txt(func(
        "lower",
        vec![col(Some("room"), "name")],
    ))));

    // Reachable `unknown` outcomes even on NOT NULL args:
    for nullable_fn in [
        "array_length",
        "array_lower",
        "array_upper",
        "array_dims",
        "array_ndims",
        "jsonb_path_match",
        "jsonb_path_match_tz",
        "current_setting",
        "pg_get_viewdef",
        "pg_get_indexdef",
        "pg_get_functiondef",
        "format_type",
        "current_schema",
    ] {
        assert!(
            where_has_unknown(gt_zero(func(nullable_fn, vec![col(Some("room"), "name")]))),
            "{nullable_fn} must emit reachable `unknown`"
        );
    }
    // Range overload of lower()/upper() emits `unknown` for range constructors and casts:
    assert!(where_has_unknown(gt_zero(func(
        "lower",
        vec![func("int4range", vec![i32_p(1), i32_p(5)])],
    ))));
    assert!(where_has_unknown(gt_zero(func(
        "upper",
        vec![Expr::Cast {
            expr: Box::new(col(Some("room"), "name")),
            pg_type: PgType::Range(pgdorm_ir::RangeSubType::Int4),
        }],
    ))));

    // 3) Newly added PG 18/19 safe builtins probe cleanly; deceptively STABLE traps stay excluded.
    assert_pg19_safe_traps_srf_and_strict_schema(&schema);
}

fn assert_pg19_safe_traps_srf_and_strict_schema(schema: &SchemaNullability) {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let gt_zero = |lhs: Expr| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    };
    for safe_fn in [
        "casefold",
        "array_sort",
        "array_reverse",
        "pg_backend_pid",
        "pg_input_is_valid",
        "session_user",
        "any_value",
        "range_agg",
    ] {
        let mut s = base_select("room");
        s.filter = Some(gt_zero(func(safe_fn, vec![col(Some("room"), "name")])));
        let p = compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap();
        assert!(
            p.probe_query.is_some() || !p.branches.is_empty(),
            "PG 18/19 safe builtin `{safe_fn}` should be probeable"
        );
    }
    for trap in [
        "statement_timestamp",
        "txid_current",
        "pg_current_xact_id",
        "pg_current_snapshot",
        "ts_rewrite",
        "isnan",
    ] {
        let mut s = base_select("room");
        s.filter = Some(gt_zero(func(trap, Vec::new())));
        assert_eq!(
            compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap_err(),
            ProbeSkipReason::VolatileFunction(trap.to_owned())
        );
    }

    // 4) SRFs in Expr::Func return ProbeSkipReason::SetReturningExpr.
    for srf_name in [
        "unnest",
        "jsonb_array_elements_text",
        "json_each",
        "jsonb_object_keys",
        "jsonb_path_query",
        "regexp_matches",
        "regexp_split_to_table",
    ] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![func(srf_name, vec![col(Some("room"), "notes")]), txt_p("x")],
            ),
            alias: Some("v".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap_err();
        assert_eq!(err, ProbeSkipReason::SetReturningExpr(srf_name.to_owned()));
        assert_eq!(err.to_string(), format!("set_returning_expr:{srf_name}"));
    }

    // 5) Uncataloged / user-defined functions are rejected as VolatileFunction.
    for fn_name in ["pub_fn", "public.pub_fn", "app.rank_room"] {
        let mut s = base_select("room");
        s.items = vec![SelectItem::Expr {
            expr: func(fn_name, vec![col(Some("room"), "name")]),
            alias: Some("v".into()),
        }];
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(s)), schema).unwrap_err();
        assert_eq!(err, ProbeSkipReason::VolatileFunction(fn_name.to_owned()));
    }
}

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
