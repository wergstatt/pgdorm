//! Golden SQL compiler tests for multi-table DML, writable CTEs, QUALIFY window hoisting,
//! LATERAL/general joins, ordered/percentile aggregates, CUBE/GROUPING SETS, and PG operators.

use pgdorm_compiler::{
    compile_delete, compile_select, compile_update, compile_with_ctes, BinOp, CteDef, DeleteStmt,
    Expr, FromTable, GroupByItem, InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind,
    OrderBy, QueryAst, ReturningItem, SelectColumn, SelectItem, SelectStmt, UpdateStmt,
    UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

fn p_int(v: i64) -> Expr {
    Expr::Param {
        value: Value::Int8(v),
        pg_type: PgType::Int8,
    }
}

fn p_text(s: &str) -> Expr {
    Expr::Param {
        value: Value::Text(s.to_owned()),
        pg_type: PgType::Text,
    }
}

fn base_select(table: &str, cols: &[&str]) -> SelectStmt {
    SelectStmt {
        schema: None,
        table: table.into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: cols
            .iter()
            .map(|c| {
                SelectItem::Column(SelectColumn {
                    table: Some(table.into()),
                    name: (*c).into(),
                })
            })
            .collect(),
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

#[test]
fn golden_multi_table_update_and_delete() {
    let upd = UpdateStmt {
        schema: None,
        table: "job".into(),
        table_alias: None,
        sets: vec![(
            "score".into(),
            UpdateValue::Expr(col(Some("candidate"), "score")),
        )],
        from: vec![FromTable {
            schema: None,
            table: "candidate".into(),
            alias: None,
            is_cte_ref: false,
            unnest: None,
        }],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("job"), "job_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("candidate"), "job_id")),
        }),
        returning: vec![ReturningItem::Column("job_id".into())],
        tag: None,
        origin: None,
    };
    assert_eq!(
        compile_update(&upd).sql,
        "UPDATE job\nSET score = candidate.score\nFROM candidate\nWHERE job.job_id = candidate.job_id\nRETURNING job_id"
    );

    let del = DeleteStmt {
        schema: None,
        table: "job".into(),
        table_alias: None,
        using: vec![FromTable {
            schema: None,
            table: "old_batch".into(),
            alias: Some("b".into()),
            is_cte_ref: false,
            unnest: None,
        }],
        filter: Some(Expr::Binary {
            left: Box::new(col(Some("job"), "batch_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("b"), "batch_id")),
        }),
        returning: vec![ReturningItem::Column("job_id".into())],
        tag: None,
    };
    assert_eq!(
        compile_delete(&del).sql,
        "DELETE FROM job\nUSING old_batch AS b\nWHERE job.batch_id = b.batch_id\nRETURNING job_id"
    );
}

#[test]
fn golden_writable_ctes_preserve_param_numbering_and_shape_hash() {
    let del_cte = DeleteStmt {
        schema: None,
        table: "job".into(),
        table_alias: None,
        using: vec![],
        filter: Some(Expr::Binary {
            left: Box::new(col(None, "status")),
            op: BinOp::Eq,
            right: Box::new(p_text("expired")),
        }),
        returning: vec![ReturningItem::Column("job_id".into())],
        tag: None,
    };
    let ins_main = InsertStmt {
        schema: None,
        table: "audit_log".into(),
        columns: vec!["note".into()],
        values: vec![InsertValue::Param(
            Value::Text("purged".into()),
            PgType::Text,
        )],
        on_conflict: None,
        returning: vec![ReturningItem::Column("audit_log_id".into())],
        tag: None,
    };
    let with_stmt = WithStmt {
        ctes: vec![CteDef {
            name: "removed".into(),
            columns: vec![],
            recursive: false,
            materialized: None,
            base: QueryAst::Delete(Box::new(del_cte)),
            recursive_step: None,
            search: None,
            cycle: None,
        }],
        main: QueryAst::Insert(Box::new(ins_main)),
        tag: None,
    };
    let q1 = compile_with_ctes(&with_stmt);
    let q2 = compile_with_ctes(&with_stmt);
    assert_eq!(q1.shape_hash, q2.shape_hash);
    assert_eq!(q1.params.len(), 2);
    assert_eq!(
        q1.sql,
        concat!(
            "WITH removed AS (\n",
            "  DELETE FROM job\n",
            "  WHERE status = $1\n",
            "  RETURNING job_id\n",
            ")\n",
            "INSERT INTO audit_log (note)\n",
            "VALUES ($2)\n",
            "RETURNING audit_log_id"
        )
    );
}

fn fn_name(s: &str) -> pgdorm_compiler::FuncName {
    match pgdorm_compiler::FuncName::parse(s) {
        Ok(n) => n,
        Err(e) => panic!("invalid test func name {s:?}: {e}"),
    }
}

#[test]
fn golden_lateral_and_general_joins() {
    let mut lat = base_select("order", &["order_id"]);
    lat.filter = Some(Expr::Binary {
        left: Box::new(col(Some("order"), "total")),
        op: BinOp::Gt,
        right: Box::new(p_int(100)),
    });
    lat.limit = Some(3);

    let mut stmt = base_select("customer", &["customer_id"]);
    stmt.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("top_orders".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(lat)))),
        unnest: None,
        origin: None,
    });
    stmt.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: "region".into(),
        alias: None,
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    stmt.joins.push(JoinClause {
        kind: JoinKind::Full,
        schema: None,
        table: "tier".into(),
        alias: None,
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("customer"), "tier_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("tier"), "tier_id")),
        }),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    stmt.filter = Some(Expr::Binary {
        left: Box::new(col(Some("customer"), "active")),
        op: BinOp::Eq,
        right: Box::new(p_int(1)),
    });

    let q = compile_select(&stmt);
    assert!(q.sql.contains(
        "LEFT JOIN LATERAL (\n  SELECT \"order\".order_id\n  FROM \"order\"\n  WHERE \"order\".total > $1\n  LIMIT $2\n) AS top_orders ON TRUE"
    ));
    assert!(q.sql.contains("\nCROSS JOIN region"));
    assert!(q
        .sql
        .contains("\nFULL JOIN tier ON customer.tier_id = tier.tier_id"));
    assert!(q.sql.contains("\nWHERE customer.active = $3"));
    assert_eq!(q.params.len(), 3);
}

