//! Transparent AST provenance, shortcut annotations, JSONB, and custom operator tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, compile_select, finalize_probe_hits,
    BinOp, DmlOrigin, Expr, ExprOrigin, FuncExpr, FuncName, JoinClause, JoinCondition, JoinKind,
    JoinOrigin, ProbeSkipReason, QueryAst, ReturningItem, SchemaNullability, SelectColumn,
    SelectItem, SetOpKind, SetOpStmt, SqlBranchKind, TableFilterKind, UpdateStmt, UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn transparent_ast_provenance_seek_table_filter_and_dml() {
    let schema = dorm_schema();
    let eq_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };
    let gt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };
    let lt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Lt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };

    // 1) Transparency: Expr::Annotated produces byte-identical SQL and ShapeHash.
    let seek_raw = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Ge,
            right: Box::new(Expr::Param {
                value: Value::Int4(4),
                pg_type: PgType::Int4,
            }),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(gt_i32(col(Some("room"), "capacity"), 4)),
            op: BinOp::Or,
            right: Box::new(lt_i32(col(Some("room"), "room_id"), 99)),
        }),
    };
    let mut sel_plain = base_select("room");
    sel_plain.filter = Some(seek_raw.clone());
    let mut sel_seek = base_select("room");
    sel_seek.filter = Some(Expr::Annotated {
        expr: Box::new(seek_raw),
        origin: ExprOrigin::SeekCursor,
    });
    let q_plain = compile_select(&sel_plain);
    let q_seek = compile_select(&sel_seek);
    assert_eq!(q_plain.sql, q_seek.sql);
    assert_eq!(q_plain.shape_hash, q_seek.shape_hash);
    assert_eq!(
        sel_seek.filter.as_ref().unwrap().referenced_tables(),
        vec!["room"]
    );

    // 2) SeekCursor collapses multi-column tie-breaker tree from 8 branches -> 2.
    let p_plain = compile_coverage_probe(&QueryAst::Select(Box::new(sel_plain)), &schema).unwrap();
    let p_seek = compile_coverage_probe(&QueryAst::Select(Box::new(sel_seek)), &schema).unwrap();
    assert_eq!(p_plain.branches.len(), 8);
    assert_eq!(p_seek.branches.len(), 2);
    assert_eq!(p_seek.branches[0].kind, SqlBranchKind::SeekCursor);
    assert_eq!(p_seek.branches[0].outcome, "kept");
    assert_eq!(p_seek.branches[0].origin.as_deref(), Some("seek_cursor"));
    assert_eq!(p_seek.branches[1].outcome, "filtered_out");

    // 3) TableFilter (DefaultFilter + StiDiscriminator) tags rollup_key cleanly.
    let mut sel_tf = base_select("room");
    sel_tf.filter = Some(Expr::Binary {
        left: Box::new(Expr::Annotated {
            expr: Box::new(gt_i32(col(Some("room"), "capacity"), 0)),
            origin: ExprOrigin::TableFilter {
                table_key: "dorm.room".into(),
                kind: TableFilterKind::DefaultFilter,
            },
        }),
        op: BinOp::And,
        right: Box::new(Expr::Annotated {
            expr: Box::new(eq_i32(col(Some("room"), "room_id"), 1)),
            origin: ExprOrigin::TableFilter {
                table_key: "dorm.room".into(),
                kind: TableFilterKind::StiDiscriminator,
            },
        }),
    });
    let p_tf = compile_coverage_probe(&QueryAst::Select(Box::new(sel_tf)), &schema).unwrap();
    assert!(p_tf.branches.iter().any(|b| {
        b.origin.as_deref() == Some("default_filter")
            && b.rollup_key.as_deref() == Some("table_filter:dorm.room:default_filter")
    }));
    assert!(p_tf.branches.iter().any(|b| {
        b.origin.as_deref() == Some("sti_discriminator")
            && b.rollup_key.as_deref() == Some("table_filter:dorm.room:sti_discriminator")
    }));

    // 4) OptimisticLock UPDATE drops from 8 branches -> 2 (`optimistic_lock:matched` / `conflict`).
    let opt_lock_pred = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(eq_i32(col(None, "xmin"), 123)),
            op: BinOp::And,
            right: Box::new(eq_i32(col(None, "room_id"), 1)),
        }),
        origin: ExprOrigin::OptimisticLock,
    };
    let upd_opt = UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "capacity".into(),
            UpdateValue::Param(Value::Int4(5), PgType::Int4),
        )],
        from: vec![],
        filter: Some(opt_lock_pred),
        returning: vec![ReturningItem::Column("room_id".into())],
        tag: None,
        origin: Some(DmlOrigin::OptimisticLockUpdate),
    };
    let p_opt = compile_coverage_probe(&QueryAst::Update(Box::new(upd_opt)), &schema).unwrap();
    assert_eq!(p_opt.branches.len(), 2, "{:?}", p_opt.branches);
    assert_eq!(p_opt.branches[0].kind, SqlBranchKind::OptimisticLock);
    assert_eq!(p_opt.branches[0].outcome, "matched");
    assert_eq!(p_opt.branches[0].origin.as_deref(), Some("optimistic_lock"));
    assert_eq!(p_opt.branches[1].outcome, "conflict");
    assert!(p_opt.probe_query.is_none());
    assert_eq!(
        finalize_probe_hits(&p_opt, &[], Some(1), None),
        vec![true, false]
    );
    assert_eq!(
        finalize_probe_hits(&p_opt, &[], Some(0), None),
        vec![false, true]
    );
}

