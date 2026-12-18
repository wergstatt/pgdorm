//! Unit tests for typed AST reference collectors (`refs.rs`).
#![allow(clippy::expect_used, clippy::too_many_lines)]

use pgdorm_compiler::{
    query_referenced_functions, referenced_columns, referenced_functions, BinOp, CteDef, Expr,
    ExtractField, FuncExpr, FuncName, GroupByItem, JoinClause, JoinCondition, JoinKind, OrderBy,
    QueryAst, SelectItem, SelectStmt, SetOpKind, SetOpStmt, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

fn call(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse(name).expect("valid func name"),
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    }))
}

fn minimal_select(table: &str) -> SelectStmt {
    SelectStmt {
        schema: None,
        table: table.to_owned(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: Vec::new(),
        joins: Vec::new(),
        filter: None,
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

fn order_expr(expr: Expr) -> OrderBy {
    OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(expr),
    }
}

#[test]
fn referenced_columns_walks_all_expr_variants() {
    let sub = Box::new(SelectStmt {
        filter: Some(col(Some("other"), "ignored_subquery_col")),
        ..minimal_select("other")
    });
    let tree = Expr::Tuple(vec![
        col(Some("NEW"), "alpha"),
        col(Some("OLD"), "alpha"), // duplicate deduplicated
        Expr::Binary {
            left: Box::new(col(None, "beta")),
            op: BinOp::Add,
            right: Box::new(Expr::AtTimeZone {
                expr: Box::new(col(Some("NEW"), "gamma")),
                tz: Box::new(Expr::Param {
                    value: Value::Text("UTC".to_owned()),
                    pg_type: PgType::Text,
                }),
            }),
        },
        Expr::UnaryMinus(Box::new(Expr::Cast {
            expr: Box::new(col(None, "delta")),
            pg_type: PgType::Int8,
        })),
        Expr::InList {
            expr: Box::new(col(None, "eps")),
            list: vec![col(None, "zeta")],
            negated: false,
        },
        Expr::Between {
            expr: Box::new(col(None, "eta")),
            low: Box::new(col(None, "theta")),
            high: Box::new(col(None, "iota")),
            negated: false,
        },
        Expr::Case {
            whens: vec![(col(None, "kappa"), col(None, "lambda"))],
            else_expr: Some(Box::new(col(None, "mu"))),
        },
        Expr::InSubquery {
            expr: Box::new(col(None, "nu")),
            subquery: sub.clone(),
            negated: false,
        },
        Expr::Exists {
            subquery: sub.clone(),
            negated: false,
        },
        Expr::ScalarSubquery(sub),
        Expr::Extract {
            field: ExtractField::Year,
            source: Box::new(col(None, "xi")),
        },
        Expr::Null,
        Expr::Star,
    ]);

    assert_eq!(
        referenced_columns(&tree),
        vec![
            "alpha", "beta", "gamma", "delta", "eps", "zeta", "eta", "theta", "iota", "kappa",
            "lambda", "mu", "nu", "xi",
        ]
    );
}

#[test]
fn referenced_functions_walks_window_filter_and_subqueries() {
    let mut sub = minimal_select("rate");
    sub.items
        .push(SelectItem::Distinct(vec![call("fn_distinct", vec![])]));
    sub.items.push(SelectItem::Expr {
        expr: call("fn_item", vec![]),
        alias: None,
    });
    sub.filter = Some(call("fn_where", vec![]));
    sub.having = Some(call("fn_having", vec![]));
    sub.group_by = vec![
        GroupByItem::Expr(call("fn_grp", vec![])),
        GroupByItem::Rollup(vec![call("fn_rollup", vec![])]),
        GroupByItem::Cube(vec![call("fn_cube", vec![])]),
        GroupByItem::GroupingSets(vec![vec![call("fn_gset", vec![])]]),
    ];
    sub.order_by = vec![order_expr(call("fn_order", vec![]))];

    let mut lat = minimal_select("guest");
    lat.filter = Some(call("fn_lat", vec![]));
    sub.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: "guest".to_owned(),
        alias: None,
        condition: JoinCondition::OnExpr(call("fn_on", vec![])),
        extra_filter: Some(call("fn_extra", vec![])),
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(lat)))),
        unnest: None,
        origin: None,
    });

    let win_func = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("Public.My_Agg").expect("valid"),
        args: vec![call("fn_arg", vec![])],
        distinct: false,
        order_by: vec![order_expr(call("fn_agg_ord", vec![]))],
        within_group: vec![order_expr(call("fn_wg", vec![]))],
        filter: Some(Box::new(call("fn_flt", vec![]))),
        over: Some(WindowSpec {
            partition_by: vec![call("fn_part", vec![])],
            order_by: vec![order_expr(call("fn_win_ord", vec![]))],
            frame: None,
        }),
    }));

    let root = Expr::Tuple(vec![
        win_func,
        Expr::Exists {
            subquery: Box::new(sub.clone()),
            negated: false,
        },
        Expr::InSubquery {
            expr: Box::new(call("fn_in_lhs", vec![])),
            subquery: Box::new(SelectStmt {
                filter: Some(call("fn_in_sub", vec![])),
                ..minimal_select("t")
            }),
            negated: false,
        },
        Expr::ScalarSubquery(Box::new(SelectStmt {
            filter: Some(call("fn_scalar_sub", vec![])),
            ..minimal_select("t")
        })),
    ]);

    let fns = referenced_functions(&root);
    for expected in [
        "public.my_agg",
        "fn_arg",
        "fn_flt",
        "fn_agg_ord",
        "fn_wg",
        "fn_part",
        "fn_win_ord",
        "fn_distinct",
        "fn_item",
        "fn_on",
        "fn_extra",
        "fn_lat",
        "fn_where",
        "fn_having",
        "fn_grp",
        "fn_rollup",
        "fn_cube",
        "fn_gset",
        "fn_order",
        "fn_in_lhs",
        "fn_in_sub",
        "fn_scalar_sub",
    ] {
        assert!(
            fns.iter().any(|f| f == expected),
            "missing {expected} in {fns:?}"
        );
    }

    let sel_ast = QueryAst::Select(Box::new(sub));
    let sel_fns = query_referenced_functions(&sel_ast);
    assert!(sel_fns.iter().any(|f| f == "fn_where"));
    assert!(sel_fns.iter().any(|f| f == "fn_lat"));
    assert!(sel_fns.iter().any(|f| f == "fn_order"));

    let cte_ast = QueryAst::With(Box::new(WithStmt {
        ctes: vec![CteDef {
            name: "c".to_owned(),
            columns: Vec::new(),
            recursive: true,
            materialized: None,
            base: QueryAst::SetOp(Box::new(SetOpStmt {
                op: SetOpKind::UnionAll,
                left: QueryAst::Select(Box::new(SelectStmt {
                    filter: Some(call("fn_left", vec![])),
                    ..minimal_select("a")
                })),
                right: QueryAst::Select(Box::new(SelectStmt {
                    filter: Some(call("fn_right", vec![])),
                    ..minimal_select("b")
                })),
                order_by: vec![order_expr(call("fn_set_ord", vec![]))],
                limit: None,
                tag: None,
            })),
            recursive_step: Some((
                true,
                QueryAst::Select(Box::new(SelectStmt {
                    filter: Some(call("fn_rec", vec![])),
                    ..minimal_select("r")
                })),
            )),
            search: None,
            cycle: None,
        }],
        main: QueryAst::Select(Box::new(SelectStmt {
            filter: Some(call("fn_main", vec![])),
            ..minimal_select("c")
        })),
        tag: None,
    }));
    assert_eq!(
        query_referenced_functions(&cte_ast),
        vec!["fn_left", "fn_right", "fn_set_ord", "fn_rec", "fn_main"]
    );

    let like_esc = Expr::LikeEscape {
        expr: Box::new(call("fn_like_lhs", vec![col(None, "name")])),
        pattern: Box::new(call("fn_like_pat", vec![col(None, "pat")])),
        escape: Box::new(call("fn_like_esc", vec![col(None, "esc")])),
        negated: false,
        case_insensitive: true,
    };
    assert_eq!(
        referenced_functions(&like_esc),
        vec!["fn_like_lhs", "fn_like_pat", "fn_like_esc"]
    );
    assert_eq!(referenced_columns(&like_esc), vec!["name", "pat", "esc"]);
}

