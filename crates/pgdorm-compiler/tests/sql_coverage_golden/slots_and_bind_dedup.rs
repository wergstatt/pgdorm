//! Prepared slot substitution and typed bind deduplication tests.

use std::collections::HashMap;

use pgdorm_compiler::{
    compile_coverage_probe, compile_coverage_probe_with_slots, compile_select, finalize_probe_hits,
    BinOp, Expr, ExtractField, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue,
    LockMode, OnConflict, OnConflictAction, QueryAst, SelectItem, UpdateValue,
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
