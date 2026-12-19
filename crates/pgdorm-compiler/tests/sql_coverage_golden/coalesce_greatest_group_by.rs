//! COALESCE pruning, GROUP BY compound expression, and GREATEST/LEAST tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, Expr, GroupByItem, JoinClause, JoinCondition, JoinKind, OrderBy,
    QueryAst, SelectColumn, SelectItem, SqlBranchKind,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn coalesce_stops_after_non_null_argument() {
    let schema = dorm_schema();
    let txt_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) Leading NOT NULL column (`dorm.room.name`) stops immediately: emits only `arg[0]`
    //    and skips both unreachable `arg[1]` and any nested branches inside the fallback.
    let unreachable_case = Expr::Case {
        whens: vec![(col(Some("room"), "notes"), txt_p("flagged"))],
        else_expr: Some(Box::new(txt_p("fallback"))),
    };
    let mut non_null_first = base_select("room");
    non_null_first.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![col(Some("room"), "name"), unreachable_case],
        ),
        alias: Some("label".into()),
    }];
    let p_nn =
        compile_coverage_probe(&QueryAst::Select(Box::new(non_null_first)), &schema).unwrap();
    let outcomes_nn: Vec<(SqlBranchKind, &str)> = p_nn
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(outcomes_nn, vec![(SqlBranchKind::CoalesceArg, "arg[0]")]);

    // 2) Nullable first arg + NOT NULL fallback parameter probes `arg[0]` and `arg[1]` (no `all_null`).
    let mut nullable_first = base_select("room");
    nullable_first.items = vec![SelectItem::Expr {
        expr: func("coalesce", vec![col(Some("room"), "notes"), txt_p("none")]),
        alias: Some("note".into()),
    }];
    let p_null =
        compile_coverage_probe(&QueryAst::Select(Box::new(nullable_first)), &schema).unwrap();
    let outcomes_null: Vec<(SqlBranchKind, &str)> = p_null
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(
        outcomes_null,
        vec![
            (SqlBranchKind::CoalesceArg, "arg[0]"),
            (SqlBranchKind::CoalesceArg, "arg[1]"),
        ]
    );

    // 3) Nullable arg[0] + NOT NULL arg[1] (`room.name`) + trailing fallback stops at `arg[1]`.
    let mut middle_non_null = base_select("room");
    middle_non_null.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![
                col(Some("room"), "notes"),
                col(Some("room"), "name"),
                txt_p("unreachable"),
            ],
        ),
        alias: Some("display".into()),
    }];
    let p_mid =
        compile_coverage_probe(&QueryAst::Select(Box::new(middle_non_null)), &schema).unwrap();
    let outcomes_mid: Vec<(SqlBranchKind, &str)> = p_mid
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(
        outcomes_mid,
        vec![
            (SqlBranchKind::CoalesceArg, "arg[0]"),
            (SqlBranchKind::CoalesceArg, "arg[1]"),
        ]
    );

    // 4) All-nullable arguments still emit `arg[0]`, `arg[1]`, and `all_null`.
    let mut all_nullable = base_select("room");
    all_nullable.items = vec![SelectItem::Expr {
        expr: func(
            "coalesce",
            vec![col(Some("room"), "nickname"), col(Some("room"), "notes")],
        ),
        alias: Some("opt_label".into()),
    }];
    let p_all = compile_coverage_probe(&QueryAst::Select(Box::new(all_nullable)), &schema).unwrap();
    let outcomes_all: Vec<(SqlBranchKind, &str)> = p_all
        .branches
        .iter()
        .map(|b| (b.kind, b.outcome.as_str()))
        .collect();
    assert_eq!(
        outcomes_all,
        vec![
            (SqlBranchKind::CoalesceArg, "arg[0]"),
            (SqlBranchKind::CoalesceArg, "arg[1]"),
            (SqlBranchKind::CoalesceArg, "all_null"),
        ]
    );
}

