use pgdorm_compiler::{
    compile_explain, compile_lateral_jsonb, compile_nested_records, compile_select, compile_set_op,
    compile_with_ctes, validate_func_name, BinOp, CteCycle, CteDef, CteMaterialized, CteSearch,
    Expr, FrameBound, FrameExclude, FrameUnits, GroupByItem, JoinClause, JoinCondition, JoinKind,
    LateralJsonbStmt, LockMode, NestedRecordsStmt, NullTreatment, OrderBy, QueryAst, RowLock,
    RowLockWait, SearchOrder, SelectColumn, SelectItem, SelectStmt, SetOpKind, SetOpStmt,
    WindowFrame, WindowSpec, WithStmt,
};
use pgdorm_ir::{PgType, Value};

fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_string),
        name: name.to_string(),
    }
}

fn base_select(table: &str) -> SelectStmt {
    SelectStmt {
        schema: Some("dorm".into()),
        table: table.into(),
        table_alias: None,
        is_cte_ref: false,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: format!("{table}_id"),
            }),
            SelectItem::Column(SelectColumn {
                table: Some(table.into()),
                name: "name".into(),
            }),
        ],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        qualify: None,
        order_by: vec![],
        limit: None,
        for_lock: None,
        tag: None,
    }
}

#[test]
fn golden_select_joins_predicates_and_row_locks() {
    let sub = base_select("booking");
    let mut stmt = base_select("guest");
    stmt.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "room".into(),
        alias: None,
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
    });
    stmt.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: Some("dorm".into()),
        table: "region".into(),
        alias: Some("parent".into()),
        condition: JoinCondition::On(vec![(
            "guest".into(),
            "region_id".into(),
            "parent".into(),
            "region_id".into(),
        )]),
        extra_filter: Some(Expr::IsNotNull(Box::new(col(Some("parent"), "code")))),
    });
    stmt.filter = Some(Expr::Binary {
        left: Box::new(Expr::EqAny {
            expr: Box::new(col(Some("guest"), "guest_id")),
            elem_type: PgType::Int8,
            values: vec![Value::Int8(1), Value::Int8(2)],
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(Expr::NeAll {
                expr: Box::new(col(Some("guest"), "country")),
                elem_type: PgType::Text,
                values: vec![Value::Text("XX".into())],
            }),
            op: BinOp::And,
            right: Box::new(Expr::Binary {
                left: Box::new(Expr::Between {
                    expr: Box::new(col(Some("guest"), "peanut_points")),
                    low: Box::new(Expr::Param {
                        value: Value::Int8(10),
                        pg_type: PgType::Int8,
                    }),
                    high: Box::new(Expr::Param {
                        value: Value::Int8(500),
                        pg_type: PgType::Int8,
                    }),
                    negated: false,
                }),
                op: BinOp::And,
                right: Box::new(Expr::Exists {
                    subquery: Box::new(sub),
                    negated: false,
                }),
            }),
        }),
    });
    stmt.order_by.push(OrderBy {
        table: Some("guest".into()),
        column: "guest_id".into(),
        descending: true,
        nulls_last: true,
    });
    stmt.limit = Some(25);
    stmt.for_lock = Some(RowLock {
        mode: LockMode::ForUpdate,
        of_tables: vec!["guest".into()],
        wait: RowLockWait::SkipLocked,
    });
    stmt.tag = Some("dorm.list_guests".into());

    let compiled = compile_select(&stmt);
    assert_eq!(
        compiled.sql,
        concat!(
            "SELECT \"guest\".\"guest_id\", \"guest\".\"name\"\n",
            "FROM \"dorm\".\"guest\"\n",
            "INNER JOIN \"dorm\".\"room\" USING (\"room_id\")\n",
            "LEFT JOIN \"dorm\".\"region\" AS \"parent\" ON \"guest\".\"region_id\" = \"parent\".\"region_id\" AND \"parent\".\"code\" IS NOT NULL\n",
            "WHERE \"guest\".\"guest_id\" = ANY($1) AND (\"guest\".\"country\" <> ALL($2) AND (\"guest\".\"peanut_points\" BETWEEN $3 AND $4 AND EXISTS (SELECT \"booking_id\", \"name\"\n",
            "FROM \"dorm\".\"booking\")))\n",
            "ORDER BY \"guest\".\"guest_id\" DESC NULLS LAST\n",
            "LIMIT $5\n",
            "FOR UPDATE OF \"guest\" SKIP LOCKED\n",
            "/* op:dorm.list_guests */"
        )
    );
    assert!(compiled.is_safe_to_cache_prepared);
    assert!(!compiled.requires_pg19);
    assert_eq!(compiled.param_types.len(), 5);
}

