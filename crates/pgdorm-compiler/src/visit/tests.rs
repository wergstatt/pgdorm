use pgdorm_ir::{PgType, Value};

use crate::ast::{
    Expr, FuncExpr, FuncName, InsertManyStmt, OrderBy, ReturningItem, SelectColumn, SelectItem,
    SelectStmt, WindowSpec,
};
use crate::compose::QueryAst;
use crate::coverage::extract::{expr_contains_aggregate, expr_contains_window, map_expr_leaves};
use crate::coverage::volatility::check_probe_safety;
use crate::coverage::ProbeSkipReason;
use crate::ddl_expr::collect_policy_subqueries;

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

fn ob(expr: Expr) -> OrderBy {
    OrderBy {
        table: None,
        column: String::new(),
        descending: false,
        nulls_first: false,
        nulls_last: false,
        expr: Some(expr),
    }
}

fn simple_sub(table: &str, filter: Option<Expr>) -> SelectStmt {
    SelectStmt {
        schema: None,
        table: table.to_owned(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![SelectItem::Column(SelectColumn {
            table: None,
            name: "id".to_owned(),
        })],
        joins: Vec::new(),
        filter,
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

fn fn_expr(name: &str, args: Vec<Expr>) -> FuncExpr {
    FuncExpr {
        name: FuncName::known_builtin(Box::leak(name.to_owned().into_boxed_str())),
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    }
}

#[test]
fn aggregate_and_window_finders_visit_all_func_clauses_and_skip_subqueries() {
    let count_star = Expr::Func(Box::new(fn_expr("count", vec![Expr::Star])));
    let mut row_num = fn_expr("row_number", Vec::new());
    row_num.over = Some(WindowSpec {
        partition_by: Vec::new(),
        order_by: vec![ob(count_star.clone())],
        frame: None,
    });
    assert!(expr_contains_aggregate(&Expr::Func(Box::new(row_num))));

    let sub_agg = Expr::ScalarSubquery(Box::new(SelectStmt {
        items: vec![SelectItem::Expr {
            expr: count_star,
            alias: None,
        }],
        ..simple_sub("t", None)
    }));
    assert!(!expr_contains_aggregate(&sub_agg));

    let mut win_fn = fn_expr("row_number", Vec::new());
    win_fn.over = Some(WindowSpec {
        partition_by: Vec::new(),
        order_by: Vec::new(),
        frame: None,
    });
    let mut agg_with_win_order = fn_expr("array_agg", vec![col(None, "x")]);
    agg_with_win_order.order_by = vec![ob(Expr::Func(Box::new(win_fn)))];
    assert!(expr_contains_window(&Expr::Func(Box::new(
        agg_with_win_order
    ))));
}

#[test]
fn probe_safety_catches_omitted_default_in_order_by_and_returning_subquery() {
    let mut agg = fn_expr("array_agg", vec![col(None, "a")]);
    agg.order_by = vec![ob(col(None, "secret_id"))];
    let mk_stmt = |ret_expr: Expr| {
        QueryAst::InsertMany(Box::new(InsertManyStmt {
            schema: None,
            table: "item".to_owned(),
            columns: vec!["a".to_owned(), "secret_id".to_owned()],
            column_types: vec![PgType::Int4, PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)], vec![Value::Null]],
            column_defaults: vec![None, Some((vec![false], None))],
            on_conflict: None,
            returning: vec![ReturningItem::Expr {
                expr: ret_expr,
                alias: None,
            }],
            tag: None,
        }))
    };
    assert_eq!(
        check_probe_safety(&mk_stmt(Expr::Func(Box::new(agg)))),
        Err(ProbeSkipReason::UnsupportedSql(
            "insert_many_server_default:secret_id".to_owned()
        ))
    );
    let sub_expr = Expr::Exists {
        subquery: Box::new(simple_sub("other", Some(col(Some("item"), "secret_id")))),
        negated: false,
    };
    assert_eq!(
        check_probe_safety(&mk_stmt(sub_expr)),
        Err(ProbeSkipReason::UnsupportedSql(
            "insert_many_server_default:secret_id".to_owned()
        ))
    );
}

#[test]
fn mapper_and_collectors_cover_eq_any_slot_and_func_order_by_and_over() {
    let slot_expr = Expr::EqAnySlot {
        expr: Box::new(col(None, "a")),
        name: "ids".to_owned(),
        elem_type: PgType::Int4,
    };
    let mapped_slot = map_expr_leaves(&slot_expr, &|e| match e {
        Expr::Column { name, .. } if name == "a" => Some(col(None, "b")),
        _ => None,
    });
    assert!(matches!(
        mapped_slot,
        Expr::EqAnySlot { expr, .. } if matches!(*expr, Expr::Column { ref name, .. } if name == "b")
    ));

    let mut f = fn_expr("array_agg", vec![col(Some("t1"), "a")]);
    f.order_by = vec![ob(col(Some("t2"), "b"))];
    f.within_group = vec![ob(col(Some("t3"), "c"))];
    f.over = Some(WindowSpec {
        partition_by: vec![col(Some("t4"), "d")],
        order_by: vec![ob(Expr::Exists {
            subquery: Box::new(simple_sub("audit_log", None)),
            negated: false,
        })],
        frame: None,
    });
    let f_expr = Expr::Func(Box::new(f));
    assert_eq!(f_expr.referenced_tables(), vec!["t1", "t2", "t3", "t4"]);

    let subs = collect_policy_subqueries(&f_expr);
    assert_eq!(subs.len(), 1);
    assert_eq!(subs[0].table, "audit_log");

    let mapped_f = map_expr_leaves(&f_expr, &|e| match e {
        Expr::Column { table, name } if name == "b" => Some(col(table.as_deref(), "b_renamed")),
        Expr::Column { table, name } if name == "d" => Some(col(table.as_deref(), "d_renamed")),
        _ => None,
    });
    assert_eq!(mapped_f.referenced_tables(), vec!["t1", "t2", "t3", "t4"]);
    if let Expr::Func(mf) = mapped_f {
        assert!(matches!(
            mf.order_by[0].expr.as_ref(),
            Some(Expr::Column { name, .. }) if name == "b_renamed"
        ));
        assert!(matches!(
            mf.over.as_ref().map(|w| &w.partition_by[0]),
            Some(Expr::Column { name, .. }) if name == "d_renamed"
        ));
    } else {
        panic!("expected Func");
    }
}

#[test]
fn map_query_preserves_truncate() {
    struct IdentityMapper;
    impl crate::visit::AstMapper for IdentityMapper {}

    let ast = QueryAst::Truncate(Box::new(crate::ast::TruncateStmt {
        schema: Some("pg_temp".into()),
        table: "stage_buf".into(),
        tag: None,
    }));
    assert_eq!(crate::visit::map_query(&ast, &mut IdentityMapper), ast);
}
