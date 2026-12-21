//! Golden SQL compiler tests for multi-table DML, writable CTEs, QUALIFY window hoisting,
//! LATERAL/general joins, ordered/percentile aggregates, CUBE/GROUPING SETS, and PG operators.

mod common;

use common::{
    base_select, bin, cte_def, delete_stmt, from_table, func_expr, join_lateral, join_table,
    order_col, p_i64, p_text, qcol, ucol, update_stmt,
};
use pgdorm_compiler::{
    compile_delete, compile_select, compile_update, compile_with_ctes, BinOp, Expr, GroupByItem,
    InsertStmt, InsertValue, JoinCondition, JoinKind, QueryAst, ReturningItem, SelectItem,
    UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

#[test]
fn golden_multi_table_update_and_delete() {
    let mut upd = update_stmt(
        None,
        "job",
        vec![(
            "score".into(),
            UpdateValue::Expr(qcol("candidate", "score")),
        )],
        Some(bin(
            qcol("job", "job_id"),
            BinOp::Eq,
            qcol("candidate", "job_id"),
        )),
        vec![ReturningItem::Column("job_id".into())],
    );
    upd.from.push(from_table("candidate", None));
    assert_eq!(
        compile_update(&upd).sql,
        "UPDATE job\nSET score = candidate.score\nFROM candidate\nWHERE job.job_id = candidate.job_id\nRETURNING job_id"
    );

    let mut del = delete_stmt(
        None,
        "job",
        Some(bin(
            qcol("job", "batch_id"),
            BinOp::Eq,
            qcol("b", "batch_id"),
        )),
        vec![ReturningItem::Column("job_id".into())],
    );
    del.using.push(from_table("old_batch", Some("b")));
    assert_eq!(
        compile_delete(&del).sql,
        "DELETE FROM job\nUSING old_batch AS b\nWHERE job.batch_id = b.batch_id\nRETURNING job_id"
    );
}

#[test]
fn golden_writable_ctes_preserve_param_numbering_and_shape_hash() {
    let del_cte = delete_stmt(
        None,
        "job",
        Some(bin(ucol("status"), BinOp::Eq, p_text("expired"))),
        vec![ReturningItem::Column("job_id".into())],
    );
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
        ctes: vec![cte_def("removed", QueryAst::Delete(Box::new(del_cte)))],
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

#[test]
fn golden_lateral_and_general_joins() {
    let mut lat = base_select(None, "order", &["order_id"]);
    lat.filter = Some(bin(qcol("order", "total"), BinOp::Gt, p_i64(100)));
    lat.limit = Some(3);

    let mut stmt = base_select(None, "customer", &["customer_id"]);
    stmt.joins = vec![
        join_lateral(
            JoinKind::Left,
            "top_orders",
            QueryAst::Select(Box::new(lat)),
            None,
        ),
        join_table(JoinKind::Cross, None, "region", None, JoinCondition::None),
        join_table(
            JoinKind::Full,
            None,
            "tier",
            None,
            JoinCondition::OnExpr(bin(
                qcol("customer", "tier_id"),
                BinOp::Eq,
                qcol("tier", "tier_id"),
            )),
        ),
    ];
    stmt.filter = Some(bin(qcol("customer", "active"), BinOp::Eq, p_i64(1)));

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
    let mut lat = base_select(Some("desk"), "guest_review", &["title", "score"]);
    lat.filter = Some(bin(
        qcol("guest_review", "guest_id"),
        BinOp::Eq,
        qcol("guest", "guest_id"),
    ));
    lat.order_by = vec![order_col(Some("guest_review"), "score", true)];
    lat.limit = Some(1);

    let mut stmt = base_select(Some("desk"), "guest", &["first_name"]);
    stmt.joins.push(join_lateral(
        JoinKind::Left,
        "top_note",
        QueryAst::Select(Box::new(lat)),
        None,
    ));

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
    let mut str_agg = func_expr("string_agg", vec![ucol("name"), p_text(",")]);
    str_agg.order_by = vec![order_col(None, "name", true)];
    let mut p95 = func_expr(
        "percentile_cont",
        vec![Expr::Param {
            value: Value::Float8(0.95),
            pg_type: PgType::Float8,
        }],
    );
    p95.within_group = vec![order_col(None, "amount", false)];

    let mut stmt = base_select(None, "sale", &[]);
    stmt.items = vec![
        SelectItem::Expr {
            expr: Expr::Func(Box::new(str_agg)),
            alias: Some("names".into()),
        },
        SelectItem::Expr {
            expr: Expr::Func(Box::new(p95)),
            alias: Some("p95".into()),
        },
    ];
    stmt.group_by = vec![
        GroupByItem::Cube(vec![ucol("region"), ucol("category")]),
        GroupByItem::GroupingSets(vec![vec![ucol("region")], vec![]]),
    ];
    stmt.filter = Some(bin(
        bin(ucol("code"), BinOp::NotILike, p_text("test%")),
        BinOp::And,
        bin(ucol("tags"), BinOp::ContainedBy, ucol("allowed")),
    ));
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