#[test]
fn transparent_ast_provenance_include_knn_and_semi_join() {
    let schema = dorm_schema();
    let gt_i32 = |lhs: Expr, v: i32| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Gt,
        right: Box::new(Expr::Param {
            value: Value::Int4(v),
            pg_type: PgType::Int4,
        }),
    };

    // 1) Include: 1 IncludeChildren decision (2 branches) + user where only (skips correlation & coalesce).
    let corr_inc = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        origin: ExprOrigin::SemiJoinCorrelation,
    };
    let mut inc_inner = base_select("booking");
    inc_inner.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![
                func("jsonb_agg", vec![col(Some("booking"), "booking_id")]),
                func("jsonb_build_array", vec![]),
            ],
        ),
        alias: Some("items".into()),
    }];
    inc_inner.filter = Some(corr_inc.clone());
    let mut sel_inc = base_select("room");
    sel_inc.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: Some("_inc_booking".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(inc_inner.clone())))),
        unnest: None,
        origin: Some(JoinOrigin::Include),
    });
    let p_inc = compile_coverage_probe(&QueryAst::Select(Box::new(sel_inc)), &schema).unwrap();
    assert_eq!(p_inc.branches.len(), 2, "{:?}", p_inc.branches);
    assert_eq!(p_inc.branches[0].kind, SqlBranchKind::IncludeChildren);
    assert_eq!(p_inc.branches[0].outcome, "has_children");
    assert_eq!(p_inc.branches[0].origin.as_deref(), Some("include"));
    assert_eq!(p_inc.branches[1].outcome, "empty");

    // Include with user where emits IncludeChildren (2) + user where (2) = 4 branches.
    inc_inner.filter = Some(Expr::Binary {
        left: Box::new(corr_inc),
        op: BinOp::And,
        right: Box::new(gt_i32(col(Some("booking"), "booking_id"), 10)),
    });
    let mut sel_inc_where = base_select("room");
    sel_inc_where.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: Some("_inc_booking".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(inc_inner)))),
        unnest: None,
        origin: Some(JoinOrigin::Include),
    });
    let p_inc_w =
        compile_coverage_probe(&QueryAst::Select(Box::new(sel_inc_where)), &schema).unwrap();
    assert_eq!(p_inc_w.branches.len(), 4, "{:?}", p_inc_w.branches);

    // 2) KnnJoin drops UNION ALL + <=/> explosion to just 2 JoinMatch branches.
    let make_knn_arm = |op: BinOp| {
        let corr = Expr::Annotated {
            expr: Box::new(Expr::Binary {
                left: Box::new(col(Some("booking"), "room_id")),
                op,
                right: Box::new(col(Some("room"), "room_id")),
            }),
            origin: ExprOrigin::SemiJoinCorrelation,
        };
        let mut arm = base_select("booking");
        arm.filter = Some(corr);
        arm
    };
    let knn_union = QueryAst::SetOp(Box::new(SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(make_knn_arm(BinOp::Le))),
        right: QueryAst::Select(Box::new(make_knn_arm(BinOp::Gt))),
        order_by: vec![],
        limit: Some(1),
        tag: None,
    }));
    let mut sel_knn = base_select("room");
    sel_knn.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("booking".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(knn_union)),
        unnest: None,
        origin: Some(JoinOrigin::KnnJoin),
    });
    let p_knn = compile_coverage_probe(&QueryAst::Select(Box::new(sel_knn)), &schema).unwrap();
    assert_eq!(p_knn.branches.len(), 2, "{:?}", p_knn.branches);
    assert_eq!(p_knn.branches[0].kind, SqlBranchKind::JoinMatch);
    assert_eq!(p_knn.branches[0].origin.as_deref(), Some("knn_join"));

    // 3) SemiJoin with synthesized correlation emits ONLY 2 EXISTS branches (true / false).
    let mut semi_sub = base_select("booking");
    semi_sub.filter = Some(Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(Some("booking"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("room"), "room_id")),
        }),
        origin: ExprOrigin::SemiJoinCorrelation,
    });
    let mut sel_semi = base_select("room");
    sel_semi.filter = Some(Expr::Exists {
        subquery: Box::new(semi_sub),
        negated: false,
    });
    let p_semi = compile_coverage_probe(&QueryAst::Select(Box::new(sel_semi)), &schema).unwrap();
    assert_eq!(p_semi.branches.len(), 2, "{:?}", p_semi.branches);
    assert_eq!(p_semi.branches[0].kind, SqlBranchKind::WherePredicate);
}

