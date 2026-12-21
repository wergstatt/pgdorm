//! DML NULLS NOT DISTINCT, RETURNING post-images, and INSERT MANY tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, InsertFromSelectStmt, InsertStmt, InsertValue,
    MergeAction, MergeMatchKind, MergeReturningItem, MergeValue, OnConflict, OnConflictAction,
    ProbeSkipReason, QueryAst, ReturningItem, SqlBranchKind, UpdateValue,
};
use pgdorm_ir::{PgType, Value};

use crate::common::{
    bin, insert_many_stmt, merge_clause, merge_stmt, p_i32, p_i64, p_text, qcol, src_col,
    temp_merge_source, ucol, update_stmt,
};
use crate::helpers::{base_select, dorm_schema, func};

fn room_insert_many(
    name_vals: Vec<Value>,
    id_vals: Vec<Value>,
    defaults: Vec<Option<(Vec<bool>, Option<String>)>>,
    on_conflict: Option<OnConflict>,
    returning: Vec<ReturningItem>,
) -> QueryAst {
    let mut im = insert_many_stmt(
        Some("dorm"),
        "room",
        &["room_id", "name"],
        vec![PgType::Int8, PgType::Text],
        vec![id_vals, name_vals],
    );
    im.column_defaults = defaults;
    im.on_conflict = on_conflict;
    im.returning = returning;
    QueryAst::InsertMany(Box::new(im))
}

