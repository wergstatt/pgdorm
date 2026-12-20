//! Golden set operations, recursive CTEs, and NOT NULL propagation tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteCycle, CteDef, CteMaterialized, CteSearch, Expr, FromTable,
    JoinClause, JoinCondition, JoinKind, QueryAst, SchemaNullability, SearchOrder, SelectColumn,
    SelectItem, SetOpKind, SetOpStmt, SqlBranchKind, UpdateStmt, UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema};

#[test]
fn golden_set_ops_and_recursive_cte() {
    let schema = dorm_schema();
    // SetOp: UNION, INTERSECT, EXCEPT
    for (op, expected_outcomes) in [
        (SetOpKind::Union, vec!["left_non_empty", "right_non_empty"]),
        (
            SetOpKind::Intersect,
            vec!["matched", "left_only", "right_only"],
        ),
        (SetOpKind::Except, vec!["kept", "excluded"]),
    ] {
        let mut left = base_select("room");
        left.filter = Some(Expr::Binary {
            left: Box::new(col(Some("room"), "capacity")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int4(2),
                pg_type: PgType::Int4,
            }),
        });
        let right = base_select("room");
        let ast = QueryAst::SetOp(Box::new(SetOpStmt {
            op,
            left: QueryAst::Select(Box::new(left)),
            right: QueryAst::Select(Box::new(right)),
            order_by: Vec::new(),
            limit: Some(10),
            tag: Some("dorm.setop".into()),
        }));
        let probe = compile_coverage_probe(&ast, &schema).unwrap();
        let set_outcomes: Vec<&str> = probe
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::SetOpBranch)
            .map(|b| b.outcome.as_str())
            .collect();
        assert_eq!(set_outcomes, expected_outcomes);
        if op == SetOpKind::Intersect {
            assert_golden_snapshot!("set_op_intersect", probe.probe_query.as_ref().unwrap().sql);
        }
    }

    // WITH RECURSIVE + SEARCH + CYCLE
    let base = base_select("room");
    let mut step = base_select("tree");
    step.schema = None;
    step.is_cte_ref = true;
    step.filter = Some(Expr::Binary {
        left: Box::new(col(None, "depth")),
        op: BinOp::Lt,
        right: Box::new(Expr::Param {
            value: Value::Int4(5),
            pg_type: PgType::Int4,
        }),
    });
    let mut main = base_select("tree");
    main.schema = None;
    main.is_cte_ref = true;
    let with_ast = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "tree".into(),
            columns: vec!["room_id".into(), "name".into()],
            recursive: true,
            materialized: Some(CteMaterialized::NotMaterialized),
            base: QueryAst::Select(Box::new(base)),
            recursive_step: Some((true, QueryAst::Select(Box::new(step)))),
            search: Some(CteSearch {
                order: SearchOrder::Breadth,
                by_columns: vec!["room_id".into()],
                set_column: "seq".into(),
            }),
            cycle: Some(CteCycle {
                columns: vec!["room_id".into()],
                set_column: "is_cycle".into(),
                using_column: "path".into(),
            }),
        }],
        main: QueryAst::Select(Box::new(main)),
        tag: None,
    }));
    let with_probe = compile_coverage_probe(&with_ast, &schema).unwrap();
    let rec_outcomes: Vec<&str> = with_probe
        .branches
        .iter()
        .filter(|b| b.kind == SqlBranchKind::RecursiveCte)
        .map(|b| b.outcome.as_str())
        .collect();
    assert_eq!(
        rec_outcomes,
        vec!["base_step", "recursive_step", "cycle_detected"]
    );
    assert_golden_snapshot!(
        "with_recursive_cycle",
        with_probe.probe_query.as_ref().unwrap().sql
    );
}