#[test]
fn provenance_enum_roundtrips_and_shortcut_annotations() {
    use pgdorm_compiler::{compile_ddl_expr, BuiltinKind};

    // 1) Provenance & BuiltinKind key roundtrips + DDL transparency.
    assert_eq!(
        TableFilterKind::from_key("default_filter"),
        Some(TableFilterKind::DefaultFilter)
    );
    assert_eq!(
        TableFilterKind::from_key("sti_discriminator"),
        Some(TableFilterKind::StiDiscriminator)
    );
    assert_eq!(TableFilterKind::from_key("other"), None);
    assert_eq!(ExprOrigin::SeekCursor.as_str(), "seek_cursor");
    assert_eq!(
        ExprOrigin::SemiJoinCorrelation.as_str(),
        "semi_join_correlation"
    );
    assert_eq!(ExprOrigin::OptimisticLock.as_str(), "optimistic_lock");
    assert_eq!(ExprOrigin::ShortcutPkMatch.as_str(), "shortcut_pk_match");
    assert_eq!(ExprOrigin::SeekCursor.rollup_key(), None);
    for (k, v) in [
        ("include", JoinOrigin::Include),
        ("asof_join", JoinOrigin::AsofJoin),
        ("knn_join", JoinOrigin::KnnJoin),
    ] {
        assert_eq!(JoinOrigin::from_key(k), Some(v));
        assert_eq!(v.as_str(), k);
    }
    assert_eq!(JoinOrigin::from_key("other"), None);
    for (k, v) in [
        ("shortcut_update_by_pk", DmlOrigin::ShortcutUpdateByPk),
        ("optimistic_lock_update", DmlOrigin::OptimisticLockUpdate),
    ] {
        assert_eq!(DmlOrigin::from_key(k), Some(v));
        assert_eq!(v.as_str(), k);
    }
    assert_eq!(DmlOrigin::from_key("other"), None);
    for (k, v) in [
        ("scalar", BuiltinKind::Scalar),
        ("aggregate", BuiltinKind::Aggregate),
        ("window", BuiltinKind::Window),
        ("set_returning", BuiltinKind::SetReturning),
    ] {
        assert_eq!(BuiltinKind::from_key(k), Some(v));
    }
    assert_eq!(BuiltinKind::from_key("unknown"), None);

    let ann_ddl = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(None, "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            }),
        }),
        origin: ExprOrigin::ShortcutPkMatch,
    };
    assert_eq!(compile_ddl_expr(&ann_ddl).unwrap(), "capacity > 0");
}

