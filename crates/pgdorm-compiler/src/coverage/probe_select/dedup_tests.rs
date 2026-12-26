use pgdorm_ir::{PgType, Value};

use crate::ast::{
    BinOp, Expr, ExprOrigin, FuncExpr, FuncName, SelectColumn, SelectItem, SelectStmt,
};
use crate::compose::QueryAst;
use crate::coverage::{compile_coverage_probe, SchemaNullability};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

fn bin(left: Expr, op: BinOp, right: Expr) -> Expr {
    Expr::Binary {
        left: Box::new(left),
        op,
        right: Box::new(right),
    }
}

fn bool_param(v: bool) -> Expr {
    Expr::Param {
        value: Value::Bool(v),
        pg_type: PgType::Bool,
    }
}

fn i32_param(v: i32) -> Expr {
    Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    }
}

fn select_from(schema: Option<&str>, table: &str, alias: Option<&str>) -> SelectStmt {
    SelectStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        table_alias: alias.map(str::to_owned),
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![SelectItem::Column(SelectColumn {
            table: alias.map(str::to_owned),
            name: "id".to_owned(),
        })],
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

fn filter_lines_with_exists(sql: &str) -> Vec<&str> {
    sql.lines()
        .filter(|line| line.contains("FILTER (WHERE") && line.contains("EXISTS"))
        .collect()
}

#[test]
fn three_level_nested_correlated_exists_emits_each_subquery_once() {
    let schema = SchemaNullability::from_not_null([
        ("dorm.campus".into(), vec!["id".into(), "active".into()]),
        (
            "dorm.building".into(),
            vec!["id".into(), "campus_id".into(), "enabled".into()],
        ),
        (
            "dorm.room".into(),
            vec!["id".into(), "building_id".into(), "open".into()],
        ),
        (
            "dorm.booking".into(),
            vec!["id".into(), "room_id".into(), "confirmed".into()],
        ),
    ]);

    let mut lvl3 = select_from(Some("dorm"), "booking", Some("bk"));
    lvl3.filter = Some(bin(
        Expr::Annotated {
            expr: Box::new(bin(
                col(Some("bk"), "room_id"),
                BinOp::Eq,
                col(Some("rm"), "id"),
            )),
            origin: ExprOrigin::SemiJoinCorrelation,
        },
        BinOp::And,
        bin(col(Some("bk"), "confirmed"), BinOp::Eq, bool_param(true)),
    ));

    let mut lvl2 = select_from(Some("dorm"), "room", Some("rm"));
    lvl2.filter = Some(bin(
        Expr::Annotated {
            expr: Box::new(bin(
                col(Some("rm"), "building_id"),
                BinOp::Eq,
                col(Some("b"), "id"),
            )),
            origin: ExprOrigin::SemiJoinCorrelation,
        },
        BinOp::And,
        bin(
            bin(col(Some("rm"), "open"), BinOp::Eq, bool_param(true)),
            BinOp::And,
            Expr::Exists {
                subquery: Box::new(lvl3),
                negated: false,
            },
        ),
    ));

    let mut lvl1 = select_from(Some("dorm"), "building", Some("b"));
    lvl1.filter = Some(bin(
        Expr::Annotated {
            expr: Box::new(bin(
                col(Some("b"), "campus_id"),
                BinOp::Eq,
                col(Some("c"), "id"),
            )),
            origin: ExprOrigin::SemiJoinCorrelation,
        },
        BinOp::And,
        bin(
            bin(col(Some("b"), "enabled"), BinOp::Eq, bool_param(true)),
            BinOp::And,
            Expr::Exists {
                subquery: Box::new(lvl2),
                negated: false,
            },
        ),
    ));

    let mut outer = select_from(Some("dorm"), "campus", Some("c"));
    outer.filter = Some(bin(
        bin(col(Some("c"), "active"), BinOp::Eq, bool_param(true)),
        BinOp::And,
        Expr::Exists {
            subquery: Box::new(lvl1),
            negated: false,
        },
    ));

    let probe = compile_coverage_probe(&QueryAst::Select(Box::new(outer)), &schema);
    assert!(probe.is_ok(), "probe compile failed: {probe:?}");
    let sql = probe
        .ok()
        .and_then(|p| p.probe_query)
        .map(|q| q.sql)
        .unwrap_or_default();

    assert!(
        filter_lines_with_exists(&sql).is_empty(),
        "EXISTS must never be duplicated inside FILTER (WHERE ...) arms:\n{sql}"
    );
    // 3 nested levels -> 1 `_cov_sq0` per level (3 + 2 + 1 = 6 EXISTS keywords total, vs 24 before).
    assert_eq!(
        sql.matches("AS _cov_sq0 ON TRUE").count(),
        3,
        "expected one _cov_sq0 lateral per correlated EXISTS level:\n{sql}"
    );
    assert_eq!(
        sql.matches("EXISTS (").count(),
        6,
        "expected minimal 3+2+1 EXISTS clauses across all 3 levels:\n{sql}"
    );
    assert!(sql.contains("(_cov_sq0._v) IS TRUE"));
    assert!(sql.contains("(_cov_sq0._v) IS FALSE"));
}

#[test]
fn chained_sibling_exists_and_or_preserve_guards_and_unqualified_stage_refs() {
    let schema = SchemaNullability::from_not_null([
        ("dorm.room".into(), vec!["id".into(), "flag".into()]),
        ("dorm.booking".into(), vec!["room_id".into()]),
        ("dorm.audit".into(), vec!["room_id".into()]),
    ]);

    let make_corr = |tbl: &str| {
        let mut sub = select_from(Some("dorm"), tbl, None);
        sub.filter = Some(bin(
            col(Some(tbl), "room_id"),
            BinOp::Eq,
            col(Some("room"), "id"),
        ));
        Expr::Exists {
            subquery: Box::new(sub),
            negated: false,
        }
    };

    // Single-table unqualified outer stage with chained `EXISTS(booking) AND EXISTS(audit)`.
    let mut chained = select_from(Some("dorm"), "room", None);
    chained.filter = Some(bin(make_corr("booking"), BinOp::And, make_corr("audit")));
    let sql_and = compile_coverage_probe(&QueryAst::Select(Box::new(chained)), &schema)
        .ok()
        .and_then(|p| p.probe_query)
        .map(|q| q.sql)
        .unwrap_or_default();

    assert_eq!(sql_and.matches("EXISTS (").count(), 2, "{sql_and}");
    assert!(sql_and.contains("AS _cov_sq0 ON TRUE"), "{sql_and}");
    assert!(sql_and.contains("AS _cov_sq1 ON TRUE"), "{sql_and}");
    // Even with `qualify == false`, `_cov_sq0._v` and `_cov_sq1._v` stay qualified.
    assert!(
        sql_and.contains("(_cov_sq0._v AND _cov_sq1._v) IS TRUE"),
        "{sql_and}"
    );
    // Both `_cov_sq1` and `_cov_lat1` reuse `_cov_sq0._v` in their short-circuit guard.
    assert_eq!(
        sql_and
            .matches("SELECT CASE WHEN ((_cov_sq0._v) IS NOT FALSE) THEN")
            .count(),
        2,
        "expected both _cov_sq1 and _cov_lat1 guards to reference _cov_sq0._v:\n{sql_and}"
    );

    // `OR` short-circuits via `IS NOT TRUE`.
    let mut or_stmt = select_from(Some("dorm"), "room", None);
    or_stmt.filter = Some(bin(
        bin(col(None, "flag"), BinOp::Eq, bool_param(true)),
        BinOp::Or,
        make_corr("booking"),
    ));
    let sql_or = compile_coverage_probe(&QueryAst::Select(Box::new(or_stmt)), &schema)
        .ok()
        .and_then(|p| p.probe_query)
        .map(|q| q.sql)
        .unwrap_or_default();
    assert_eq!(sql_or.matches("EXISTS (").count(), 1, "{sql_or}");
    assert!(
        sql_or.contains("SELECT CASE WHEN ((flag = $1) IS NOT TRUE) THEN (EXISTS"),
        "{sql_or}"
    );
}

#[test]
fn strict_direct_bools_typed_scalar_subquery_and_tableless_select() {
    let schema = SchemaNullability::from_not_null([
        ("dorm.room".into(), vec!["id".into(), "active".into()]),
        (
            "dorm.booking".into(),
            vec!["room_id".into(), "nights".into()],
        ),
    ]);

    // 1) Strict DISTINCT + LIMIT deduplicates CountGt and ExistsAst in DirectBools.
    let mut strict_sel = select_from(Some("dorm"), "room", None);
    strict_sel.items = vec![
        SelectItem::Distinct(Vec::new()),
        SelectItem::Column(SelectColumn {
            table: None,
            name: "id".into(),
        }),
    ];
    strict_sel.limit = Some(5);
    let strict_sql = compile_coverage_probe(
        &QueryAst::Select(Box::new(strict_sel)),
        &schema.clone().with_strict(true),
    )
    .ok()
    .and_then(|p| p.probe_query)
    .map(|q| q.sql)
    .unwrap_or_default();
    assert!(strict_sql.contains("FROM LATERAL ("), "{strict_sql}");
    assert!(
        strict_sql.contains("_cov_sq0._v, NOT (_cov_sq0._v), _cov_sq1._v, NOT (_cov_sq1._v)"),
        "{strict_sql}"
    );
    assert_eq!(strict_sql.matches("_cov_cl").count(), 1, "{strict_sql}");

    // 2) Guarded typed ScalarSubquery uses `END AS _v` (no `ELSE false` type mismatch).
    let mut max_sub = select_from(Some("dorm"), "booking", Some("b"));
    max_sub.items = vec![SelectItem::Expr {
        expr: Expr::Func(Box::new(FuncExpr {
            name: FuncName::known_builtin("max"),
            args: vec![col(Some("b"), "nights")],
            distinct: false,
            order_by: Vec::new(),
            within_group: Vec::new(),
            filter: None,
            over: None,
        })),
        alias: None,
    }];
    max_sub.filter = Some(bin(
        col(Some("b"), "room_id"),
        BinOp::Eq,
        col(Some("r"), "id"),
    ));
    let mut scalar_outer = select_from(Some("dorm"), "room", Some("r"));
    scalar_outer.filter = Some(bin(
        bin(col(Some("r"), "active"), BinOp::Eq, bool_param(true)),
        BinOp::And,
        bin(
            Expr::ScalarSubquery(Box::new(max_sub)),
            BinOp::Gt,
            i32_param(2),
        ),
    ));
    let scalar_sql = compile_coverage_probe(&QueryAst::Select(Box::new(scalar_outer)), &schema)
        .ok()
        .and_then(|p| p.probe_query)
        .map(|q| q.sql)
        .unwrap_or_default();
    assert_eq!(
        scalar_sql.matches("max(b.nights)").count(),
        1,
        "{scalar_sql}"
    );
    assert!(scalar_sql.contains(") END AS _v"), "{scalar_sql}");
    assert!(!scalar_sql.contains("ELSE false END AS _v"), "{scalar_sql}");

    // 3) Tableless SELECT with EXISTS must never emit `LEFT JOIN LATERAL` without a `FROM`.
    let mut inner = select_from(Some("dorm"), "room", None);
    inner.filter = Some(bin(col(None, "id"), BinOp::Gt, i32_param(0)));
    let mut tableless = select_from(None, "", None);
    tableless.items = vec![SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::Exists {
                    subquery: Box::new(inner),
                    negated: false,
                },
                i32_param(1),
            )],
            else_expr: Some(Box::new(i32_param(0))),
        },
        alias: Some("ok".into()),
    }];
    let tl_sql = compile_coverage_probe(&QueryAst::Select(Box::new(tableless)), &schema)
        .ok()
        .and_then(|p| p.probe_query)
        .map(|q| q.sql)
        .unwrap_or_default();
    assert!(!tl_sql.contains("LEFT JOIN LATERAL"), "{tl_sql}");
}
