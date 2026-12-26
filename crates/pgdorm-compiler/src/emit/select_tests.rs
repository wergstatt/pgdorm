use pgdorm_ir::{PgType, Value};

use crate::ast::{
    Expr, ExprOrigin, FuncExpr, FuncName, OrderBy, SelectColumn, SelectItem, SelectStmt,
};
use crate::compose::QueryAst;
use crate::coverage::{compile_coverage_probe, SchemaNullability};
use crate::emit::compile_select;

fn date_trunc_at_tz(unit: Expr, tz: Expr) -> Expr {
    Expr::Func(Box::new(FuncExpr {
        name: FuncName::known_builtin("date_trunc"),
        args: vec![
            unit,
            Expr::AtTimeZone {
                expr: Box::new(Expr::Column {
                    table: None,
                    name: "created_at".into(),
                }),
                tz: Box::new(tz),
            },
        ],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }))
}

fn distinct_on_stmt(distinct_expr: Expr, order_expr: Expr, with_limit: bool) -> SelectStmt {
    SelectStmt {
        schema: None,
        table: "events".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Distinct(vec![distinct_expr]),
            SelectItem::Column(SelectColumn {
                table: None,
                name: "id".into(),
            }),
        ],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        order_by: vec![
            OrderBy {
                table: None,
                column: String::new(),
                descending: true,
                nulls_first: false,
                nulls_last: false,
                expr: Some(order_expr),
            },
            OrderBy {
                table: None,
                column: "id".into(),
                descending: false,
                nulls_first: false,
                nulls_last: false,
                expr: None,
            },
        ],
        limit: with_limit.then_some(25),
        offset: None,
        for_lock: None,
        tag: None,
    }
}

#[test]
fn distinct_on_reuses_bind_params_in_order_by_and_preserves_shape_hash() {
    let mk = |unit: &str, tz: &str| {
        let e = date_trunc_at_tz(
            Expr::Param {
                value: Value::Text(unit.into()),
                pg_type: PgType::Text,
            },
            Expr::Param {
                value: Value::Text(tz.into()),
                pg_type: PgType::Text,
            },
        );
        compile_select(&distinct_on_stmt(e.clone(), e, false))
    };
    let q1 = mk("day", "UTC");
    let q2 = mk("hour", "Europe/Berlin");
    assert_eq!(
        q1.sql,
        "SELECT DISTINCT ON (date_trunc($1, created_at AT TIME ZONE $2)) id\nFROM events\nORDER BY date_trunc($1, created_at AT TIME ZONE $2) DESC, id ASC"
    );
    assert_eq!(
        q1.params,
        vec![Value::Text("day".into()), Value::Text("UTC".into())]
    );
    assert_eq!(q1.sql, q2.sql);
    assert_eq!(q1.shape_hash, q2.shape_hash);

    let mismatched = compile_select(&distinct_on_stmt(
        date_trunc_at_tz(
            Expr::Param {
                value: Value::Text("day".into()),
                pg_type: PgType::Text,
            },
            Expr::Param {
                value: Value::Text("UTC".into()),
                pg_type: PgType::Text,
            },
        ),
        date_trunc_at_tz(
            Expr::Param {
                value: Value::Text("hour".into()),
                pg_type: PgType::Text,
            },
            Expr::Param {
                value: Value::Text("UTC".into()),
                pg_type: PgType::Text,
            },
        ),
        false,
    ));
    assert!(mismatched
        .sql
        .contains("ORDER BY date_trunc($3, created_at AT TIME ZONE $4) DESC"));
    assert_eq!(mismatched.params.len(), 4);
}

#[test]
fn distinct_on_reuses_annotated_and_slot_params_including_coverage_probe() {
    let slot_expr = date_trunc_at_tz(
        Expr::ParamSlot {
            name: "unit".into(),
            pg_type: PgType::Text,
        },
        Expr::ParamSlot {
            name: "tz".into(),
            pg_type: PgType::Text,
        },
    );
    let annotated = Expr::Annotated {
        expr: Box::new(slot_expr.clone()),
        origin: ExprOrigin::SeekCursor,
    };
    let stmt = distinct_on_stmt(annotated, slot_expr, true);
    let q = compile_select(&stmt);
    assert_eq!(
        q.sql,
        "SELECT DISTINCT ON (date_trunc($1, created_at AT TIME ZONE $2)) id\nFROM events\nORDER BY date_trunc($1, created_at AT TIME ZONE $2) DESC, id ASC\nLIMIT $3"
    );
    assert_eq!(
        q.param_slots,
        vec![Some("unit".into()), Some("tz".into()), None]
    );

    let mut probe_stmt = stmt;
    probe_stmt.items.push(SelectItem::Expr {
        expr: Expr::Case {
            whens: vec![(
                Expr::IsNotNull(Box::new(Expr::Column {
                    table: None,
                    name: "created_at".into(),
                })),
                Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                },
            )],
            else_expr: Some(Box::new(Expr::Param {
                value: Value::Int4(0),
                pg_type: PgType::Int4,
            })),
        },
        alias: Some("has_ts".into()),
    });
    let probe = compile_coverage_probe(
        &QueryAst::Select(Box::new(probe_stmt)),
        &SchemaNullability::default(),
    );
    assert!(
        probe.is_ok(),
        "expected coverage probe to compile: {probe:?}"
    );
    if let Ok(plan) = probe {
        let probe_sql = plan
            .probe_query
            .as_ref()
            .map(|pq| pq.sql.as_str())
            .unwrap_or_default();
        assert!(
            probe_sql.contains("DISTINCT ON (date_trunc($1, created_at AT TIME ZONE $2))")
                && probe_sql.contains("ORDER BY date_trunc($1, created_at AT TIME ZONE $2) DESC"),
            "probe SQL should reuse DISTINCT ON bind slots in ORDER BY:\n{probe_sql}"
        );
    }
}
