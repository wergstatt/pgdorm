use crate::ast::{BinOp, Expr, SelectColumn, SelectItem, SelectStmt, SqlKeyword};
use crate::coverage::{check_probe_safety, compile_coverage_probe, SchemaNullability};
use crate::ddl_expr::{compile_ddl_expr, compile_policy_expr};
use crate::emit::compile_select;
use crate::refs::referenced_functions;
use crate::QueryAst;
use pgdorm_ir::{PgType, Value};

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

#[test]
fn ddl_expr_preserves_precedence_parens_for_is_null_is_not_null_and_not() {
    let col = |name: &str| Expr::Column {
        table: Some("job".into()),
        name: name.into(),
    };
    let text = |s: &str| Expr::Param {
        value: Value::Text(s.into()),
        pg_type: PgType::Text,
    };
    let bin = |l: Expr, op: BinOp, r: Expr| Expr::Binary {
        left: Box::new(l),
        op,
        right: Box::new(r),
    };

    let kind_eq = bin(col("kind"), BinOp::Eq, text("schedule"));
    let sched_not_null = Expr::IsNotNull(Box::new(col("schedule_name")));
    let sched_null = Expr::IsNull(Box::new(col("schedule_name")));
    let not_manual = Expr::Not(Box::new(col("is_manual")));

    // Root-level predicates remain unparenthesized.
    assert_eq!(
        compile_ddl_expr(&sched_not_null).ok().as_deref(),
        Some("schedule_name IS NOT NULL")
    );
    assert_eq!(
        compile_ddl_expr(&sched_null).ok().as_deref(),
        Some("schedule_name IS NULL")
    );
    assert_eq!(
        compile_ddl_expr(&not_manual).ok().as_deref(),
        Some("NOT (is_manual)")
    );

    // Lower-precedence IS NULL / IS NOT NULL / NOT inside `=` / `<>` / `IS DISTINCT FROM`
    // must keep parentheses so PostgreSQL does not bind `=` tighter than `IS [NOT] NULL` / `NOT`.
    let eq_not_null = bin(kind_eq.clone(), BinOp::Eq, sched_not_null.clone());
    assert_eq!(
        compile_ddl_expr(&eq_not_null).ok().as_deref(),
        Some("(kind = 'schedule') = (schedule_name IS NOT NULL)")
    );
    assert_eq!(
        compile_policy_expr(&eq_not_null).ok().as_deref(),
        Some("(kind = 'schedule') = (schedule_name IS NOT NULL)")
    );

    let eq_null = bin(kind_eq.clone(), BinOp::Eq, sched_null.clone());
    assert_eq!(
        compile_ddl_expr(&eq_null).ok().as_deref(),
        Some("(kind = 'schedule') = (schedule_name IS NULL)")
    );

    let eq_not = bin(kind_eq, BinOp::Eq, not_manual.clone());
    assert_eq!(
        compile_ddl_expr(&eq_not).ok().as_deref(),
        Some("(kind = 'schedule') = (NOT (is_manual))")
    );

    let ne_nulls = bin(
        sched_not_null.clone(),
        BinOp::Ne,
        Expr::IsNull(Box::new(col("backup_name"))),
    );
    assert_eq!(
        compile_ddl_expr(&ne_nulls).ok().as_deref(),
        Some("(schedule_name IS NOT NULL) <> (backup_name IS NULL)")
    );

    let distinct_nulls = bin(
        sched_not_null.clone(),
        BinOp::IsDistinctFrom,
        Expr::IsNull(Box::new(col("backup_name"))),
    );
    assert_eq!(
        compile_ddl_expr(&distinct_nulls).ok().as_deref(),
        Some("(schedule_name IS NOT NULL) IS DISTINCT FROM (backup_name IS NULL)")
    );

    let not_is_not_null = Expr::IsNotNull(Box::new(not_manual.clone()));
    assert_eq!(
        compile_ddl_expr(&not_is_not_null).ok().as_deref(),
        Some("(NOT (is_manual)) IS NOT NULL")
    );

    let compound = bin(
        eq_not_null,
        BinOp::And,
        bin(not_manual, BinOp::And, sched_null),
    );
    assert_eq!(
        compile_ddl_expr(&compound).ok().as_deref(),
        Some("((kind = 'schedule') = (schedule_name IS NOT NULL)) AND ((NOT (is_manual)) AND (schedule_name IS NULL))")
    );
}