#[test]
fn group_by_case_and_compound_expr_probes_avoid_ungrouped_columns() {
    let schema = dorm_schema();
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let str_p = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };

    // 1) GROUP BY CASE expr echoed in SELECT and ORDER BY: branches probed pre-group only (no 42803).
    let bucket_case = Expr::Case {
        whens: vec![(
            Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Gt,
                right: Box::new(i32_p(2)),
            },
            str_p("large"),
        )],
        else_expr: Some(Box::new(str_p("small"))),
    };
    let mut sel = base_select("room");
    sel.items = vec![
        SelectItem::Expr {
            expr: col(Some("room"), "name"),
            alias: None,
        },
        SelectItem::Expr {
            expr: bucket_case.clone(),
            alias: Some("bucket".into()),
        },
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
    ];
    sel.group_by = vec![
        GroupByItem::Expr(col(Some("room"), "name")),
        GroupByItem::Expr(bucket_case.clone()),
    ];
    sel.order_by = vec![OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(bucket_case.clone()),
    }];
    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(sel)), &schema).unwrap();
    assert_eq!(probe.branches.len(), 2);
    let sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        !sql.contains("GROUP BY"),
        "expected flat pre-group probe only:\n{sql}"
    );

    // 2) Post-group HAVING + SELECT COALESCE wrapping a parameterized GROUP BY CASE expr +
    //    compound boolean GROUP BY expr used directly in HAVING: shares $N params & stays valid SQL.
    let nullable_case = Expr::Case {
        whens: vec![(
            Expr::Binary {
                left: Box::new(col(Some("room"), "capacity")),
                op: BinOp::Eq,
                right: Box::new(i32_p(4)),
            },
            str_p("quad"),
        )],
        else_expr: None,
    };
    let compound_gb = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(i32_p(1)),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Lt,
            right: Box::new(i32_p(10)),
        }),
    };
    let mut wrapped = base_select("room");
    wrapped.items = vec![
        SelectItem::Expr {
            expr: func("coalesce", vec![nullable_case.clone(), str_p("other")]),
            alias: Some("label".into()),
        },
        SelectItem::Expr {
            expr: func("count", vec![Expr::Star]),
            alias: Some("n".into()),
        },
    ];
    wrapped.group_by = vec![
        GroupByItem::Expr(nullable_case.clone()),
        GroupByItem::Expr(compound_gb.clone()),
    ];
    wrapped.having = Some(Expr::Binary {
        left: Box::new(compound_gb),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(nullable_case),
            op: BinOp::Eq,
            right: Box::new(str_p("quad")),
        }),
    });
    let wrapped_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(wrapped)), &schema).unwrap();
    let wrapped_sql = &wrapped_probe.probe_query.as_ref().unwrap().sql;
    // In grouped stages (_cov_p1 / _cov_p2), the CASE expression must reuse the same $N param
    // between the SELECT probe list and GROUP BY so PostgreSQL accepts it without 42803.
    let grouped_part = wrapped_sql.split("_cov_p1 AS").nth(1).unwrap();
    assert!(
        !grouped_part.contains("((capacity = $"),
        "must not split GROUP BY CASE into ungrouped column predicate:\n{grouped_part}"
    );
    assert!(
        grouped_part.contains("GROUP BY CASE WHEN capacity = $"),
        "expected cached CASE in GROUP BY:\n{grouped_part}"
    );
    // Verify the exact same CASE parameter appears in both SELECT probes and GROUP BY of _cov_p1.
    let p1 = grouped_part.split("_cov_p2 AS").next().unwrap();
    let gb_start = p1.find("GROUP BY ").unwrap();
    let select_part = &p1[..gb_start];
    let gb_case_prefix = "CASE WHEN capacity = $";
    let case_in_gb = &p1[gb_start..];
    let idx_in_gb = case_in_gb.find(gb_case_prefix).unwrap() + gb_case_prefix.len();
    let param_num: String = case_in_gb[idx_in_gb..]
        .chars()
        .take_while(char::is_ascii_digit)
        .collect();
    let expected_case = format!("CASE WHEN capacity = ${param_num} ");
    assert!(
        select_part.contains(&expected_case),
        "expected SELECT probe to reuse {expected_case} from GROUP BY:\n{p1}"
    );
}