#[test]
fn soundness_dml_nulls_not_distinct_and_returning_post_images() {
    let schema = dorm_schema();
    let ret_case = |col_name: &str| ReturningItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                bin(qcol("room", col_name), BinOp::Gt, p_i32(50)),
                p_text("hi"),
            )],
            else_expr: Some(Box::new(p_text("lo"))),
        },
        alias: None,
    };

    // 1) UPDATE ... RETURNING post-image
    let upd = QueryAst::Update(Box::new(update_stmt(
        Some("dorm"),
        "room",
        vec![
            (
                "capacity".into(),
                UpdateValue::Param(Value::Int4(100), PgType::Int4),
            ),
            (
                "notes".into(),
                UpdateValue::Expr(func("coalesce", vec![qcol("room", "notes"), p_text("n")])),
            ),
        ],
        Some(bin(qcol("room", "room_id"), BinOp::Eq, p_i32(1))),
        vec![
            ret_case("capacity"),
            ReturningItem::Expr {
                expr: func("nullif", vec![qcol("room", "notes"), p_text("x")]),
                alias: None,
            },
        ],
    )));
    assert!(compile_coverage_probe(&upd, &schema)
        .unwrap()
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("CASE WHEN"));

    // 2) Plain INSERT, INSERT MANY, INSERT FROM SELECT with RETURNING CASE.
    let ins_ret = QueryAst::Insert(Box::new(InsertStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into(), "notes".into()],
        values: vec![
            InsertValue::Param(Value::Int8(1), PgType::Int8),
            InsertValue::ParamSlot("cap".into(), PgType::Int4),
            InsertValue::Expr(p_text("hi")),
        ],
        on_conflict: None,
        returning: vec![
            ret_case("capacity"),
            ret_case("unlisted_col"),
            ReturningItem::Expr {
                expr: Expr::Between {
                    expr: Box::new(qcol("room", "capacity")),
                    low: Box::new(p_i32(0)),
                    high: Box::new(p_i32(99)),
                    negated: false,
                },
                alias: None,
            },
            ReturningItem::Expr {
                expr: Expr::Tuple(vec![Expr::AtTimeZone {
                    expr: Box::new(Expr::Cast {
                        expr: Box::new(qcol("room", "notes")),
                        pg_type: PgType::Text,
                    }),
                    tz: Box::new(p_text("UTC")),
                }]),
                alias: None,
            },
        ],
        tag: None,
    }));
    assert!(compile_coverage_probe(&ins_ret, &schema)
        .unwrap()
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));

    let mut im_ret = insert_many_stmt(
        Some("dorm"),
        "room",
        &["room_id", "capacity"],
        vec![PgType::Int8, PgType::Int4],
        vec![vec![Value::Int8(1)], vec![Value::Int4(100)]],
    );
    im_ret.returning = vec![ret_case("capacity")];
    assert!(
        compile_coverage_probe(&QueryAst::InsertMany(Box::new(im_ret)), &schema)
            .unwrap()
            .probe_query
            .as_ref()
            .unwrap()
            .sql
            .contains("FROM _cov_msrc_0 AS s")
    );

    let ifs_ret = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: Some("dorm".into()),
        table: "room".into(),
        columns: vec!["room_id".into(), "capacity".into()],
        source: QueryAst::Select(Box::new(base_select("room"))),
        on_conflict: None,
        returning: vec![ret_case("capacity")],
        tag: None,
    }));
    assert!(compile_coverage_probe(&ifs_ret, &schema)
        .unwrap()
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("FROM _cov_ssrc_0 AS s"));

    // 3) ON CONFLICT on nullable column `notes` (NULLS NOT DISTINCT check + RETURNING).
    for action in [
        OnConflictAction::DoNothing,
        OnConflictAction::DoSelect { lock: None },
        OnConflictAction::DoUpdate {
            sets: vec![(
                "capacity".into(),
                UpdateValue::Expr(Expr::Excluded("capacity".into())),
            )],
            where_clause: Some(Box::new(bin(
                qcol("room", "capacity"),
                BinOp::Lt,
                Expr::Excluded("capacity".into()),
            ))),
        },
    ] {
        let mut im_nnd = insert_many_stmt(
            Some("dorm"),
            "room",
            &["notes", "capacity"],
            vec![PgType::Text, PgType::Int4],
            vec![
                vec![Value::Null, Value::Null],
                vec![Value::Int4(10), Value::Int4(20)],
            ],
        );
        im_nnd.on_conflict = Some(OnConflict {
            target_columns: vec!["notes".into()],
            action,
        });
        im_nnd.returning = vec![ret_case("capacity")];
        let p_nnd =
            compile_coverage_probe(&QueryAst::InsertMany(Box::new(im_nnd)), &schema).unwrap();
        let sql = &p_nnd.probe_query.as_ref().unwrap().sql;
        assert!(sql.contains("indnullsnotdistinct") && sql.contains("IS NOT DISTINCT FROM"));
    }

    // 4) MERGE RETURNING across action combinations.
    for clauses in [
        vec![
            merge_clause(
                MergeMatchKind::Matched,
                None,
                MergeAction::Update {
                    sets: vec![
                        ("notes".into(), MergeValue::Expr(p_text("VIP"))),
                        src_col("capacity"),
                    ],
                },
            ),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::DoNothing,
            ),
        ],
        vec![
            merge_clause(MergeMatchKind::Matched, None, MergeAction::Delete),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::Insert {
                    columns: vec![src_col("notes")],
                },
            ),
        ],
        vec![
            merge_clause(MergeMatchKind::Matched, None, MergeAction::DoNothing),
            merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::DoNothing,
            ),
        ],
    ] {
        let mut mg = merge_stmt(
            Some("dorm"),
            "room",
            temp_merge_source("staging"),
            &[("room_id", "room_id")],
            clauses,
        );
        mg.returning = vec![MergeReturningItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    bin(
                        func("merge_action", Vec::new()),
                        BinOp::Eq,
                        p_text("UPDATE"),
                    ),
                    qcol("room", "notes"),
                )],
                else_expr: Some(Box::new(p_text("other"))),
            },
            alias: None,
        }];
        assert!(
            compile_coverage_probe(&QueryAst::Merge(Box::new(mg)), &schema)
                .unwrap()
                .probe_query
                .is_some()
        );
    }
}

