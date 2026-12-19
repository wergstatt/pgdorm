//! COLLATE/AT TIME ZONE precedence and SQLFPC soundness tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, FuncExpr, FuncName, OrderBy, QueryAst, SelectItem,
    SetOpKind, SetOpStmt, SqlBranchKind, WindowSpec,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn collate_at_time_zone_and_boolean_precedence_in_between_and_comparisons() {
    let schema = dorm_schema();
    let str_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // COLLATE inside BETWEEN must parenthesize operands (PG b_expr grammar).
    let mut s_col = base_select("room");
    s_col.filter = Some(Expr::Between {
        expr: Box::new(Expr::Collate {
            expr: Box::new(str_p("abc")),
            collation: "C".into(),
        }),
        low: Box::new(Expr::Collate {
            expr: Box::new(col(None, "code")),
            collation: "C".into(),
        }),
        high: Box::new(Expr::Collate {
            expr: Box::new(col(None, "code")),
            collation: "C".into(),
        }),
        negated: false,
    });
    let compiled_col = pgdorm_compiler::compile_select(&s_col);
    assert!(
        compiled_col
            .sql
            .contains("($1 COLLATE \"C\") BETWEEN (code COLLATE \"C\") AND (code COLLATE \"C\")"),
        "got:\n{}",
        compiled_col.sql
    );
    let probe_col = compile_coverage_probe(&QueryAst::Select(Box::new(s_col)), &schema).unwrap();
    let probe_sql = &probe_col.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("COLLATE \"C\") BETWEEN (code COLLATE \"C\") AND (code COLLATE \"C\")"),
        "got:\n{probe_sql}"
    );

    // AT TIME ZONE inside BETWEEN must parenthesize operands too.
    let mut s_atz = base_select("booking");
    s_atz.filter = Some(Expr::Between {
        expr: Box::new(Expr::AtTimeZone {
            expr: Box::new(col(None, "created_at")),
            tz: Box::new(str_p("UTC")),
        }),
        low: Box::new(Expr::AtTimeZone {
            expr: Box::new(col(None, "created_at")),
            tz: Box::new(str_p("UTC")),
        }),
        high: Box::new(Expr::AtTimeZone {
            expr: Box::new(col(None, "created_at")),
            tz: Box::new(str_p("UTC")),
        }),
        negated: false,
    });
    let compiled_atz = pgdorm_compiler::compile_select(&s_atz);
    assert!(
        compiled_atz
            .sql
            .contains("(created_at AT TIME ZONE $1) BETWEEN (created_at AT TIME ZONE $2) AND (created_at AT TIME ZONE $3)"),
        "got:\n{}",
        compiled_atz.sql
    );

    // IS NULL / IS NOT NULL and NOT inside higher-precedence binary comparisons preserve grouping.
    let mut s_prec = base_select("room");
    s_prec.filter = Some(Expr::Binary {
        left: Box::new(Expr::IsNull(Box::new(col(None, "code")))),
        op: BinOp::Eq,
        right: Box::new(Expr::Not(Box::new(Expr::IsNotNull(Box::new(col(
            None, "capacity",
        )))))),
    });
    let compiled_prec = pgdorm_compiler::compile_select(&s_prec);
    assert!(
        compiled_prec
            .sql
            .contains("(code IS NULL) = (NOT (capacity IS NOT NULL))"),
        "got:\n{}",
        compiled_prec.sql
    );
}