#[test]
fn cte_not_null_propagation_prunes_unknown_while_respecting_outer_joins_and_shadowing() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let schema = SchemaNullability::from_not_null([
        ("node".into(), vec!["node_id".into(), "parent_id".into()]),
        ("cte:gp".into(), vec!["node_id".into(), "parent_id".into()]),
        (
            "room".into(),
            vec!["room_id".into(), "dormitory_id".into(), "floor".into()],
        ),
        ("cte:room".into(), vec!["dormitory_id".into()]),
    ]);

    let has_unknown_where = |ast: &QueryAst| {
        let probe = compile_coverage_probe(ast, &schema).unwrap();
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown")
    };

    // 1) UPDATE ... FROM CTE `gp` with NOT NULL projected columns prunes `where_predicate:unknown`.
    let gp_base = {
        let mut s = base_select("node");
        s.schema = None;
        s.items = vec![
            SelectItem::Column(SelectColumn {
                table: Some("node".into()),
                name: "node_id".into(),
            }),
            SelectItem::Column(SelectColumn {
                table: Some("node".into()),
                name: "parent_id".into(),
            }),
        ];
        s
    };
    let upd_with_gp = WithStmt {
        ctes: vec![CteDef {
            name: "gp".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Select(Box::new(gp_base.clone())),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Update(Box::new(UpdateStmt {
            schema: None,
            table: "node".into(),
            table_alias: None,
            sets: vec![(
                "parent_id".into(),
                UpdateValue::Expr(col(Some("gp"), "parent_id")),
            )],
            from: vec![FromTable {
                schema: None,
                table: "gp".into(),
                alias: None,
                is_cte_ref: true,
                unnest: None,
            }],
            filter: Some(Expr::Binary {
                left: Box::new(Expr::Binary {
                    left: Box::new(col(Some("node"), "parent_id")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("gp"), "node_id")),
                }),
                op: BinOp::And,
                right: Box::new(Expr::Binary {
                    left: Box::new(col(Some("gp"), "parent_id")),
                    op: BinOp::Ne,
                    right: Box::new(col(Some("node"), "parent_id")),
                }),
            }),
            returning: vec![],
            tag: None,
            origin: None,
        })),
        tag: None,
    };
    assert!(!has_unknown_where(&QueryAst::With(Box::new(upd_with_gp))));

    // 2) Unqualified column in `SELECT ... FROM gp WHERE node_id = 1` resolves via `cte:gp`.
    let mut from_gp = base_select("gp");
    from_gp.schema = None;
    from_gp.is_cte_ref = true;
    from_gp.filter = Some(Expr::Binary {
        left: Box::new(col(None, "node_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(!has_unknown_where(&QueryAst::Select(Box::new(from_gp))));

    // 3) INNER JOIN CTE prunes unknown; LEFT JOIN CTE keeps unknown; correlated outer CTE propagates.
    let make_join_cte = |kind: JoinKind| {
        let mut s = base_select("node");
        s.schema = None;
        s.joins.push(JoinClause {
            kind,
            schema: None,
            table: "gp".into(),
            alias: None,
            condition: JoinCondition::On(vec![(
                "node".into(),
                "parent_id".into(),
                "gp".into(),
                "node_id".into(),
            )]),
            extra_filter: None,
            lateral_subquery: None,
            unnest: None,
            origin: None,
        });
        s.filter = Some(Expr::Binary {
            left: Box::new(col(Some("gp"), "parent_id")),
            op: BinOp::Eq,
            right: Box::new(i32_p(1)),
        });
        QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "gp".into(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(gp_base.clone())),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(s)),
            tag: None,
        }))
    };
    assert!(!has_unknown_where(&make_join_cte(JoinKind::Inner)));
    assert!(has_unknown_where(&make_join_cte(JoinKind::Left)));

    let mut corr_sub = base_select("node");
    corr_sub.schema = None;
    corr_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("node"), "node_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("gp"), "parent_id")),
    });
    let mut outer_gp = base_select("gp");
    outer_gp.schema = None;
    outer_gp.is_cte_ref = true;
    outer_gp.filter = Some(Expr::Exists {
        subquery: Box::new(corr_sub),
        negated: false,
    });
    let corr_probe = compile_coverage_probe(
        &QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "gp".into(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(gp_base)),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(outer_gp)),
            tag: None,
        })),
        &schema,
    )
    .unwrap();
    assert!(!corr_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 4) CTE named `room` uses `cte:room` (`dormitory_id` NOT NULL, `floor` nullable), NOT table `room`.
    let mut shadow_floor = base_select("room");
    shadow_floor.schema = None;
    shadow_floor.is_cte_ref = true;
    shadow_floor.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "floor")),
        op: BinOp::Gt,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&QueryAst::Select(Box::new(shadow_floor))));

    let mut shadow_dorm = base_select("room");
    shadow_dorm.schema = None;
    shadow_dorm.is_cte_ref = true;
    shadow_dorm.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "dormitory_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(!has_unknown_where(&QueryAst::Select(Box::new(shadow_dorm))));
}