#[test]
fn insert_many_column_defaults_unnest_values_and_volatility() {
    let schema = dorm_schema();
    let do_nothing = || {
        Some(OnConflict {
            target_columns: vec!["room_id".into()],
            action: OnConflictAction::DoNothing,
        })
    };
    let ids = || vec![Value::Int8(1), Value::Int8(2)];
    let names = || vec![Value::Text("A".into()), Value::Null];

    // 1) Mixed default SQL expression in unnest mode.
    let ins_unnest = room_insert_many(
        names(),
        ids(),
        vec![
            None,
            Some((vec![true, false], Some("'default_room'::text".into()))),
        ],
        do_nothing(),
        vec![],
    );
    let sql_unnest = compile_coverage_probe(&ins_unnest, &schema)
        .unwrap()
        .probe_query
        .unwrap()
        .sql;
    assert!(sql_unnest.contains("CASE WHEN u.p1 THEN u.c1 ELSE ('default_room'::text) END AS name"));
    assert!(sql_unnest.contains("AS u(c0, c1, p1, _cov_ord)"));

    // 2) Mixed default SQL expression in VALUES mode (triggered by array column).
    let mut ins_values = insert_many_stmt(
        Some("dorm"),
        "room",
        &["room_id", "tags", "name"],
        vec![
            PgType::Int8,
            PgType::Array(Box::new(PgType::Text)),
            PgType::Text,
        ],
        vec![
            ids(),
            vec![
                Value::Array(PgType::Text, vec![Value::Text("x".into())]),
                Value::Array(PgType::Text, vec![]),
            ],
            names(),
        ],
    );
    ins_values.column_defaults = vec![
        None,
        None,
        Some((vec![true, false], Some("lower('VIP')".into()))),
    ];
    ins_values.on_conflict = do_nothing();
    let sql_values = compile_coverage_probe(&QueryAst::InsertMany(Box::new(ins_values)), &schema)
        .unwrap()
        .probe_query
        .unwrap()
        .sql;
    assert!(sql_values.contains("(lower('VIP'))::TEXT"));

    // 3) Volatile default rejected; string literal containing "random()" + CAST/COALESCE allowed.
    let ins_vol = room_insert_many(
        names(),
        ids(),
        vec![
            None,
            Some((vec![true, false], Some("uuidv7()::text".into()))),
        ],
        None,
        vec![],
    );
    assert_eq!(
        compile_coverage_probe(&ins_vol, &schema).unwrap_err(),
        ProbeSkipReason::VolatileFunction("uuidv7".into())
    );

    let ins_lit_kw = room_insert_many(
        names(),
        ids(),
        vec![
            None,
            Some((
                vec![true, false],
                Some("COALESCE(CAST('random()' AS varchar(32)), 'x'::varchar(10))".into()),
            )),
        ],
        None,
        vec![],
    );
    assert!(compile_coverage_probe(&ins_lit_kw, &schema).is_ok());

    // 4) Omitted server-managed default referenced in ON CONFLICT or RETURNING marks unprobeable.
    let srv_ids = || vec![Value::Int8(1), Value::Null];
    let srv_names = || vec![Value::Text("A".into()), Value::Text("B".into())];
    let ins_srv_conflict = room_insert_many(
        srv_names(),
        srv_ids(),
        vec![Some((vec![true, false], None)), None],
        do_nothing(),
        vec![],
    );
    assert!(matches!(
        compile_coverage_probe(&ins_srv_conflict, &schema).unwrap_err(),
        ProbeSkipReason::UnsupportedSql(_)
    ));

    let ins_srv_ret = room_insert_many(
        srv_names(),
        srv_ids(),
        vec![Some((vec![true, false], None)), None],
        None,
        vec![ReturningItem::Expr {
            expr: func("coalesce", vec![ucol("room_id"), p_i64(0)]),
            alias: Some("rid".into()),
        }],
    );
    assert!(matches!(
        compile_coverage_probe(&ins_srv_ret, &schema).unwrap_err(),
        ProbeSkipReason::UnsupportedSql(_)
    ));
}
