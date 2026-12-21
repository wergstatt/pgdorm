//! MERGE conditional fallthrough, CTE ON-never, and source alias tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, BinOp, Expr, InsertStmt,
    InsertValue, MergeAction, MergeMatchKind, MergeReturningItem, MergeSource, ProbeSkipReason,
    QueryAst, ReturningItem, SchemaNullability, SqlBranchKind, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::common::{
    base_select as mk_select, bin, cte_def, merge_clause, merge_stmt, p_bool, p_i32, p_text, qcol,
    select_col, src_col,
};
use crate::helpers::{base_select, dorm_schema, func};

#[test]
fn merge_conditional_fallthrough_and_not_matched_by_source_full_outer_probes() {
    let schema = dorm_schema();
    let stage_src = MergeSource::Table {
        schema: Some("dorm".into()),
        table: "room_stage".into(),
        is_temp: false,
    };
    let mut merge = merge_stmt(
        Some("dorm"),
        "room",
        stage_src.clone(),
        &[("room_id", "room_id")],
        vec![
            merge_clause(
                MergeMatchKind::Matched,
                Some(bin(qcol("room_stage", "capacity"), BinOp::Gt, p_i32(0))),
                MergeAction::Update {
                    sets: vec![src_col("capacity")],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                Some(bin(
                    bin(qcol("room_stage", "capacity"), BinOp::Gt, p_i32(0)),
                    BinOp::And,
                    Expr::IsNotNull(Box::new(qcol("room_stage", "name"))),
                )),
                MergeAction::Insert {
                    columns: vec![src_col("room_id"), src_col("capacity")],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedBySource,
                Some(bin(qcol("room", "capacity"), BinOp::Eq, p_i32(0))),
                MergeAction::Delete,
            ),
        ],
    );
    merge.returning = vec![MergeReturningItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                bin(func("merge_action", vec![]), BinOp::Eq, p_text("DELETE")),
                p_text("gone"),
            )],
            else_expr: Some(Box::new(p_text("kept"))),
        },
        alias: Some("act".into()),
    }];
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
    let merge_catchall = merge_stmt(
        Some("dorm"),
        "room",
        stage_src,
        &[("room_id", "room_id")],
        vec![
            merge_clause(
                MergeMatchKind::NotMatchedBySource,
                Some(bin(qcol("room", "capacity"), BinOp::Eq, p_i32(0))),
                MergeAction::Delete,
            ),
            merge_clause(
                MergeMatchKind::NotMatchedBySource,
                None,
                MergeAction::DoNothing,
            ),
        ],
    );
    let p_ca = compile_coverage_probe(&QueryAst::Merge(Box::new(merge_catchall)), &schema).unwrap();
    assert!(p_ca
        .branches
        .iter()
        .all(|b| b.outcome != "not_matched_by_source_fallthrough"));
}

#[test]
fn merge_cte_on_never_and_source_returning_probe_and_writable_cte_skip() {
    let schema = dorm_schema();
    let mut merge_cte = merge_stmt(
        Some("dorm"),
        "room",
        MergeSource::Cte("input_rows".into()),
        &[],
        vec![merge_clause(
            MergeMatchKind::NotMatchedByTarget,
            Some(bin(
                qcol("input_rows", "capacity"),
                BinOp::Gt,
                Expr::ParamSlot {
                    name: "min_cap".into(),
                    pg_type: PgType::Int4,
                },
            )),
            MergeAction::Insert {
                columns: vec![src_col("capacity")],
            },
        )],
    );
    merge_cte.on_never = true;
    merge_cte.returning = vec![
        MergeReturningItem::TargetCol("room_id".into()),
        MergeReturningItem::SourceCol("source_key".into()),
    ];

    let with_ro = QueryAst::With(Box::new(WithStmt {
        ctes: vec![cte_def(
            "input_rows",
            QueryAst::Select(Box::new(base_select("guest"))),
        )],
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

    // Writable CTE -> MERGE USING cte AS s ON FALSE skips cleanly as WritableCte.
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
        ctes: vec![cte_def("input_rows", QueryAst::Insert(Box::new(ins_base)))],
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

    let mut merge_on_never_tf = merge_stmt(
        Some("dorm"),
        "room",
        MergeSource::Cte("room".into()),
        &[],
        vec![merge_clause(
            MergeMatchKind::NotMatchedByTarget,
            Some(bin(qcol("s", "capacity"), BinOp::Gt, p_i32(0))),
            MergeAction::Insert {
                columns: vec![src_col("capacity")],
            },
        )],
    );
    merge_on_never_tf.on_never = true;
    merge_on_never_tf.target_filter = Some(bin(qcol("t", "active"), BinOp::Eq, p_bool(true)));
    merge_on_never_tf.returning = vec![MergeReturningItem::TargetCol("room_id".into())];

    let mut cte_sel = mk_select(Some("dorm"), "room", &[]);
    cte_sel.items = vec![select_col(None, "capacity")];
    let with_same_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![cte_def("room", QueryAst::Select(Box::new(cte_sel)))],
        main: QueryAst::Merge(Box::new(merge_on_never_tf)),
        tag: None,
    }));
    let probe = compile_coverage_probe(&with_same_cte, &schema).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(!probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinPredicate));
    assert!(probe_sql.contains("LEFT JOIN dorm.room AS t ON FALSE"));
    assert!(!probe_sql.contains("ON FALSE AND"));
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    let merge_cross_schema = merge_stmt(
        Some("dorm"),
        "room",
        MergeSource::Table {
            schema: Some("staging".into()),
            table: "room".into(),
            is_temp: false,
        },
        &[("room_id", "room_id")],
        vec![merge_clause(
            MergeMatchKind::Matched,
            Some(bin(qcol("s", "active"), BinOp::Eq, p_bool(true))),
            MergeAction::DoNothing,
        )],
    );
    let probe_cs =
        compile_coverage_probe(&QueryAst::Merge(Box::new(merge_cross_schema)), &schema).unwrap();
    assert!(probe_cs
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));
}
