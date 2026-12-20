use crate::ast::{BinOp, Expr, SelectColumn, SelectItem, SelectStmt, SqlKeyword};
use crate::coverage::{check_probe_safety, compile_coverage_probe, SchemaNullability};
use crate::ddl_expr::compile_policy_expr;
use crate::emit::compile_select;
use crate::refs::referenced_functions;
use crate::QueryAst;

#[test]
fn sql_keyword_emits_parentheseless_and_preserves_coverage_nullability() {
    for (key, upper, sql, nullable) in [
        ("current_user", "CURRENT_USER", "CURRENT_USER", false),
        ("session_user", "SESSION_USER", "SESSION_USER", false),
        ("current_role", "CURRENT_ROLE", "CURRENT_ROLE", false),
        ("current_schema", "CURRENT_SCHEMA", "CURRENT_SCHEMA", true),
        (
            "current_catalog",
            "CURRENT_CATALOG",
            "CURRENT_CATALOG",
            false,
        ),
    ] {
        let kw = SqlKeyword::from_key(key).unwrap();
        assert_eq!(SqlKeyword::from_key(upper), Some(kw));
        assert_eq!(kw.as_key(), key);
        assert_eq!(kw.as_sql(), sql);
        assert_eq!(kw.can_be_null(), nullable);
        let expr = Expr::SqlKeyword(kw);
        assert_eq!(referenced_functions(&expr), vec![key.to_owned()]);
        let pol = compile_policy_expr(&Expr::Binary {
            left: Box::new(Expr::Column {
                table: None,
                name: "owner".into(),
            }),
            op: BinOp::Eq,
            right: Box::new(expr),
        })
        .unwrap();
        assert_eq!(pol, format!("owner = {sql}"));
    }
    assert!(SqlKeyword::from_key("now").is_none());

    let schema = SchemaNullability::from_not_null([(
        "core.room".into(),
        vec!["room_id".into(), "owner".into()],
    )]);
    let mk_sel = |kw: SqlKeyword| SelectStmt {
        schema: Some("core".into()),
        table: "room".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: None,
                name: "room_id".into(),
            }),
            SelectItem::Expr {
                expr: Expr::SqlKeyword(kw),
                alias: Some("who".into()),
            },
        ],
        joins: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(Expr::Column {
                table: None,
                name: "owner".into(),
            }),
            op: BinOp::Eq,
            right: Box::new(Expr::SqlKeyword(kw)),
        }),
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };
    let cu_sel = mk_sel(SqlKeyword::CurrentUser);
    let sql = compile_select(&cu_sel).sql;
    assert!(sql.contains("CURRENT_USER AS who") && sql.contains("WHERE owner = CURRENT_USER"));
    assert!(!sql.contains("CURRENT_USER()"));
    let cu_ast = QueryAst::Select(Box::new(cu_sel));
    assert!(check_probe_safety(&cu_ast).is_ok());
    assert!(!compile_coverage_probe(&cu_ast, &schema)
        .unwrap()
        .branches
        .iter()
        .any(|b| b.outcome == "unknown"));
    let cs_ast = QueryAst::Select(Box::new(mk_sel(SqlKeyword::CurrentSchema)));
    assert!(compile_coverage_probe(&cs_ast, &schema)
        .unwrap()
        .branches
        .iter()
        .any(|b| b.outcome == "unknown"));
}
