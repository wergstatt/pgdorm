//! Join predicate shape parity (`On` vs `OnExpr`) and recursive CTE non-nullability propagation.

use pgdorm_compiler::{
    compile_coverage_probe, compile_select, BinOp, CteCycle, CteDef, CteSearch, Expr, GroupByItem,
    JoinClause, JoinCondition, JoinKind, QueryAst, SchemaNullability, SearchOrder, SelectColumn,
    SelectItem, SelectStmt, SqlBranchKind, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, func};

fn i32_p(v: i32) -> Expr {
    Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    }
}

fn txt_p(s: &str) -> Expr {
    Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    }
}

fn catalog_join_stmt(condition: JoinCondition, extra_filter: Option<Expr>) -> SelectStmt {
    SelectStmt {
        schema: Some("pg_catalog".into()),
        table: "pg_class".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![SelectItem::Column(SelectColumn {
            table: Some("pg_class".into()),
            name: "relname".into(),
        })],
        joins: vec![JoinClause {
            kind: JoinKind::Inner,
            schema: Some("pg_catalog".into()),
            table: "pg_namespace".into(),
            alias: None,
            condition,
            extra_filter,
            lateral_subquery: None,
            unnest: None,
            origin: None,
        }],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("pg_namespace"), "nspname")),
                op: BinOp::Eq,
                right: Box::new(txt_p("public")),
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(col(Some("pg_class"), "relname")),
                op: BinOp::Eq,
                right: Box::new(txt_p("room")),
            }),
        }),
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

#[test]
fn join_on_pairs_and_on_expr_emit_identical_branches_for_identical_shape_hash() {
    let schema = SchemaNullability::from_not_null([
        (
            "pg_catalog.pg_class".into(),
            vec!["oid".into(), "relname".into(), "relnamespace".into()],
        ),
        (
            "pg_catalog.pg_namespace".into(),
            vec!["oid".into(), "nspname".into()],
        ),
    ]);

    let implicit_on = catalog_join_stmt(
        JoinCondition::On(vec![(
            "pg_class".into(),
            "relnamespace".into(),
            "pg_namespace".into(),
            "oid".into(),
        )]),
        None,
    );
    let explicit_on = catalog_join_stmt(
        JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("pg_class"), "relnamespace")),
            op: BinOp::Eq,
            right: Box::new(col(Some("pg_namespace"), "oid")),
        }),
        None,
    );

    let compiled_implicit = compile_select(&implicit_on);
    let compiled_explicit = compile_select(&explicit_on);
    assert_eq!(compiled_implicit.sql, compiled_explicit.sql);
    assert_eq!(compiled_implicit.shape_hash, compiled_explicit.shape_hash);

    let probe_implicit =
        compile_coverage_probe(&QueryAst::Select(Box::new(implicit_on)), &schema).unwrap();
    let probe_explicit =
        compile_coverage_probe(&QueryAst::Select(Box::new(explicit_on)), &schema).unwrap();
    assert_eq!(probe_implicit.branches, probe_explicit.branches);
    assert_eq!(
        probe_implicit.probe_query.as_ref().unwrap().sql,
        probe_explicit.probe_query.as_ref().unwrap().sql
    );
    assert_eq!(probe_implicit.branches.len(), 8);
    assert_eq!(
        probe_implicit
            .branches
            .iter()
            .filter(|b| b.kind == SqlBranchKind::JoinPredicate)
            .count(),
        2
    );

    // Composite multi-column ON pairs and extra_filter also stay bit-for-bit identical.
    let extra = Some(Expr::Binary {
        left: Box::new(col(Some("pg_namespace"), "nspname")),
        op: BinOp::Ne,
        right: Box::new(txt_p("pg_toast")),
    });
    let comp_on = catalog_join_stmt(
        JoinCondition::On(vec![
            (
                "pg_class".into(),
                "relnamespace".into(),
                "pg_namespace".into(),
                "oid".into(),
            ),
            (
                "pg_class".into(),
                "relname".into(),
                "pg_namespace".into(),
                "nspname".into(),
            ),
        ]),
        extra.clone(),
    );
    let comp_expr = catalog_join_stmt(
        JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("pg_class"), "relnamespace")),
                op: BinOp::Eq,
                right: Box::new(col(Some("pg_namespace"), "oid")),
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(col(Some("pg_class"), "relname")),
                op: BinOp::Eq,
                right: Box::new(col(Some("pg_namespace"), "nspname")),
            }),
        }),
        extra,
    );
    assert_eq!(
        compile_select(&comp_on).shape_hash,
        compile_select(&comp_expr).shape_hash
    );
    let p_comp_on = compile_coverage_probe(&QueryAst::Select(Box::new(comp_on)), &schema).unwrap();
    let p_comp_expr =
        compile_coverage_probe(&QueryAst::Select(Box::new(comp_expr)), &schema).unwrap();
    assert_eq!(p_comp_on.branches, p_comp_expr.branches);
    assert_eq!(
        p_comp_on.probe_query.as_ref().unwrap().sql,
        p_comp_expr.probe_query.as_ref().unwrap().sql
    );

    // USING produces distinct SQL/ShapeHash and keeps zero default-profile JoinPredicate branches.
    let mut using_stmt = base_select("booking");
    using_stmt.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "room".into(),
        alias: None,
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    let using_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(using_stmt)), &schema).unwrap();
    assert!(using_probe.branches.is_empty());
}

