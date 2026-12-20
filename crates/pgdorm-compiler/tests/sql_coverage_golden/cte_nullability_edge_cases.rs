//! Edge-case coverage tests for CTE non-nullability fixed-point convergence, SetOps,
//! wildcard expansion, nested WITH shadowing, and recursive arity fallbacks.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteCycle, CteDef, Expr, QueryAst, SchemaNullability,
    SelectColumn, SelectItem, SelectStmt, SetOpKind, SetOpStmt, SqlBranchKind, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col};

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

fn simple_sel(table: &str, is_cte_ref: bool, items: Vec<SelectItem>) -> SelectStmt {
    let mut s = base_select(table);
    s.schema = None;
    s.is_cte_ref = is_cte_ref;
    s.items = items;
    s
}

fn col_item(table: &str, name: &str) -> SelectItem {
    SelectItem::Column(SelectColumn {
        table: Some(table.into()),
        name: name.into(),
    })
}

fn plain_cte(name: &str, base: QueryAst) -> CteDef {
    CteDef {
        name: name.into(),
        columns: Vec::new(),
        recursive: false,
        materialized: None,
        base,
        recursive_step: None,
        search: None,
        cycle: None,
    }
}

fn has_where_unknown(ast: &QueryAst, schema: &SchemaNullability) -> bool {
    compile_coverage_probe(ast, schema)
        .unwrap()
        .branches
        .into_iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown")
}

fn cte_node_key_has_unknown(cte: CteDef, schema: &SchemaNullability) -> bool {
    let mut main = simple_sel(&cte.name, true, vec![col_item(&cte.name, "node_key")]);
    main.filter = Some(Expr::Binary {
        left: Box::new(col(Some(&cte.name), "node_key")),
        op: BinOp::Eq,
        right: Box::new(txt_p("k")),
    });
    has_where_unknown(
        &QueryAst::With(Box::new(WithStmt {
            ctes: vec![cte],
            main: QueryAst::Select(Box::new(main)),
            tag: None,
        })),
        schema,
    )
}