#[test]
fn query_referenced_and_unknown_functions_walk_dml_and_annotated_exprs() {
    use pgdorm_compiler::{
        query_unknown_func_names, DeleteStmt, ExprOrigin, InsertFromSelectStmt, InsertManyStmt,
        InsertStmt, InsertValue, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem,
        MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction, ReturningItem,
        UpdateStmt, UpdateValue,
    };

    let oc = Some(OnConflict {
        target_columns: vec!["id".into()],
        action: OnConflictAction::DoUpdate {
            sets: vec![("v".into(), UpdateValue::Expr(call("ext.oc_set", vec![])))],
            where_clause: Some(Box::new(call("ext.oc_where", vec![]))),
        },
    });
    let ret = vec![ReturningItem::Expr {
        expr: Expr::Annotated {
            expr: Box::new(call("ext.ret_fn", vec![])),
            origin: ExprOrigin::SeekCursor,
        },
        alias: None,
    }];

    let ins = QueryAst::Insert(Box::new(InsertStmt {
        schema: None,
        table: "t".into(),
        columns: vec!["a".into()],
        values: vec![InsertValue::Expr(call("ext.ins_val", vec![]))],
        on_conflict: oc.clone(),
        returning: ret.clone(),
        tag: None,
    }));
    assert_eq!(
        query_unknown_func_names(&ins),
        vec!["ext.ins_val", "ext.oc_set", "ext.oc_where", "ext.ret_fn"]
    );

    let ins_many = QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema: None,
        table: "t".into(),
        columns: vec!["a".into()],
        column_types: vec![PgType::Text],
        column_arrays: vec![vec![Value::Null]],
        column_defaults: vec![Some((vec![false], Some("ext.def_fn(lower('x'))".into())))],
        on_conflict: oc.clone(),
        returning: ret.clone(),
        tag: None,
    }));
    assert_eq!(
        query_unknown_func_names(&ins_many),
        vec!["ext.def_fn", "ext.oc_set", "ext.oc_where", "ext.ret_fn"]
    );

    let ins_sel = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema: None,
        table: "t".into(),
        columns: vec!["a".into()],
        source: QueryAst::Select(Box::new(SelectStmt {
            filter: Some(call("ext.src_fn", vec![])),
            ..minimal_select("s")
        })),
        on_conflict: oc,
        returning: ret.clone(),
        tag: None,
    }));
    assert_eq!(
        query_unknown_func_names(&ins_sel),
        vec!["ext.oc_set", "ext.oc_where", "ext.ret_fn", "ext.src_fn"]
    );

    let upd = QueryAst::Update(Box::new(UpdateStmt {
        schema: None,
        table: "t".into(),
        table_alias: None,
        sets: vec![("a".into(), UpdateValue::Expr(call("ext.upd_set", vec![])))],
        from: vec![],
        filter: Some(call("ext.upd_where", vec![])),
        returning: ret.clone(),
        tag: None,
        origin: None,
    }));
    assert_eq!(
        query_unknown_func_names(&upd),
        vec!["ext.ret_fn", "ext.upd_set", "ext.upd_where"]
    );

    let del = QueryAst::Delete(Box::new(DeleteStmt {
        schema: None,
        table: "t".into(),
        table_alias: None,
        using: vec![],
        filter: Some(call("ext.del_where", vec![])),
        returning: ret,
        tag: None,
    }));
    assert_eq!(
        query_unknown_func_names(&del),
        vec!["ext.del_where", "ext.ret_fn"]
    );

    let mg = QueryAst::Merge(Box::new(MergeStmt {
        target_schema: None,
        target_table: "t".into(),
        source: MergeSource::Select(Box::new(SelectStmt {
            filter: Some(call("ext.mg_src", vec![])),
            ..minimal_select("s")
        })),
        on: vec![("id".into(), "id".into())],
        on_never: false,
        target_filter: Some(call("ext.mg_tf", vec![])),
        clauses: vec![
            MergeClause {
                kind: MergeMatchKind::Matched,
                condition: Some(call("ext.mg_cond", vec![])),
                action: MergeAction::Update {
                    sets: vec![("a".into(), MergeValue::Expr(call("ext.mg_upd", vec![])))],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![("a".into(), MergeValue::Expr(call("ext.mg_ins", vec![])))],
                },
            },
            MergeClause {
                kind: MergeMatchKind::NotMatchedBySource,
                condition: None,
                action: MergeAction::Delete,
            },
        ],
        returning: vec![MergeReturningItem::Expr {
            expr: call("ext.mg_ret", vec![]),
            alias: None,
        }],
        tag: None,
    }));
    assert_eq!(
        query_unknown_func_names(&mg),
        vec![
            "ext.mg_cond",
            "ext.mg_ins",
            "ext.mg_ret",
            "ext.mg_src",
            "ext.mg_tf",
            "ext.mg_upd",
        ]
    );
}