#[test]
fn shortcut_update_and_annotated_select_table_filter_branches() {
    // ShortcutUpdateByPk + ShortcutPkMatch + OptimisticLock in SELECT + TableFilter standalone & in CASE.
    let schema = dorm_schema();
    let pk_match = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(None, "room_id")),
            op: BinOp::Eq,
            right: Box::new(Expr::ParamSlot {
                name: "rid".into(),
                pg_type: PgType::Int8,
            }),
        }),
        origin: ExprOrigin::ShortcutPkMatch,
    };
    let tf_filter = Expr::Annotated {
        expr: Box::new(Expr::Binary {
            left: Box::new(col(None, "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            }),
        }),
        origin: ExprOrigin::TableFilter {
            table_key: "dorm.room".into(),
            kind: TableFilterKind::DefaultFilter,
        },
    };
    let upd_sc = UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![(
            "capacity".into(),
            UpdateValue::Param(Value::Int4(3), PgType::Int4),
        )],
        from: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(tf_filter.clone()),
            op: BinOp::And,
            right: Box::new(pk_match.clone()),
        }),
        returning: vec![],
        tag: None,
        origin: Some(DmlOrigin::ShortcutUpdateByPk),
    };
    let slots = HashMap::from([("rid".into(), Value::Int8(7))]);
    let p_sc =
        compile_coverage_probe_with_slots(&QueryAst::Update(Box::new(upd_sc)), &schema, &slots)
            .unwrap();
    assert!(p_sc
        .branches
        .iter()
        .any(|b| b.origin.as_deref() == Some("shortcut_update_by_pk")));
    assert!(p_sc
        .branches
        .iter()
        .any(|b| b.rollup_key.as_deref() == Some("table_filter:dorm.room:default_filter")));

    let mut sel_ann = base_select("room");
    sel_ann.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                tf_filter.clone(),
                Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                },
            )],
            else_expr: Some(Box::new(Expr::Annotated {
                expr: Box::new(func(
                    "coalesce",
                    vec![
                        col(Some("room"), "notes"),
                        Expr::Param {
                            value: Value::Text("x".into()),
                            pg_type: PgType::Text,
                        },
                    ],
                )),
                origin: ExprOrigin::TableFilter {
                    table_key: "dorm.room".into(),
                    kind: TableFilterKind::DefaultFilter,
                },
            })),
        },
        alias: Some("c".into()),
    }];
    sel_ann.filter = Some(Expr::Binary {
        left: Box::new(pk_match),
        op: BinOp::Or,
        right: Box::new(Expr::Annotated {
            expr: Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Int4(2),
                    pg_type: PgType::Int4,
                }),
            }),
            origin: ExprOrigin::OptimisticLock,
        }),
    });
    let p_ann =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(sel_ann)), &schema, &slots)
            .unwrap();
    assert!(p_ann
        .branches
        .iter()
        .any(|b| b.origin.as_deref() == Some("shortcut_pk_match")));
    assert!(p_ann
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::OptimisticLock));

    // Top-level standalone TableFilter clause.
    let mut sel_tf_only = base_select("room");
    sel_tf_only.filter = Some(tf_filter);
    let p_tf_only =
        compile_coverage_probe(&QueryAst::Select(Box::new(sel_tf_only)), &schema).unwrap();
    assert!(p_tf_only
        .branches
        .iter()
        .all(|b| b.rollup_key.as_deref() == Some("table_filter:dorm.room:default_filter")));
}