#[test]
fn greatest_least_core_and_strict_profile_branches() {
    let schema = dorm_schema();
    let strict_schema = dorm_schema().with_strict(true);

    // 1) Core default: GREATEST(nullable, nullable) emits arg[0], arg[1], all_null;
    //    LEAST(nullable, not_null) omits all_null.
    let mut sel_gl = base_select("room");
    sel_gl.items = vec![
        SelectItem::Expr {
            expr: func(
                "greatest",
                vec![col(Some("room"), "notes"), col(Some("room"), "subtitle")],
            ),
            alias: Some("g".into()),
        },
        SelectItem::Expr {
            expr: func(
                "least",
                vec![col(Some("room"), "notes"), col(Some("room"), "name")],
            ),
            alias: Some("l".into()),
        },
    ];
    let p_gl = compile_coverage_probe(&QueryAst::Select(Box::new(sel_gl)), &schema).unwrap();
    let gl_outcomes: Vec<&str> = p_gl
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::GreatestLeastArg)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(
        gl_outcomes,
        vec!["arg[0]", "arg[1]", "all_null", "arg[0]", "arg[1]"]
    );

    // 2) Strict profile: INNER JOIN, LIMIT/OFFSET, DISTINCT/DISTINCT ON, EqAny/NeAll/NOT IN.
    let mut sel_strict = base_select("room");
    sel_strict.items = vec![
        SelectItem::Distinct(vec![col(Some("room"), "capacity")]),
        SelectItem::Column(SelectColumn {
            table: Some("room".into()),
            name: "room_id".into(),
        }),
    ];
    sel_strict.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "booking".into(),
        alias: None,
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    sel_strict.filter = Some(Expr::Binary {
        left: Box::new(Expr::EqAny {
            expr: Box::new(col(Some("room"), "room_id")),
            elem_type: PgType::Int8,
            values: vec![Value::Int8(1), Value::Int8(2)],
        }),
        op: BinOp::And,
        right: Box::new(Expr::InList {
            expr: Box::new(col(Some("room"), "capacity")),
            list: vec![Expr::Param {
                value: Value::Int4(4),
                pg_type: PgType::Int4,
            }],
            negated: true,
        }),
    });
    sel_strict.limit = Some(10);
    sel_strict.offset = Some(5);

    let ast = QueryAst::Select(Box::new(sel_strict));
    // Default (strict = false) emits none of the strict-only branch kinds.
    let p_default = compile_coverage_probe(&ast, &schema).unwrap();
    assert!(!p_default.branches.iter().any(|b| matches!(
        b.kind,
        SqlBranchKind::JoinMatch
            | SqlBranchKind::LimitOffset
            | SqlBranchKind::DistinctOutcome
            | SqlBranchKind::ArrayPredOutcome
    )));

    // Strict (strict = true) emits INNER JOIN JoinMatch, DistinctOutcome, LimitOffset, ArrayPredOutcome.
    let p_strict = compile_coverage_probe(&ast, &strict_schema).unwrap();
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinMatch && b.outcome == "empty"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::DistinctOutcome && b.outcome == "deduplicated"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::LimitOffset && b.outcome == "truncated"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::ArrayPredOutcome && b.outcome == "empty_array"));
    assert!(p_strict
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::ArrayPredOutcome && b.outcome == "has_null"));
    let strict_sql = &p_strict.probe_query.as_ref().unwrap().sql;
    assert!(strict_sql.contains("cardinality("), "{strict_sql}");
    assert!(
        strict_sql.contains("EXISTS (SELECT 1 FROM unnest("),
        "{strict_sql}"
    );
}
