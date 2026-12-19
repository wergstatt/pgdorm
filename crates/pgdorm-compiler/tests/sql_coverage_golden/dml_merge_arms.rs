//! MERGE conditional fallthrough, CTE ON-never, and source alias tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, BinOp, CteDef, Expr, InsertStmt,
    InsertValue, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource,
    MergeStmt, MergeValue, ProbeSkipReason, QueryAst, ReturningItem, SchemaNullability,
    SelectColumn, SelectItem, SelectStmt, SqlBranchKind, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn merge_conditional_fallthrough_and_not_matched_by_source_full_outer_probes() {
    let schema = dorm_schema();
    let i32_p = |v: i32| Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // Conditional WHEN MATCHED + WHEN NOT MATCHED + WHEN NOT MATCHED BY SOURCE (with fallthroughs & RETURNING).
    let merge = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("dorm".into()),
            table: "room_stage".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: Some(Expr::Binary {
                    left: Box::new(col(Some("room_stage"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Update {
                    sets: vec![("capacity".into(), MergeValue::SourceCol("capacity".into()))],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: Some(Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room_stage"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::IsNotNull(Box::new(col(Some("room_stage"), "name")))),
                }),
                action: MergeAction::Insert {
                    columns: vec![
                        ("room_id".into(), MergeValue::SourceCol("room_id".into())),
                        ("capacity".into(), MergeValue::SourceCol("capacity".into())),
                    ],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: Some(Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Delete,
            },
        ],
        returning: vec![MergeReturningItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(func("merge_action", vec![])),
                        op: BinOp::Eq,
                        right: Box::new(txt_p("DELETE")),
                    },
                    txt_p("gone"),
                )],
                else_expr: Some(Box::new(txt_p("kept"))),
            },
            alias: Some("act".into()),
        }],
        tag: None,
    };
    let probe = compile_coverage_probe(&QueryAst::Merge(Box::new(merge)), &schema).unwrap();
    let sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(sql.contains("SELECT true AS _cov_sp, _ms.* FROM"), "{sql}");
    assert!(sql.contains("FULL OUTER JOIN"), "{sql}");
    let outcomes: Vec<&str> = probe
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::MergeArm)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(
        outcomes,
        vec![
            "clause[0]:matched",
            "clause[1]:unmatched",
            "clause[2]:not_matched_by_source",
            "matched_fallthrough",
            "unmatched_fallthrough",
            "not_matched_by_source_fallthrough",
        ]
    );
    // Unconditional catch-all suppresses fallthrough.
    let merge_catchall = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("dorm".into()),
            table: "room_stage".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: Some(Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(0)),
                }),
                action: MergeAction::Delete,
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: None,
                action: MergeAction::DoNothing,
            },
        ],
        returning: Vec::new(),
        tag: None,
    };
    let p_ca = compile_coverage_probe(&QueryAst::Merge(Box::new(merge_catchall)), &schema).unwrap();
    assert!(p_ca
        .branches
        .iter()
        .all(|b| b.outcome != "not_matched_by_source_fallthrough"));
}

#[test]
fn merge_cte_on_never_and_source_returning_probe_and_writable_cte_skip() {
    let schema = dorm_schema();

    // 1) Read-only CTE -> MERGE USING cte AS s ON FALSE RETURNING t.room_id, s.code
    let src_sel = base_select("guest");
    let merge_cte = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Cte("input_rows".into()),
        on: vec![],
        on_never: true,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::NotMatchedByTarget,
            condition: Some(Expr::Binary {
                left: Box::new(col(Some("input_rows"), "capacity")),
                op: BinOp::Gt,
                right: Box::new(Expr::ParamSlot {
                    name: "min_cap".into(),
                    pg_type: PgType::Int4,
                }),
            }),
            action: MergeAction::Insert {
                columns: vec![("capacity".into(), MergeValue::SourceCol("capacity".into()))],
            },
        }],
        returning: vec![
            MergeReturningItem::TargetCol("room_id".into()),
            MergeReturningItem::SourceCol("source_key".into()),
        ],
        tag: None,
    };
    let with_ro = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "input_rows".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(src_sel)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_cte.clone())),
        tag: None,
    }));
    let slots = HashMap::from([("min_cap".into(), Value::Int4(2))]);
    let probe = compile_coverage_probe_with_slots(&with_ro, &schema, &slots).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("SELECT * FROM input_rows AS _ms"),
        "{probe_sql}"
    );
    assert!(
        probe_sql.contains("LEFT JOIN dorm.room AS t ON FALSE"),
        "{probe_sql}"
    );
    assert!(probe_sql.contains("s.capacity > $1"), "{probe_sql}");
    assert_golden_snapshot!("cov_merge_cte_on_never_probe", probe_sql);

    // 2) Writable CTE -> MERGE USING cte AS s ON FALSE skips cleanly as WritableCte.
    let ins_base = InsertStmt {
        schema: Some("dorm".into()),
        table: "guest".into(),
        columns: vec!["email".into()],
        values: vec![InsertValue::Param(
            Value::Text("a@dorm.io".into()),
            PgType::Text,
        )],
        on_conflict: None,
        returning: vec![ReturningItem::Column("guest_id".into())],
        tag: None,
    };
    let with_writable = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "input_rows".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Insert(Box::new(ins_base)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_cte)),
        tag: None,
    }));
    assert_eq!(
        compile_coverage_probe(&with_writable, &schema).unwrap_err(),
        ProbeSkipReason::WritableCte
    );
}