#[test]
fn golden_lateral_preserves_outer_table_qualification_in_single_table_subquery() {
    let mut lat = base_select("guest_review", &["title", "score"]);
    lat.schema = Some("desk".into());
    lat.filter = Some(Expr::Binary {
        left: Box::new(col(Some("guest_review"), "guest_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("guest"), "guest_id")),
    });
    lat.order_by = vec![OrderBy {
        table: Some("guest_review".into()),
        column: "score".into(),
        descending: true,
        nulls_first: false,
        nulls_last: false,
        expr: None,
    }];
    lat.limit = Some(1);

    let mut stmt = base_select("guest", &["first_name"]);
    stmt.schema = Some("desk".into());
    stmt.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("top_note".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(lat)))),
        unnest: None,
        origin: None,
    });

    let q = compile_select(&stmt);
    assert_eq!(
        q.sql,
        concat!(
            "SELECT guest.first_name\n",
            "FROM desk.guest\n",
            "LEFT JOIN LATERAL (\n",
            "  SELECT guest_review.title, guest_review.score\n",
            "  FROM desk.guest_review\n",
            "  WHERE guest_review.guest_id = guest.guest_id\n",
            "  ORDER BY guest_review.score DESC\n",
            "  LIMIT $1\n",
            ") AS top_note ON TRUE"
        )
    );
    assert!(!q.sql.contains("WHERE guest_id = guest_id"));
}

#[test]
fn golden_ordered_aggregates_cube_grouping_sets_and_operators() {
    let str_agg = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: fn_name("string_agg"),
        args: vec![col(None, "name"), p_text(",")],
        distinct: false,
        order_by: vec![OrderBy {
            table: None,
            column: "name".into(),
            descending: true,
            nulls_first: false,
            nulls_last: false,
            expr: None,
        }],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    let p95 = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: fn_name("percentile_cont"),
        args: vec![Expr::Param {
            value: Value::Float8(0.95),
            pg_type: PgType::Float8,
        }],
        distinct: false,
        order_by: vec![],
        within_group: vec![OrderBy {
            table: None,
            column: "amount".into(),
            descending: false,
            nulls_first: false,
            nulls_last: false,
            expr: None,
        }],
        filter: None,
        over: None,
    }));
    let mut stmt = base_select("sale", &[]);
    stmt.items = vec![
        SelectItem::Expr {
            expr: str_agg,
            alias: Some("names".into()),
        },
        SelectItem::Expr {
            expr: p95,
            alias: Some("p95".into()),
        },
    ];
    stmt.group_by = vec![
        GroupByItem::Cube(vec![col(None, "region"), col(None, "category")]),
        GroupByItem::GroupingSets(vec![vec![col(None, "region")], vec![]]),
    ];
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col(None, "code")),
            op: BinOp::NotILike,
            right: Box::new(p_text("test%")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col(None, "tags")),
            op: BinOp::ContainedBy,
            right: Box::new(col(None, "allowed")),
        }),
    });
    let q = compile_select(&stmt);
    assert!(q
        .sql
        .contains("string_agg(name, $1 ORDER BY name DESC) AS names"));
    assert!(q
        .sql
        .contains("percentile_cont($2) WITHIN GROUP (ORDER BY amount ASC) AS p95"));
    assert!(q
        .sql
        .contains("GROUP BY CUBE (region, category), GROUPING SETS ((region), ())"));
    assert!(q.sql.contains("code NOT ILIKE $3 AND tags <@ allowed"));
}