#[test]
fn probes_jsonb_nullability_custom_operators_and_from_function_sources() {
    use pgdorm_compiler::FromSource;

    let schema = SchemaNullability::from_not_null([(
        "core.room".into(),
        vec!["room_id".into(), "meta".into(), "embedding".into()],
    )]);
    let str_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };

    // 1) JSONB `->` / `->>` on a NOT NULL column can still yield NULL -> emits `unknown` branch.
    let mut sel_json_get = base_select("room");
    sel_json_get.schema = Some("core".into());
    sel_json_get.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "meta")),
            op: BinOp::JsonGetText,
            right: Box::new(str_p("tier")),
        }),
        op: BinOp::Eq,
        right: Box::new(str_p("vip")),
    });
    let p_get = compile_coverage_probe(&QueryAst::Select(Box::new(sel_json_get)), &schema).unwrap();
    assert!(
        p_get.branches.iter().any(|b| b.outcome == "unknown"),
        "JSONB ->> must retain unknown outcome even on NOT NULL column"
    );

    // 2) JSONB `?` and custom operator `<->` on NOT NULL columns omit impossible `unknown`.
    let mut sel_json_has = base_select("room");
    sel_json_has.schema = Some("core".into());
    sel_json_has.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "meta")),
            op: BinOp::JsonHasKey,
            right: Box::new(str_p("tier")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("room"), "embedding")),
                op: BinOp::custom("<->").unwrap(),
                right: Box::new(str_p("[0,1]")),
            }),
            op: BinOp::Lt,
            right: Box::new(i32_p(1)),
        }),
    });
    let p_has = compile_coverage_probe(&QueryAst::Select(Box::new(sel_json_has)), &schema).unwrap();
    assert!(!p_has.branches.iter().any(|b| b.outcome == "unknown"));

    // 3) Built-in SRF `FROM generate_series(...) AS g` is probeable (with slots, arg branches, and LEFT JOIN).
    let mut from_srf = base_select("");
    from_srf.schema = None;
    from_srf.from_source = Some(FromSource::Function {
        func: FuncExpr {
            name: FuncName::parse("generate_series").unwrap(),
            args: vec![
                func("coalesce", vec![Expr::Null, i32_p(1)]),
                Expr::ParamSlot {
                    name: "hi".into(),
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
    });
    from_srf.items = vec![SelectItem::Column(SelectColumn {
        table: None,
        name: "g".into(),
    })];
    from_srf.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("core".into()),
        table: "room".into(),
        alias: None,
        condition: JoinCondition::On(vec![(
            "g".into(),
            "g".into(),
            "room".into(),
            "room_id".into(),
        )]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    from_srf.filter = Some(Expr::Binary {
        left: Box::new(col(Some("g"), "g")),
        op: BinOp::Gt,
        right: Box::new(i32_p(2)),
    });
    let mut slots = HashMap::new();
    slots.insert("hi".into(), Value::Int4(5));
    let p_srf =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(from_srf)), &schema, &slots)
            .unwrap();
    let probe_sql = &p_srf.probe_query.as_ref().unwrap().sql;
    assert!(probe_sql.contains("FROM generate_series("));
    assert!(probe_sql.contains("AS g"));
    assert!(p_srf
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CoalesceArg));
    assert!(p_srf
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate));

    // 4) Unknown user/extension SRF in `FROM` is safely skipped as VolatileFunction.
    let mut from_unknown = base_select("");
    from_unknown.schema = None;
    from_unknown.from_source = Some(FromSource::Function {
        func: FuncExpr {
            name: FuncName::parse("my_custom_srf").unwrap(),
            args: vec![i32_p(1)],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        },
        alias: "x".into(),
    });
    assert_eq!(
        compile_coverage_probe(&QueryAst::Select(Box::new(from_unknown)), &schema).unwrap_err(),
        ProbeSkipReason::VolatileFunction("my_custom_srf".into())
    );
}
