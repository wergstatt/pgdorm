//! Prepared slot substitution, EXCLUDED rewriting, and bind deduplication tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, compile_select, finalize_probe_hits,
    BinOp, CteDef, CteMaterialized, CteSearch, DeleteStmt, Expr, ExtractField, FuncExpr, FuncName,
    GroupByItem, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, JoinClause,
    JoinCondition, JoinKind, LockMode, MergeAction, MergeClause, MergeMatchKind,
    MergeReturningItem, MergeSource, MergeStmt, OnConflict, OnConflictAction, OrderBy,
    ProbeSkipReason, QueryAst, ReturningItem, SearchOrder, SelectItem, SetOpKind, SetOpStmt,
    SqlBranchKind, UnnestTable, UpdateStmt, UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn prepared_slot_substitution_and_extra_expression_variants() {
    let schema = dorm_schema();
    // Prepared query with ParamSlot + EqAnySlot + Between + Cast + Extract + AtTimeZone + Collate + Tuple
    let mut stmt = base_select("room");
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::Between {
            expr: Box::new(col(Some("room"), "capacity")),
            low: Box::new(Expr::ParamSlot {
                name: "lo".into(),
                pg_type: PgType::Int4,
            }),
            high: Box::new(Expr::Cast {
                expr: Box::new(Expr::ParamSlot {
                    name: "hi".into(),
                    pg_type: PgType::Int4,
                }),
                pg_type: PgType::Int4,
            }),
            negated: false,
        }),
        op: BinOp::And,
        right: Box::new(Expr::EqAnySlot {
            expr: Box::new(Expr::Collate {
                expr: Box::new(col(Some("room"), "name")),
                collation: "C".into(),
            }),
            name: "names".into(),
            elem_type: PgType::Text,
        }),
    });
    stmt.items.push(SelectItem::Expr {
        expr: Expr::Extract {
            field: ExtractField::Hour,
            source: Box::new(Expr::AtTimeZone {
                expr: Box::new(func("now", Vec::new())),
                tz: Box::new(Expr::Param {
                    value: Value::Text("UTC".into()),
                    pg_type: PgType::Text,
                }),
            }),
        },
        alias: Some("hr".into()),
    });
    stmt.items.push(SelectItem::Expr {
        expr: Expr::Tuple(vec![
            col(Some("room"), "room_id"),
            col(Some("room"), "capacity"),
        ]),
        alias: None,
    });

    let mut slots = HashMap::new();
    slots.insert("lo".into(), Value::Int4(2));
    slots.insert("hi".into(), Value::Int4(10));
    slots.insert(
        "names".into(),
        Value::Array(PgType::Text, vec![Value::Text("A".into())]),
    );
    let probe =
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(stmt)), &schema, &slots)
            .unwrap();
    let pq = probe.probe_query.as_ref().unwrap();
    assert!(pq.param_slots.iter().all(Option::is_none));
    assert!(pq.params.contains(&Value::Int4(2)));
    assert!(pq.params.contains(&Value::Int4(10)));

    // Also test InsertValue::ParamSlot + targetless InsertMany + InsertFromSelect targeted + VALUES InsertMany
    let ins_slot = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into()],
        values: vec![InsertValue::ParamSlot("id".into(), PgType::Int8)],
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let mut islots = HashMap::new();
    islots.insert("id".into(), Value::Int8(42));
    let p_is = compile_coverage_probe_with_slots(&ins_slot, &schema, &islots).unwrap();
    assert_eq!(p_is.static_attempted_rows, Some(1));
    assert_eq!(
        finalize_probe_hits(&p_is, &[], Some(0), None),
        vec![false, true]
    );

    // InsertMany VALUES fallback (array column + omitted default) with targeted ON CONFLICT DO SELECT
    let ins_many_vals = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "tags".into()],
        column_types: vec![PgType::Int8, PgType::Array(Box::new(PgType::Text))],
        column_arrays: vec![
            vec![Value::Int8(1), Value::Int8(2)],
            vec![
                Value::Array(PgType::Text, vec![Value::Text("a".into())]),
                Value::Null,
            ],
        ],
        column_defaults: vec![None, Some((vec![true, false], None))],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoSelect {
                lock: Some(LockMode::ForUpdate),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_imv = compile_coverage_probe(&ins_many_vals, &schema).unwrap();
    assert!(p_imv.probe_query.as_ref().unwrap().sql.contains("VALUES"));

    // InsertFromSelect targeted ON CONFLICT DO UPDATE (no WHERE)
    let ins_sel_t = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "name".into(),
                    UpdateValue::Expr(Expr::Excluded("name".into())),
                )],
                where_clause: None,
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_ist = compile_coverage_probe(&ins_sel_t, &schema).unwrap();
    assert!(p_ist.probe_query.as_ref().unwrap().sql.contains("_cov_dup"));

    // Branchless SELECT -> probe_query is None, branches empty!
    let branchless =
        compile_coverage_probe(&QueryAst::Select(Box::new(base_select("room"))), &schema).unwrap();
    assert!(branchless.branches.is_empty());
    assert!(branchless.probe_query.is_none());
}