#[test]
fn recursive_cte_propagates_non_null_expressions_and_cycle_search_columns() {
    let schema = SchemaNullability::from_not_null([
        ("cg_node".into(), vec!["node_key".into()]),
        ("cg_edge".into(), vec!["src_key".into(), "dst_key".into()]),
    ]);

    // Chained non-recursive CTE (`hub_nodes`) + recursive CTE (`impact_walk`) with
    // non-null counter expression (`depth + 1`), SEARCH, and CYCLE columns.
    let hub_base = SelectStmt {
        schema: None,
        table: "cg_edge".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![SelectItem::Expr {
            expr: col(Some("cg_edge"), "src_key"),
            alias: Some("node_key".into()),
        }],
        joins: Vec::new(),
        filter: None,
        group_by: vec![GroupByItem::Expr(col(Some("cg_edge"), "src_key"))],
        having: Some(Expr::Binary {
            left: Box::new(func("count", vec![Expr::Star])),
            op: BinOp::Gt,
            right: Box::new(i32_p(20)),
        }),
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };

    let walk_base = SelectStmt {
        schema: None,
        table: "cg_node".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("cg_node".into()),
                name: "node_key".into(),
            }),
            SelectItem::Expr {
                expr: i32_p(0),
                alias: Some("depth".into()),
            },
        ],
        joins: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("cg_node"), "node_key")),
            op: BinOp::Eq,
            right: Box::new(txt_p("root")),
        }),
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };

    let walk_step = SelectStmt {
        schema: None,
        table: "impact_walk".into(),
        table_alias: None,
        is_cte_ref: true,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("cg_edge".into()),
                name: "dst_key".into(),
            }),
            SelectItem::Expr {
                expr: Expr::Binary {
                    left: Box::new(col(Some("impact_walk"), "depth")),
                    op: BinOp::Add,
                    right: Box::new(i32_p(1)),
                },
                alias: Some("depth".into()),
            },
        ],
        joins: vec![
            JoinClause {
                kind: JoinKind::Inner,
                schema: None,
                table: "cg_edge".into(),
                alias: None,
                condition: JoinCondition::On(vec![(
                    "cg_edge".into(),
                    "src_key".into(),
                    "impact_walk".into(),
                    "node_key".into(),
                )]),
                extra_filter: None,
                lateral_subquery: None,
                unnest: None,
                origin: None,
            },
            JoinClause {
                kind: JoinKind::Left,
                schema: None,
                table: "hub_nodes".into(),
                alias: None,
                condition: JoinCondition::OnExpr(Expr::Binary {
                    left: Box::new(col(Some("hub_nodes"), "node_key")),
                    op: BinOp::Eq,
                    right: Box::new(col(Some("impact_walk"), "node_key")),
                }),
                extra_filter: None,
                lateral_subquery: None,
                unnest: None,
                origin: None,
            },
        ],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(col(Some("impact_walk"), "depth")),
                op: BinOp::Lt,
                right: Box::new(i32_p(4)),
            }),
            op: BinOp::And,
            right: Box::new(Expr::IsNull(Box::new(col(Some("hub_nodes"), "node_key")))),
        }),
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };

    let main_sel = SelectStmt {
        schema: None,
        table: "impact_walk".into(),
        table_alias: None,
        is_cte_ref: true,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("impact_walk".into()),
                name: "node_key".into(),
            }),
            SelectItem::Column(SelectColumn {
                table: Some("impact_walk".into()),
                name: "depth".into(),
            }),
        ],
        joins: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Not(Box::new(col(Some("impact_walk"), "is_cycle")))),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(col(Some("impact_walk"), "seq")),
                op: BinOp::Gt,
                right: Box::new(i32_p(0)),
            }),
        }),
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };

    let ast = QueryAst::With(Box::new(WithStmt {
        ctes: vec![
            CteDef {
                name: "hub_nodes".into(),
                columns: Vec::new(),
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(hub_base)),
                recursive_step: None,
                search: None,
                cycle: None,
            },
            CteDef {
                name: "impact_walk".into(),
                columns: vec!["node_key".into(), "depth".into()],
                recursive: true,
                materialized: None,
                base: QueryAst::Select(Box::new(walk_base)),
                recursive_step: Some((true, QueryAst::Select(Box::new(walk_step)))),
                search: Some(CteSearch {
                    order: SearchOrder::Depth,
                    by_columns: vec!["node_key".into()],
                    set_column: "seq".into(),
                }),
                cycle: Some(CteCycle {
                    columns: vec!["node_key".into()],
                    set_column: "is_cycle".into(),
                    using_column: "path".into(),
                }),
            },
        ],
        main: QueryAst::Select(Box::new(main_sel)),
        tag: None,
    }));

    let probe = compile_coverage_probe(&ast, &schema).unwrap();
    let unknown_branches: Vec<_> = probe
        .branches
        .iter()
        .filter(|b| b.outcome == "unknown")
        .collect();
    assert!(
        unknown_branches.is_empty(),
        "non-null recursive CTE expressions and CYCLE/SEARCH columns must not emit :unknown branches: {unknown_branches:?}"
    );
    assert_golden_snapshot!(
        "recursive_cte_non_null_propagation",
        probe.probe_query.as_ref().unwrap().sql
    );
}