#[test]
fn merge_on_never_skips_target_filter_and_preserves_same_name_source_alias() {
    let schema = SchemaNullability::from_not_null([
        ("dorm.room".into(), vec!["room_id".into(), "active".into()]),
        ("staging.room".into(), vec!["room_id".into()]),
    ]);
    let eq_bool = |lhs: Expr, v: bool| Expr::Binary {
        left: Box::new(lhs),
        op: BinOp::Eq,
        right: Box::new(Expr::Param {
            value: Value::Bool(v),
            pg_type: PgType::Bool,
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

    // 1) MERGE ON FALSE with target_filter: skips target_filter stage and omits AND (<tf>).
    let merge_on_never_tf = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Cte("room".into()),
        on: vec![],
        on_never: true,
        target_filter: Some(eq_bool(col(Some("t"), "active"), true)),
        clauses: vec![MergeClause {
            kind: MergeMatchKind::NotMatchedByTarget,
            condition: Some(gt_i32(col(Some("s"), "capacity"), 0)),
            action: MergeAction::Insert {
                columns: vec![("capacity".into(), MergeValue::SourceCol("capacity".into()))],
            },
        }],
        returning: vec![MergeReturningItem::TargetCol("room_id".into())],
        tag: None,
    };
    let with_same_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "room".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(SelectStmt {
                schema: Some("dorm".into()),
                table: "room".into(),
                table_alias: None,
                is_cte_ref: false,
                unnest_from: None,
                from_source: None,
                items: vec![SelectItem::Column(SelectColumn {
                    table: None,
                    name: "capacity".into(),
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
            })),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Merge(Box::new(merge_on_never_tf)),
        tag: None,
    }));
    let probe = compile_coverage_probe(&with_same_cte, &schema).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        !probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::JoinPredicate),
        "on_never must skip target_filter JoinPredicate stage: {:?}",
        probe.branches
    );
    assert!(
        probe_sql.contains("LEFT JOIN dorm.room AS t ON FALSE"),
        "on_never must emit ON FALSE:\n{probe_sql}"
    );
    assert!(
        !probe_sql.contains("ON FALSE AND"),
        "on_never must not append AND (<tf>) after ON FALSE:\n{probe_sql}"
    );
    // CTE "room" aliased as "s" is shadowed (not falling back to dorm.room), so s.capacity is nullable.
    assert!(
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"),
        "same-name CTE source alias `s` must shadow physical table nullability: {:?}",
        probe.branches
    );

    // 2) Cross-schema same-table-name MERGE: staging.room -> dorm.room preserves src_schema on `s`.
    let merge_cross_schema = MergeStmt {
        target_schema: Some("dorm".into()),
        target_table: "room".into(),
        source: MergeSource::Table {
            schema: Some("staging".into()),
            table: "room".into(),
            is_temp: false,
        },
        on: vec![("room_id".into(), "room_id".into())],
        on_never: false,
        target_filter: None,
        clauses: vec![MergeClause {
            kind: MergeMatchKind::Matched,
            // `active` is NOT NULL on dorm.room (t) but NULLABLE on staging.room (s).
            condition: Some(eq_bool(col(Some("s"), "active"), true)),
            action: MergeAction::DoNothing,
        }],
        returning: vec![],
        tag: None,
    };
    let probe_cs =
        compile_coverage_probe(&QueryAst::Merge(Box::new(merge_cross_schema)), &schema).unwrap();
    assert!(
        probe_cs
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"),
        "cross-schema source alias `s` must use staging.room nullability (active nullable): {:?}",
        probe_cs.branches
    );
}