#[test]
fn golden_select_rollup_windows_qualify_and_pg19_ignore_nulls() {
    let win = Expr::Func {
        name: "LAG".into(),
        args: vec![col(Some("charge"), "amount")],
        distinct: false,
        filter: None,
        null_treatment: Some(NullTreatment::IgnoreNulls),
        over: Some(WindowSpec {
            partition_by: vec![col(Some("charge"), "booking_id")],
            order_by: vec![OrderBy {
                table: Some("charge".into()),
                column: "charge_id".into(),
                descending: false,
                nulls_last: false,
            }],
            frame: Some(WindowFrame {
                units: FrameUnits::Rows,
                start: FrameBound::UnboundedPreceding,
                end: Some(FrameBound::CurrentRow),
                exclude: Some(FrameExclude::Ties),
            }),
        }),
    };
    let filtered_sum = Expr::Func {
        name: "SUM".into(),
        args: vec![col(Some("charge"), "amount")],
        distinct: false,
        filter: Some(Box::new(Expr::IsBool {
            expr: Box::new(col(Some("charge"), "paid")),
            expected: true,
            negated: false,
        })),
        null_treatment: None,
        over: None,
    };

    let stmt = SelectStmt {
        schema: None,
        table: "charge".into(),
        table_alias: None,
        is_cte_ref: false,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("charge".into()),
                name: "booking_id".into(),
            }),
            SelectItem::Expr {
                expr: filtered_sum,
                alias: Some("paid_sum".into()),
            },
            SelectItem::Expr {
                expr: win,
                alias: Some("prev_amt".into()),
            },
        ],
        joins: vec![],
        filter: None,
        group_by: vec![
            GroupByItem::Rollup(vec![col(Some("charge"), "booking_id")]),
            GroupByItem::Cube(vec![col(Some("charge"), "kind")]),
            GroupByItem::GroupingSets(vec![vec![col(Some("charge"), "booking_id")], vec![]]),
        ],
        having: Some(Expr::Binary {
            left: Box::new(Expr::Func {
                name: "COUNT".into(),
                args: vec![Expr::Star],
                distinct: false,
                filter: None,
                null_treatment: None,
                over: None,
            }),
            op: BinOp::Ge,
            right: Box::new(Expr::Param {
                value: Value::Int8(1),
                pg_type: PgType::Int8,
            }),
        }),
        qualify: Some(Expr::Binary {
            left: Box::new(col(None, "prev_amt")),
            op: BinOp::Gt,
            right: Box::new(Expr::Param {
                value: Value::Int8(0),
                pg_type: PgType::Int8,
            }),
        }),
        order_by: vec![],
        limit: None,
        for_lock: None,
        tag: None,
    };

    let compiled = compile_select(&stmt);
    assert!(compiled.requires_pg19);
    assert!(compiled.sql.starts_with("SELECT *\nFROM (\nSELECT "));
    assert!(compiled.sql.contains("FILTER (WHERE \"paid\" IS TRUE)"));
    assert!(compiled.sql.contains("IGNORE NULLS OVER (PARTITION BY"));
    assert!(compiled
        .sql
        .contains("ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW EXCLUDE TIES"));
    assert!(compiled.sql.contains(
        "GROUP BY ROLLUP (\"booking_id\"), CUBE (\"kind\"), GROUPING SETS ((\"booking_id\"), ())"
    ));
    assert!(compiled.sql.ends_with("\nWHERE \"prev_amt\" > $2"));
}

