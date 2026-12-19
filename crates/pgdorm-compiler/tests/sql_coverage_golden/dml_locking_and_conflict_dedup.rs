//! Row-lock recursion, targetless RETURNING, and conflict dedup tests.

use pgdorm_compiler::{
    compile_coverage_probe, finalize_probe_hits, BinOp, Expr, InsertFromSelectStmt, InsertManyStmt,
    InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind, LockMode, OnConflict,
    OnConflictAction, OrderBy, ProbeTiming, QueryAst, ReturningItem, RowLock, RowLockWait,
    SetOpKind, SetOpStmt, SqlBranchKind, UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema};

#[test]
fn soundness_row_lock_recursion_targetless_returning_and_conflict_dedup() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 7) ast_has_row_lock recursion into EXISTS, IN subquery, ScalarSubquery, LATERAL, SetOp.
    let mut set_ob = SetOpStmt {
        op: SetOpKind::Union,
        left: QueryAst::Select(Box::new(base_select("room"))),
        right: QueryAst::Select(Box::new(base_select("room"))),
        order_by: vec![OrderBy {
            table: None,
            column: String::new(),
            expr: None,
            descending: false,
            nulls_first: false,
            nulls_last: false,
        }],
        limit: None,
        tag: None,
    };
    let mut locked_inner = base_select("booking");
    locked_inner.for_lock = Some(RowLock {
        mode: LockMode::ForShare,
        wait: RowLockWait::Wait,
        of_tables: Vec::new(),
    });
    let mut outer_exists = base_select("room");
    outer_exists.filter = Some(Expr::Exists {
        subquery: Box::new(locked_inner.clone()),
        negated: false,
    });
    assert!(
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_exists)), &schema)
            .unwrap()
            .has_row_lock
    );
    let mut outer_in = base_select("room");
    outer_in.filter = Some(Expr::InSubquery {
        expr: Box::new(col(Some("room"), "room_id")),
        subquery: Box::new(locked_inner.clone()),
        negated: false,
    });
    assert!(
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_in)), &schema)
            .unwrap()
            .has_row_lock
    );
    let mut outer_lat = base_select("room");
    outer_lat.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("lat".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(locked_inner.clone())))),
        unnest: None,
        origin: None,
    });
    assert!(
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_lat)), &schema)
            .unwrap()
            .has_row_lock
    );
    set_ob.order_by[0].expr = Some(Expr::ScalarSubquery(Box::new(locked_inner)));
    assert!(
        compile_coverage_probe(&QueryAst::SetOp(Box::new(set_ob)), &schema)
            .unwrap()
            .has_row_lock
    );

    // 8) Targetless ON CONFLICT DO NOTHING RETURNING <expr> (Insert, InsertMany, InsertFromSelect)
    //    extracts RETURNING branches and gates them on rows_affected > 0!
    let ret_case = vec![ReturningItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(col(Some("room"), "capacity")),
                    op: BinOp::Gt,
                    right: Box::new(i32_p(4)),
                },
                txt_p("big"),
            )],
            else_expr: Some(Box::new(txt_p("small"))),
        },
        alias: Some("sz".into()),
    }];
    let ins_tl = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["name".into(), "capacity".into()],
        values: vec![
            InsertValue::Param(Value::Text("A".into()), PgType::Text),
            InsertValue::Param(Value::Int4(8), PgType::Int4),
        ],
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: ret_case.clone(),
        tag: None,
    }));
    let p_ins_tl = compile_coverage_probe(&ins_tl, &schema).unwrap();
    assert!(p_ins_tl
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));
    // Inserted (rows_affected = 1): RETURNING CaseArm hit is preserved!
    let hits_ok = finalize_probe_hits(&p_ins_tl, &[true, false], Some(1), None);
    assert_eq!(hits_ok, vec![true, false, true, false]);
    // Conflicted (rows_affected = 0): GateOnRowsAffected zeroes RETURNING CaseArm hit!
    let hits_skip = finalize_probe_hits(&p_ins_tl, &[true, false], Some(0), None);
    assert_eq!(hits_skip, vec![false, false, false, true]);
    // Main DML errored (rows_affected = None): SQL hits are salvaged and result_derived skipped!
    let hits_err = finalize_probe_hits(&p_ins_tl, &[true, false], None, None);
    assert_eq!(hits_err, vec![true, false, false, false]);

    let ins_many_tl = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["name".into(), "capacity".into()],
        column_types: vec![PgType::Text, PgType::Int4],
        column_arrays: vec![vec![Value::Text("A".into())], vec![Value::Int4(8)]],
        column_defaults: Vec::new(),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: ret_case.clone(),
        tag: None,
    }));
    let p_im_tl = compile_coverage_probe(&ins_many_tl, &schema).unwrap();
    assert!(p_im_tl
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));
    assert!(p_im_tl.probe_query.is_some());

    let ins_sel_tl = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["name".into(), "capacity".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: Some(OnConflict {
            target_columns: Vec::new(),
            action: OnConflictAction::DoNothing,
        }),
        returning: ret_case,
        tag: None,
    }));
    let p_is_tl = compile_coverage_probe(&ins_sel_tl, &schema).unwrap();
    assert!(p_is_tl.needs_attempted_count);
    assert!(p_is_tl
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));

    // 9) ON CONFLICT DO UPDATE WHERE dedup: nullable single-atom emits only `unknown`;
    //    compound WHERE emits predicates without duplicate WhereClause.
    let ins_oc_null = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "notes".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Text("x".into()), PgType::Text),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "notes".into(),
                    UpdateValue::Param(Value::Text("y".into()), PgType::Text),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(col(Some("room"), "notes")),
                    op: BinOp::Ne,
                    right: Box::new(Expr::Excluded("notes".into())),
                })),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_oc_null = compile_coverage_probe(&ins_oc_null, &schema).unwrap();
    let wp_outcomes: Vec<&str> = p_oc_null
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::WherePredicate)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(wp_outcomes, vec!["unknown"]);

    let ins_oc_cmp = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::Param(Value::Int4(5), PgType::Int4),
        ],
        on_conflict: Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoUpdate {
                sets: vec![(
                    "capacity".into(),
                    UpdateValue::Param(Value::Int4(5), PgType::Int4),
                )],
                where_clause: Some(Box::new(Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Lt,
                        right: Box::new(Expr::Excluded("capacity".into())),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                })),
            },
        }),
        returning: Vec::new(),
        tag: None,
    }));
    let p_oc_cmp = compile_coverage_probe(&ins_oc_cmp, &schema).unwrap();
    assert!(!p_oc_cmp
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WhereClause));
    assert_eq!(
        p_oc_cmp
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::WherePredicate)
            .count(),
        4
    );
    assert_eq!(ProbeTiming::ReadOnly.as_str(), "read_only");
    assert_eq!(ProbeTiming::BeforeMain.as_str(), "before_main");
}