#[test]
fn golden_sqlfpc_where_precedence_and_null_semantics() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Ungrouped scalar aggregate on empty input & OFFSET emits `count(*) AS _cov_agg_anchor`
    //    in GroupedSelect, WindowQualify, BoundedProj, and BoundedProj with QUALIFY.
    let mut ungrp = base_select("room");
    ungrp.items = vec![
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(i32_p(1)),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    txt_p("a"),
                )],
                else_expr: Some(Box::new(txt_p("b"))),
            },
            alias: Some("lbl".into()),
        },
    ];
    ungrp.having = Some(Expr::Binary {
        left: Box::new(i32_p(1)),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    ungrp.offset = Some(1);
    let p_ungrp = compile_coverage_probe(&QueryAst::Select(Box::new(ungrp)), &schema).unwrap();
    assert_golden_snapshot!(
        "ungrouped_scalar_agg_anchor",
        p_ungrp.probe_query.as_ref().unwrap().sql
    );

    // Also cover ungrouped WindowQualify via window ORDER BY expression.
    let mut ungrp_q = base_select("room");
    ungrp_q.items = vec![
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
        SelectItem::Expr {
            expr: Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(i32_p(1)),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    },
                    txt_p("a"),
                )],
                else_expr: Some(Box::new(txt_p("b"))),
            },
            alias: Some("lbl".into()),
        },
    ];
    ungrp_q.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Func(Box::new(FuncExpr {
                        name: FuncName::parse("row_number").unwrap(),
                        args: Vec::new(),
                        distinct: false,
                        order_by: Vec::new(),
                        within_group: Vec::new(),
                        filter: None,
                        over: Some(WindowSpec {
                            partition_by: Vec::new(),
                            order_by: Vec::new(),
                            frame: None,
                        }),
                    }))),
                    op: BinOp::Eq,
                    right: Box::new(i32_p(1)),
                },
                i32_p(1),
            )],
            else_expr: Some(Box::new(i32_p(2))),
        }),
    }];
    let p_uq = compile_coverage_probe(&QueryAst::Select(Box::new(ungrp_q)), &schema).unwrap();
    let uq_sql = &p_uq.probe_query.as_ref().unwrap().sql;
    assert_eq!(uq_sql.matches("_cov_agg_anchor").count(), 2);

    // 2) COALESCE with middle NOT NULL column stops after `arg[1]`, omits unreachable `arg[2]` and `all_null`, and shares one decision_id.
    let mut co_mid = base_select("room");
    co_mid.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![
                col(Some("room"), "notes"),
                col(Some("room"), "name"),
                col(Some("room"), "extra_null"),
            ],
        ),
        alias: Some("v".into()),
    }];
    let p_co = compile_coverage_probe(&QueryAst::Select(Box::new(co_mid)), &schema).unwrap();
    assert!(!p_co.branches.iter().any(|b| b.outcome == "all_null"));
    assert_eq!(p_co.branches.len(), 2);
    assert!(p_co.branches.iter().all(|b| b.decision_id == 0));

    // 3) WHERE NOT (a > 0 AND b = 'vip') unwraps Expr::Not -> emits WhereClause + guarded predicates.
    let mut not_and = base_select("room");
    not_and.filter = Some(Expr::Not(Box::new(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(i32_p(0)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "name")),
            op: BinOp::Eq,
            right: Box::new(txt_p("vip")),
        }),
    })));
    let p_not = compile_coverage_probe(&QueryAst::Select(Box::new(not_and)), &schema).unwrap();
    assert_eq!(
        p_not
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::WhereClause)
            .count(),
        2
    );
    assert_eq!(
        p_not
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::WherePredicate)
            .count(),
        4
    );
    // Single-atom WHERE NOT (a > 0) stays single-atom (no WhereClause).
    let mut not_single = base_select("room");
    not_single.filter = Some(Expr::Not(Box::new(Expr::Binary {
        left: Box::new(col(Some("room"), "capacity")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    })));
    let p_ns = compile_coverage_probe(&QueryAst::Select(Box::new(not_single)), &schema).unwrap();
    assert!(!p_ns
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WhereClause));

    // 4) Compound CASE WHEN (a > 0 AND b = 'vip') emits CasePredicate + CaseArm with grouped decision_ids.
    let mut case_cmp = base_select("room");
    case_cmp.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Binary {
                    left: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "capacity")),
                        op: BinOp::Gt,
                        right: Box::new(i32_p(0)),
                    }),
                    op: BinOp::And,
                    right: Box::new(Expr::Binary {
                        left: Box::new(col(Some("room"), "name")),
                        op: BinOp::Eq,
                        right: Box::new(txt_p("vip")),
                    }),
                },
                txt_p("high"),
            )],
            else_expr: Some(Box::new(txt_p("low"))),
        },
        alias: Some("tier".into()),
    }];
    let p_case = compile_coverage_probe(&QueryAst::Select(Box::new(case_cmp)), &schema).unwrap();
    assert_golden_snapshot!(
        "compound_case_predicate",
        p_case.probe_query.as_ref().unwrap().sql
    );
    let case_arm_dids: Vec<u32> = p_case
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::CaseArm)
        .map(|b| b.decision_id)
        .collect();
    assert_eq!(case_arm_dids.len(), 2);
    assert_eq!(case_arm_dids[0], case_arm_dids[1]);
    assert_eq!(
        p_case
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::CasePredicate)
            .count(),
        4
    );

    // 5) BETWEEN 3-region split (NOT NULL -> 3 outcomes, nullable -> 4 outcomes) under one decision_id.
    let mut btw_nn = base_select("room");
    btw_nn.filter = Some(Expr::Between {
        expr: Box::new(col(Some("room"), "capacity")),
        low: Box::new(i32_p(3)),
        high: Box::new(i32_p(10)),
        negated: false,
    });
    let p_btw = compile_coverage_probe(&QueryAst::Select(Box::new(btw_nn)), &schema).unwrap();
    assert_golden_snapshot!(
        "between_three_region",
        p_btw.probe_query.as_ref().unwrap().sql
    );
    let outcomes: Vec<&str> = p_btw.branches.iter().map(|b| b.outcome.as_str()).collect();
    assert_eq!(outcomes, vec!["in_range", "below_low", "above_high"]);
    assert!(p_btw.branches.iter().all(|b| b.decision_id == 0));

    let mut btw_null = base_select("room");
    btw_null.filter = Some(Expr::Between {
        expr: Box::new(col(Some("room"), "notes")),
        low: Box::new(txt_p("a")),
        high: Box::new(txt_p("z")),
        negated: true,
    });
    let p_btwn = compile_coverage_probe(&QueryAst::Select(Box::new(btw_null)), &schema).unwrap();
    let n_outcomes: Vec<&str> = p_btwn.branches.iter().map(|b| b.outcome.as_str()).collect();
    assert_eq!(
        n_outcomes,
        vec!["in_range", "below_low", "above_high", "unknown"]
    );
    assert!(p_btwn.branches.iter().all(|b| b.decision_id == 0));

    // 6) SetOp ORDER BY CASE expression extraction.
    let set_ob = SetOpStmt {
        op: SetOpKind::Union,
        left: QueryAst::Select(Box::new(base_select("room"))),
        right: QueryAst::Select(Box::new(base_select("room"))),
        order_by: vec![OrderBy {
            table: None,
            column: String::new(),
            expr: Some(Expr::Case {
                whens: vec![(
                    Expr::Binary {
                        left: Box::new(col(None, "name")),
                        op: BinOp::Eq,
                        right: Box::new(txt_p("VIP")),
                    },
                    i32_p(0),
                )],
                else_expr: Some(Box::new(i32_p(1))),
            }),
            descending: false,
            nulls_first: false,
            nulls_last: false,
        }],
        limit: None,
        tag: None,
    };
    let p_set_ob = compile_coverage_probe(&QueryAst::SetOp(Box::new(set_ob)), &schema).unwrap();
    assert_golden_snapshot!(
        "set_op_order_by_case",
        p_set_ob.probe_query.as_ref().unwrap().sql
    );
    assert!(p_set_ob
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::CaseArm));
}