#[test]
fn golden_set_op_recursive_cte_lateral_nested_and_explain() {
    let s1 = base_select("region");
    let s2 = base_select("region");
    let set_op = SetOpStmt {
        op: SetOpKind::UnionAll,
        left: QueryAst::Select(Box::new(s1.clone())),
        right: QueryAst::Select(Box::new(s2)),
        order_by: vec![OrderBy {
            table: None,
            column: "name".into(),
            descending: false,
            nulls_last: false,
        }],
        limit: Some(10),
        tag: Some("graph.union".into()),
    };
    let c_set = compile_set_op(&set_op);
    assert!(c_set.sql.contains("\nUNION ALL\n"));
    assert!(c_set.sql.contains("LIMIT $1\n/* op:graph.union */"));

    let with_stmt = WithStmt {
        ctes: vec![CteDef {
            name: "tree".into(),
            columns: vec!["region_id".into(), "name".into()],
            recursive: true,
            materialized: Some(CteMaterialized::NotMaterialized),
            base: QueryAst::Select(Box::new(s1.clone())),
            recursive_step: Some((true, QueryAst::Select(Box::new(s1.clone())))),
            search: Some(CteSearch {
                order: SearchOrder::Depth,
                by_columns: vec!["region_id".into()],
                set_column: "ord_col".into(),
            }),
            cycle: Some(CteCycle {
                columns: vec!["region_id".into()],
                set_column: "is_cycle".into(),
                using_column: "path".into(),
            }),
        }],
        main: QueryAst::Select(Box::new(SelectStmt {
            is_cte_ref: true,
            table: "tree".into(),
            schema: None,
            ..s1
        })),
        tag: None,
    };
    let c_with = compile_with_ctes(&with_stmt);
    assert!(c_with
        .sql
        .starts_with("WITH RECURSIVE \"tree\" (\"region_id\", \"name\") AS NOT MATERIALIZED ("));
    assert!(c_with
        .sql
        .contains("SEARCH DEPTH FIRST BY \"region_id\" SET \"ord_col\""));
    assert!(c_with
        .sql
        .contains("CYCLE \"region_id\" SET \"is_cycle\" USING \"path\""));

    let lat = LateralJsonbStmt {
        parent_schema: Some("dorm".into()),
        parent_table: "dormitory".into(),
        parent_cols: vec!["dormitory_id".into(), "code".into()],
        parent_key: "dormitory_id".into(),
        child_schema: Some("dorm".into()),
        child_table: "room".into(),
        child_fk: "dormitory_id".into(),
        json_fields: vec![("number".into(), "number".into())],
        child_order_by: vec![],
        alias: "rooms".into(),
        parent_filter: None,
        child_filter: None,
        order_by: vec![],
        limit: Some(5),
        tag: None,
    };
    let c_lat = compile_lateral_jsonb(&lat);
    assert!(c_lat.sql.contains("LEFT JOIN LATERAL"));
    assert!(c_lat.sql.contains("jsonb_agg("));

    let nr = NestedRecordsStmt {
        parent_schema: Some("dorm".into()),
        parent_table: "dormitory".into(),
        parent_cols: vec!["dormitory_id".into(), "code".into()],
        parent_key: "dormitory_id".into(),
        child_schema: Some("dorm".into()),
        child_table: "room".into(),
        child_cols: vec!["room_id".into(), "number".into()],
        child_fk: "dormitory_id".into(),
        child_order_by: vec![],
        alias: "rooms".into(),
        parent_filter: None,
        child_filter: None,
        order_by: vec![],
        limit: None,
        tag: None,
    };
    let c_nr = compile_nested_records(&nr);
    assert!(c_nr.sql.contains("ARRAY("));

    let explained = compile_explain(&c_set, true, true);
    assert!(explained
        .sql
        .starts_with("EXPLAIN (FORMAT JSON, ANALYZE, BUFFERS)\n"));
    assert!(!explained.is_safe_to_cache_prepared);

    assert!(validate_func_name("pg_catalog.now").is_ok());
    assert!(validate_func_name("a.b.c").is_err());
    assert!(validate_func_name("1bad").is_err());
    assert!(validate_func_name("").is_err());
}
