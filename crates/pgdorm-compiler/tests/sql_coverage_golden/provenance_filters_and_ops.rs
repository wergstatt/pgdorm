//! Shortcut updates, annotated table filters, JSONB, and custom operator tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, BinOp, DmlOrigin, Expr, ExprOrigin,
    FuncExpr, FuncName, JoinClause, JoinCondition, JoinKind, ProbeSkipReason, QueryAst,
    SchemaNullability, SelectColumn, SelectItem, SqlBranchKind, TableFilterKind, UpdateStmt,
    UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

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