#[test]
fn slot_substitution_excluded_rewriting_and_stage_edge_cases() {
    let schema = dorm_schema();
    let mut slots = HashMap::new();
    slots.insert("p".into(), Value::Int4(7));
    slots.insert("txt".into(), Value::Text("hi".into()));
    slots.insert(
        "arr".into(),
        Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]),
    );

    let p_slot = || Expr::ParamSlot {
        name: "p".into(),
        pg_type: PgType::Int4,
    };
    let complex_expr = Expr::Binary {
        left: Box::new(Expr::Case {
            whens: vec![(
                Expr::IsBool {
                    expr: Box::new(Expr::Not(Box::new(Expr::IsNull(Box::new(Expr::EqAny {
                        expr: Box::new(col(Some("room"), "capacity")),
                        elem_type: PgType::Int4,
                        values: vec![Value::Int4(1)],
                    }))))),
                    expected: true,
                    negated: false,
                },
                Expr::NeAll {
                    expr: Box::new(col(Some("room"), "capacity")),
                    elem_type: PgType::Int4,
                    values: vec![Value::Int4(9)],
                },
            )],
            else_expr: Some(Box::new(Expr::IsNotNull(Box::new(p_slot())))),
        }),
        op: BinOp::Or,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Exists {
                subquery: Box::new(base_select("booking")),
                negated: false,
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(Expr::InSubquery {
                    expr: Box::new(col(Some("room"), "room_id")),
                    subquery: Box::new(base_select("booking")),
                    negated: false,
                }),
                op: BinOp::And,
                right: Box::new(Expr::Binary {
                    left: Box::new(Expr::ScalarSubquery(Box::new(base_select("booking")))),
                    op: BinOp::Eq,
                    right: Box::new(p_slot()),
                }),
            }),
        }),
    };

    let mut sel = base_select("room");
    sel.items = vec![
        SelectItem::Distinct(Vec::new()),
        SelectItem::Expr {
            expr: func(
                "coalesce",
                vec![
                    col(Some("room"), "notes"),
                    Expr::ParamSlot {
                        name: "txt".into(),
                        pg_type: PgType::Text,
                    },
                ],
            ),
            alias: Some("n".into()),
        },
        SelectItem::Expr {
            expr: Expr::Func(Box::new(FuncExpr {
                name: FuncName::parse("count").unwrap(),
                args: vec![Expr::Star],
                distinct: false,
                order_by: Vec::new(),
                within_group: Vec::new(),
                filter: Some(Box::new(Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(p_slot()),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::IsNotNull(Box::new(col(Some("room"), "notes")))),
                })),
                over: None,
            })),
            alias: Some("c".into()),
        },
    ];
    sel.joins = vec![JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: "other_t".into(),
        alias: Some("o".into()),
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("o"), "room_id")),
        }),
        extra_filter: Some(Expr::Binary {
            left: Box::new(col(Some("o"), "x")),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    }];
    sel.filter = Some(complex_expr);
    sel.group_by = vec![
        GroupByItem::Expr(col(Some("room"), "room_id")),
        GroupByItem::Rollup(vec![col(Some("room"), "capacity")]),
        GroupByItem::Cube(vec![col(Some("room"), "name")]),
        GroupByItem::GroupingSets(vec![vec![col(Some("room"), "notes")]]),
    ];
    sel.having = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(func("count", vec![Expr::Star])),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
        op: BinOp::Or,
        right: Box::new(Expr::Binary {
            left: Box::new(func("sum", vec![col(Some("room"), "capacity")])),
            op: BinOp::Gt,
            right: Box::new(p_slot()),
        }),
    });
    sel.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(p_slot()),
    }];
    sel.limit = Some(5);

    assert!(
        compile_coverage_probe_with_slots(&QueryAst::Select(Box::new(sel)), &schema, &slots)
            .is_ok()
    );

    let mut lim_sel = base_select("room");
    lim_sel.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(p_slot()),
                },
                Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                },
            )],
            else_expr: Some(Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            })),
        },
        alias: Some("k".into()),
    }];
    lim_sel.limit = Some(3);
    assert!(compile_coverage_probe_with_slots(
        &QueryAst::Select(Box::new(lim_sel)),
        &schema,
        &slots
    )
    .is_ok());

    let mut unnest_sel = base_select("");
    unnest_sel.schema = None;
    unnest_sel.unnest_from = Some(UnnestTable {
        alias: "u".into(),
        columns: vec!["id".into()],
        column_types: vec![PgType::Int8],
        column_arrays: vec![vec![Value::Int8(1)]],
    });
    unnest_sel.joins = vec![JoinClause {
        kind: JoinKind::Right,
        schema: None,
        table: "rhs".into(),
        alias: Some("r".into()),
        condition: JoinCondition::None,
        extra_filter: Some(Expr::Binary {
            left: Box::new(col(Some("u"), "id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("r"), "id")),
        }),
        lateral_subquery: None,
        unnest: None,
        origin: None,
    }];
    assert!(compile_coverage_probe(&QueryAst::Select(Box::new(unnest_sel)), &schema).is_ok());

    let set_ast = QueryAst::SetOp(Box::new(SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(base_select("room"))),
        right: QueryAst::Select(Box::new(base_select("room"))),
        order_by: Vec::new(),
        limit: None,
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&set_ast, &schema, &slots).is_ok());

    let with_mat = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "m".into(),
            columns: Vec::new(),
            recursive: true,
            materialized: Some(CteMaterialized::Materialized),
            base: QueryAst::Select(Box::new(base_select("room"))),
            recursive_step: Some((false, QueryAst::Select(Box::new(base_select("m"))))),
            search: Some(CteSearch {
                order: SearchOrder::Depth,
                by_columns: vec!["room_id".into()],
                set_column: "seq".into(),
            }),
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(base_select("m"))),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&with_mat, &schema, &slots).is_ok());

    let excl_expr = Expr::Binary {
        left: Box::new(Expr::Between {
            expr: Box::new(Expr::Cast {
                expr: Box::new(Expr::Collate {
                    expr: Box::new(Expr::Excluded("name".into())),
                    collation: "C".into(),
                }),
                pg_type: PgType::Text,
            }),
            low: Box::new(Expr::Param {
                value: Value::Text("a".into()),
                pg_type: PgType::Text,
            }),
            high: Box::new(Expr::Param {
                value: Value::Text("z".into()),
                pg_type: PgType::Text,
            }),
            negated: false,
        }),
        op: BinOp::And,
        right: Box::new(Expr::Case {
            whens: vec![(
                Expr::IsBool {
                    expr: Box::new(Expr::Not(Box::new(Expr::IsNull(Box::new(
                        Expr::IsNotNull(Box::new(Expr::EqAny {
                            expr: Box::new(Expr::Excluded("room_id".into())),
                            elem_type: PgType::Int8,
                            values: vec![Value::Int8(1)],
                        })),
                    ))))),
                    expected: true,
                    negated: false,
                },
                Expr::NeAll {
                    expr: Box::new(Expr::Excluded("room_id".into())),
                    elem_type: PgType::Int8,
                    values: vec![Value::Int8(2)],
                },
            )],
            else_expr: Some(Box::new(Expr::Binary {
                left: Box::new(Expr::Tuple(vec![Expr::Extract {
                    field: ExtractField::Year,
                    source: Box::new(Expr::AtTimeZone {
                        expr: Box::new(func("now", Vec::new())),
                        tz: Box::new(Expr::Excluded("tz".into())),
                    }),
                }])),
                op: BinOp::IsDistinctFrom,
                right: Box::new(Expr::Tuple(vec![Expr::Param {
                    value: Value::Int4(2026),
                    pg_type: PgType::Int4,
                }])),
            })),
        }),
    };
    let ins_excl = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "name".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Expr(func(
                "coalesce",
                vec![
                    Expr::ParamSlot {
                        name: "txt".into(),
                        pg_type: PgType::Text,
                    },
                    Expr::Param {
                        value: Value::Text("d".into()),
                        pg_type: PgType::Text,
                    },
                ],
            )),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "name".into(),
                    UpdateValue::Expr(Expr::Excluded("name".into())),
                )],
                where_clause: Some(Box::new(excl_expr)),
            },
        }),
        returning: vec![ReturningItem::Expr {
            expr: p_slot(),
            alias: None,
        }],
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&ins_excl, &schema, &slots).is_ok());

    let im_tless = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into()],
        column_types: vec![PgType::Int8],
        column_arrays: vec![vec![Value::Int8(1), Value::Int8(2)]],
        column_defaults: Vec::new(),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_imt = compile_coverage_probe_with_slots(&im_tless, &schema, &slots).unwrap();
    assert_eq!(p_imt.static_attempted_rows, Some(2));

    let ifs_slots = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: None,
        returning: Vec::new(),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&ifs_slots, &schema, &slots).is_ok());

    let upd_s = QueryAst::Update(Box::new(UpdateStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        sets: vec![("capacity".into(), UpdateValue::Expr(p_slot()))],
        from: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Eq,
            right: Box::new(p_slot()),
        }),
        returning: Vec::new(),
        tag: None,
        origin: None,
    }));
    assert!(compile_coverage_probe_with_slots(&upd_s, &schema, &slots).is_ok());

    let del_s = QueryAst::Delete(Box::new(DeleteStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        table_alias: None,
        using: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Eq,
            right: Box::new(p_slot()),
        }),
        returning: Vec::new(),
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&del_s, &schema, &slots).is_ok());

    let merge_sel = QueryAst::Merge(Box::new(MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Select(Box::new(base_select("booking"))),
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: None,
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::DoNothing,
            },
        ],
        returning: vec![MergeReturningItem::Expr {
            expr: func("nullif", vec![col(Some("t"), "capacity"), p_slot()]),
            alias: Some("x".into()),
        }],
        tag: None,
    }));
    assert!(compile_coverage_probe_with_slots(&merge_sel, &schema, &slots).is_ok());

    assert_eq!(ProbeSkipReason::NoAst.to_string(), "no_ast");
    assert_eq!(SqlBranchKind::HavingClause.as_str(), "having_clause");
    assert_eq!(SqlBranchKind::AggFilterClause.as_str(), "agg_filter_clause");
}