#[test]
fn recursive_cte_fixed_point_preserves_unknown_when_step_or_setop_introduces_nulls() {
    let schema = SchemaNullability::from_not_null([
        ("cg_node".into(), vec!["node_key".into()]),
        ("cg_edge".into(), vec!["src_key".into(), "dst_key".into()]),
    ]);

    // 1) Recursive step swaps `(a, b)` where base is `(node_key NOT NULL, label NULLABLE)` ->
    //    fixed-point converges to BOTH columns nullable.
    let swap_base = simple_sel(
        "cg_node",
        false,
        vec![
            col_item("cg_node", "node_key"),
            col_item("cg_node", "label"),
        ],
    );
    let swap_step = simple_sel(
        "swap_cte",
        true,
        vec![col_item("swap_cte", "b"), col_item("swap_cte", "a")],
    );
    let mut swap_main = simple_sel("swap_cte", true, vec![col_item("swap_cte", "a")]);
    swap_main.filter = Some(Expr::Binary {
        left: Box::new(col(Some("swap_cte"), "a")),
        op: BinOp::Eq,
        right: Box::new(txt_p("k")),
    });
    let swap_ast = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "swap_cte".into(),
            columns: vec!["a".into(), "b".into()],
            recursive: true,
            materialized: None,
            base: QueryAst::Select(Box::new(swap_base)),
            recursive_step: Some((true, QueryAst::Select(Box::new(swap_step)))),
            search: None,
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(swap_main)),
        tag: None,
    }));
    assert!(has_where_unknown(&swap_ast, &schema));

    // 2) SetOp CTE intersecting non-null + nullable arms keeps unknown, while SELECT * CTE
    //    preserves single-table non-null columns and nested WITH propagates cleanly.
    let non_null_arm = simple_sel("cg_node", false, vec![col_item("cg_node", "node_key")]);
    let nullable_arm = simple_sel(
        "cg_node",
        false,
        vec![SelectItem::Expr {
            expr: Expr::Null,
            alias: Some("node_key".into()),
        }],
    );
    let setop_cte = plain_cte(
        "mixed_keys",
        QueryAst::SetOp(Box::new(SetOpStmt {
            op: SetOpKind::UnionAll,
            left: QueryAst::Select(Box::new(non_null_arm.clone())),
            right: QueryAst::Select(Box::new(nullable_arm)),
            order_by: Vec::new(),
            limit: None,
            tag: None,
        })),
    );
    let star_cte = plain_cte(
        "star_nodes",
        QueryAst::Select(Box::new(simple_sel(
            "cg_node",
            false,
            vec![SelectItem::Expr {
                expr: Expr::Star,
                alias: None,
            }],
        ))),
    );
    let nested_with_cte = plain_cte(
        "wrapped_nodes",
        QueryAst::With(Box::new(WithStmt {
            ctes: vec![plain_cte(
                "inner_seed",
                QueryAst::Select(Box::new(non_null_arm.clone())),
            )],
            main: QueryAst::Select(Box::new(simple_sel(
                "inner_seed",
                true,
                vec![col_item("inner_seed", "node_key")],
            ))),
            tag: None,
        })),
    );

    assert!(cte_node_key_has_unknown(setop_cte, &schema));
    assert!(!cte_node_key_has_unknown(star_cte, &schema));
    assert!(!cte_node_key_has_unknown(nested_with_cte, &schema));

    // 3) Single-star CTE over another CTE, DISTINCT items, and unaliased column exprs.
    let distinct_cte = plain_cte(
        "dist_nodes",
        QueryAst::Select(Box::new(simple_sel(
            "cg_node",
            false,
            vec![
                SelectItem::Distinct(vec![]),
                SelectItem::Expr {
                    expr: col(Some("cg_node"), "node_key"),
                    alias: None,
                },
            ],
        ))),
    );
    let star_from_cte = plain_cte(
        "copy_nodes",
        QueryAst::Select(Box::new(simple_sel(
            "dist_nodes",
            true,
            vec![SelectItem::Expr {
                expr: Expr::Star,
                alias: None,
            }],
        ))),
    );
    let mut copy_main = simple_sel("copy_nodes", true, vec![col_item("copy_nodes", "node_key")]);
    copy_main.filter = Some(Expr::Binary {
        left: Box::new(col(Some("copy_nodes"), "node_key")),
        op: BinOp::Eq,
        right: Box::new(txt_p("k")),
    });
    assert!(!has_where_unknown(
        &QueryAst::With(Box::new(WithStmt {
            ctes: vec![distinct_cte, star_from_cte],
            main: QueryAst::Select(Box::new(copy_main)),
            tag: None,
        })),
        &schema,
    ));

    // 4) Inner CTE shadowing outer CTE with wildcard (`SELECT *, col`) does not inherit NOT NULL.
    let inner_shadow_base = simple_sel(
        "cg_node",
        false,
        vec![
            SelectItem::Expr {
                expr: Expr::Star,
                alias: None,
            },
            col_item("cg_node", "node_key"),
        ],
    );
    let mut shadow_main = simple_sel("s_cte", true, vec![col_item("s_cte", "node_key")]);
    shadow_main.filter = Some(Expr::Binary {
        left: Box::new(col(Some("s_cte"), "node_key")),
        op: BinOp::Eq,
        right: Box::new(txt_p("k")),
    });
    let inner_with = QueryAst::With(Box::new(WithStmt {
        ctes: vec![plain_cte(
            "s_cte",
            QueryAst::Select(Box::new(inner_shadow_base)),
        )],
        main: QueryAst::Select(Box::new(shadow_main)),
        tag: None,
    }));
    assert!(has_where_unknown(
        &QueryAst::With(Box::new(WithStmt {
            ctes: vec![plain_cte(
                "s_cte",
                QueryAst::Select(Box::new(non_null_arm.clone())),
            )],
            main: inner_with,
            tag: None,
        })),
        &schema,
    ));

    // 5) Recursive step with `SELECT *` and mismatched SetOp arity fall back conservatively.
    let rec_star_step = CteDef {
        name: "rec_star".into(),
        columns: vec!["node_key".into()],
        recursive: true,
        materialized: None,
        base: QueryAst::Select(Box::new(non_null_arm.clone())),
        recursive_step: Some((
            true,
            QueryAst::Select(Box::new(simple_sel(
                "rec_star",
                true,
                vec![SelectItem::Expr {
                    expr: Expr::Star,
                    alias: None,
                }],
            ))),
        )),
        search: None,
        cycle: Some(CteCycle {
            columns: vec!["node_key".into()],
            set_column: "is_cycle".into(),
            using_column: "path".into(),
        }),
    };
    assert!(cte_node_key_has_unknown(rec_star_step, &schema));

    let mismatched_setop = plain_cte(
        "mismatch_so",
        QueryAst::SetOp(Box::new(SetOpStmt {
            op: SetOpKind::UnionAll,
            left: QueryAst::Select(Box::new(non_null_arm)),
            right: QueryAst::Select(Box::new(simple_sel(
                "cg_node",
                false,
                vec![
                    col_item("cg_node", "node_key"),
                    SelectItem::Expr {
                        expr: i32_p(1),
                        alias: Some("extra".into()),
                    },
                ],
            ))),
            order_by: Vec::new(),
            limit: None,
            tag: None,
        })),
    );
    assert!(cte_node_key_has_unknown(mismatched_setop, &schema));
}