#[test]
fn probe_deduplicates_repeated_binds_and_isolates_distinct_types() {
    let schema = dorm_schema();
    let mut sel = base_select("room");
    sel.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(None, "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(4),
                pg_type: PgType::Int4,
            }),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(None, "notes")),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Text("loft".into()),
                    pg_type: PgType::Text,
                }),
            }),
            op: BinOp::Or,
            right: Box::new(Expr::IsNotNull(Box::new(col(None, "notes")))),
        }),
    });

    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(sel)), &schema).unwrap();
    let pq = probe.probe_query.as_ref().unwrap();
    let placeholder_refs = pq.sql.matches('$').count();
    assert_eq!(placeholder_refs, 16);
    assert_eq!(pq.params.len(), 2);
    assert_eq!(pq.params, vec![Value::Int4(4), Value::Text("loft".into())]);
    assert_eq!(pq.param_types, vec![PgType::Int4, PgType::Text]);

    let mut typed_sel = base_select("room");
    let cmp_param = |col_name: &str, value: Value, pg_type: PgType| Expr::Binary {
        left: Box::new(col(None, col_name)),
        op: BinOp::Eq,
        right: Box::new(Expr::Param { value, pg_type }),
    };
    typed_sel.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(cmp_param("capacity", Value::Int4(1), PgType::Int4)),
            op: BinOp::And,
            right: Box::new(cmp_param("capacity", Value::Int8(1), PgType::Int8)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(cmp_param(
                "notes",
                Value::Text("english".into()),
                PgType::Text,
            )),
            op: BinOp::And,
            right: Box::new(cmp_param(
                "notes",
                Value::Text("english".into()),
                PgType::Regconfig,
            )),
        }),
    });
    let typed_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(typed_sel)), &schema).unwrap();
    let tpq = typed_probe.probe_query.as_ref().unwrap();
    assert_eq!(tpq.params.len(), 4);
    assert_eq!(
        tpq.param_types,
        vec![PgType::Int4, PgType::Int8, PgType::Text, PgType::Regconfig]
    );
    assert!(tpq.sql.matches('$').count() > tpq.params.len());

    let mut dup_sel = base_select("room");
    dup_sel.filter = Some(Expr::Binary {
        left: Box::new(cmp_param("capacity", Value::Int4(4), PgType::Int4)),
        op: BinOp::And,
        right: Box::new(cmp_param("capacity", Value::Int4(4), PgType::Int4)),
    });
    let prod_q = compile_select(&dup_sel);
    assert_eq!(prod_q.params.len(), 2);
    assert!(prod_q.sql.contains("$1") && prod_q.sql.contains("$2"));
}
