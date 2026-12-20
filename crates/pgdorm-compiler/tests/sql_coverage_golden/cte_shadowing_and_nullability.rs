//! Shadowed relations, range columns, DML CTEs, and XID safety tests.

use pgdorm_compiler::{
    compile_coverage_probe, BinOp, CteDef, DeleteStmt, Expr, FromTable, GroupByItem, JoinClause,
    JoinCondition, JoinKind, ProbeSkipReason, QueryAst, SchemaNullability, SelectItem, SelectStmt,
    SqlBranchKind, UnnestTable, UpdateStmt, UpdateValue, WithStmt,
};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{base_select, col, dorm_schema, func};

#[test]
fn nullability_handles_shadowed_relations_range_cols_and_qualified_rollup() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let schema = dorm_schema().with_range_cols([
        ("dorm.booking".into(), vec!["stay".into()]),
        ("booking".into(), vec!["stay".into()]),
    ]);

    let has_unknown_where = |stmt: &SelectStmt| {
        let probe =
            compile_coverage_probe(&QueryAst::Select(Box::new(stmt.clone())), &schema).unwrap();
        probe
            .branches
            .iter()
            .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown")
    };

    // 1) CTE referencing a name identical to physical table `room` must NOT inherit NOT NULL.
    let mut cte_sel = base_select("room");
    cte_sel.schema = None;
    cte_sel.is_cte_ref = true;
    cte_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&cte_sel));

    cte_sel.filter = Some(Expr::Binary {
        left: Box::new(col(None, "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&cte_sel));

    // 2) UNNEST FROM-source and LATERAL / UNNEST joins aliasing physical table `room` must stay nullable.
    let mut unnest_from_sel = base_select("room");
    unnest_from_sel.schema = None;
    unnest_from_sel.table.clear();
    unnest_from_sel.unnest_from = Some(UnnestTable {
        alias: "room".into(),
        columns: vec!["room_id".into()],
        column_types: vec![PgType::Int4],
        column_arrays: vec![vec![Value::Int4(1)]],
    });
    unnest_from_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&unnest_from_sel));

    let mut lat_sel = base_select("booking");
    lat_sel.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: None,
        table: String::new(),
        alias: Some("room".into()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(base_select(
            "resident",
        ))))),
        unnest: None,
        origin: None,
    });
    lat_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&lat_sel));

    let mut unnest_join_sel = base_select("booking");
    unnest_join_sel.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: None,
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: Some(UnnestTable {
            alias: "room".into(),
            columns: vec!["room_id".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(1)]],
        }),
        origin: None,
    });
    unnest_join_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(i32_p(1)),
    });
    assert!(has_unknown_where(&unnest_join_sel));

    // 3) lower()/upper() on a NOT NULL range column (qualified, aliased, unqualified, EXCLUDED) emits `unknown`,
    //    while lower(room.name) on a NOT NULL text column still prunes `unknown`.
    let booking_schema = SchemaNullability::from_not_null([
        (
            "dorm.booking".into(),
            vec!["booking_id".into(), "stay".into()],
        ),
        ("dorm.room".into(), vec!["room_id".into(), "name".into()]),
    ])
    .with_range_cols([("dorm.booking".into(), vec!["stay".into()])]);

    let b_env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &booking_schema,
        Some("dorm"),
        "booking",
        Some("b"),
    );
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("b"), "stay")]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("upper", vec![col(None, "stay")]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![Expr::Excluded("stay".into())]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("booking"), "stay")]),
        &b_env,
    ));
    assert!(!b_env.is_column_range(Some("unknown_tbl"), "stay"));

    // Shadowed relation must not falsely report as range column from physical schema,
    // yet lower(shadowed.stay) still evaluates as nullable via strict arg nullability.
    let shadowed_env =
        pgdorm_compiler::coverage::nullability::NullabilityEnv::from_select(&cte_sel, &schema);
    assert!(!shadowed_env.is_column_range(Some("room"), "stay"));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("room"), "room_id")]),
        &shadowed_env,
    ));

    // Non-range NOT NULL text column still prunes `unknown`.
    let r_env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &booking_schema,
        Some("dorm"),
        "room",
        None,
    );
    assert!(!pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![col(Some("room"), "name")]),
        &r_env,
    ));

    // 4) with_grouping_nulls preserves table qualifiers: GROUP BY r.room_id, ROLLUP(b.room_id)
    //    keeps r.room_id NOT NULL while marking b.room_id nullable.
    let mut grp_sel = base_select("room");
    grp_sel.table_alias = Some("r".into());
    grp_sel.joins.push(JoinClause {
        kind: JoinKind::Inner,
        schema: Some("dorm".into()),
        table: "booking".into(),
        alias: Some("b".into()),
        condition: JoinCondition::Using(vec!["room_id".into()]),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    grp_sel.group_by = vec![
        GroupByItem::Expr(col(Some("r"), "room_id")),
        GroupByItem::Rollup(vec![col(Some("b"), "room_id")]),
    ];
    let grp_env =
        pgdorm_compiler::coverage::nullability::NullabilityEnv::from_select(&grp_sel, &schema)
            .with_grouping_nulls(&grp_sel.group_by);
    assert!(!grp_env.is_column_nullable(Some("r"), "room_id"));
    assert!(!grp_env.is_column_nullable(None, "room_id"));
    assert!(grp_env.is_column_nullable(Some("b"), "room_id"));
}

#[test]
fn coverage_cte_lateral_shadowing_dml_ctes_multiranges_and_xact_id_safety() {
    let i32_p = |n: i32| Expr::Param {
        value: Value::Int4(n),
        pg_type: PgType::Int4,
    };
    let schema = dorm_schema().with_range_cols([
        ("dorm.booking".into(), vec!["stay".into()]),
        ("booking".into(), vec!["stay".into()]),
    ]);

    // 1) Multirange casts & constructors trigger range lower()/upper() nullability; non-range custom types do not.
    let b_env = pgdorm_compiler::coverage::nullability::NullabilityEnv::for_table(
        &schema,
        Some("dorm"),
        "booking",
        None,
    );
    let mr_cast = Expr::Cast {
        expr: Box::new(col(Some("booking"), "booking_id")),
        pg_type: PgType::Custom("pg_catalog.datemultirange".into()),
    };
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![mr_cast]),
        &b_env,
    ));
    assert!(pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("upper", vec![func("datemultirange", vec![])]),
        &b_env,
    ));
    let non_range_cast = Expr::Cast {
        expr: Box::new(col(Some("booking"), "booking_id")),
        pg_type: PgType::Custom("citext".into()),
    };
    assert!(!pgdorm_compiler::coverage::nullability::expr_can_be_null(
        &func("lower", vec![non_range_cast]),
        &b_env,
    ));

    // 2) Functions returning NULL on non-null args keep `unknown` on NOT NULL columns.
    for fn_name in [
        "substring",
        "uuid_extract_timestamp",
        "uuid_extract_version",
        "jsonb_path_exists",
        "jsonb_path_exists_tz",
        "scale",
        "min_scale",
        "to_char",
        "pg_table_is_visible",
        "has_table_privilege",
    ] {
        assert!(
            pgdorm_compiler::coverage::nullability::expr_can_be_null(
                &func(fn_name, vec![col(Some("booking"), "booking_id")]),
                &b_env,
            ),
            "{fn_name} must be nullable even on NOT NULL args"
        );
    }

    // 3) Deceptive STABLE xact-id inspectors are rejected as unprobeable.
    for xact_fn in ["pg_current_xact_id_if_assigned", "txid_current_if_assigned"] {
        let mut s = base_select("room");
        s.filter = Some(Expr::IsNotNull(Box::new(func(xact_fn, vec![]))));
        let err = compile_coverage_probe(&QueryAst::Select(Box::new(s)), &schema).unwrap_err();
        assert_eq!(err, ProbeSkipReason::VolatileFunction(xact_fn.to_owned()));
    }

    // 4) LEFT JOIN CTE named "room" (shadowing physical table `room` with a nullable `room_id`)
    //    must wrap with `_cov_j0` instead of referencing physical PK `room.room_id`, and keep
    //    `unknown` on the nullable CTE column.
    let mut room_cte_base = base_select("booking");
    room_cte_base.items = vec![SelectItem::Expr {
        expr: col(Some("booking"), "notes"),
        alias: Some("room_id".into()),
    }];
    let room_cte = CteDef {
        name: "room".into(),
        columns: vec![],
        recursive: false,
        materialized: None,
        base: QueryAst::Select(Box::new(room_cte_base)),
        recursive_step: None,
        search: None,
        cycle: None,
    };
    let mut main_sel = base_select("booking");
    main_sel.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: "room".into(),
        alias: None,
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Eq,
            right: Box::new(col(Some("booking"), "room_id")),
        }),
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    });
    main_sel.filter = Some(Expr::Binary {
        left: Box::new(col(Some("room"), "room_id")),
        op: BinOp::Gt,
        right: Box::new(i32_p(0)),
    });
    let with_join = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte.clone()],
        main: QueryAst::Select(Box::new(main_sel)),
        tag: None,
    }));
    let probe = compile_coverage_probe(&with_join, &schema).unwrap();
    let probe_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("_cov_j0"),
        "LEFT JOIN CTE shadowing physical table must wrap with _cov_j0, got:\n{probe_sql}"
    );
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinPredicate && b.outcome == "unknown"));
    assert!(probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 5) LATERAL join aliased "room" with ON predicate must shadow physical table `room`.
    let mut lat_on_sel = base_select("booking");
    lat_on_sel.joins.push(JoinClause {
        kind: JoinKind::Left,
        schema: None,
        table: String::new(),
        alias: Some("room".into()),
        condition: JoinCondition::OnExpr(Expr::Binary {
            left: Box::new(col(Some("room"), "room_id")),
            op: BinOp::Gt,
            right: Box::new(i32_p(1)),
        }),
        extra_filter: None,
        lateral_subquery: Some(Box::new(QueryAst::Select(Box::new(base_select("room"))))),
        unnest: None,
        origin: None,
    });
    let lat_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(lat_on_sel)), &schema).unwrap();
    assert!(lat_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::JoinPredicate && b.outcome == "unknown"));

    // 6) UPDATE ... FROM CTE and DELETE ... USING CTE must shadow physical table `room`.
    let upd_with_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte.clone()],
        main: QueryAst::Update(Box::new(UpdateStmt {
            schema: Some("dorm".into()),
            table: "booking".into(),
            table_alias: None,
            sets: vec![(
                "room_id".into(),
                UpdateValue::Param(Value::Int4(1), PgType::Int4),
            )],
            from: vec![FromTable {
                schema: None,
                table: "room".into(),
                alias: None,
                is_cte_ref: true,
                unnest: None,
            }],
            filter: Some(Expr::Binary {
                left: Box::new(col(Some("room"), "room_id")),
                op: BinOp::Gt,
                right: Box::new(i32_p(1)),
            }),
            returning: vec![],
            tag: None,
            origin: None,
        })),
        tag: None,
    }));
    let upd_probe = compile_coverage_probe(&upd_with_cte, &schema).unwrap();
    assert!(upd_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    let del_with_cte = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte.clone()],
        main: QueryAst::Delete(Box::new(DeleteStmt {
            schema: Some("dorm".into()),
            table: "booking".into(),
            table_alias: None,
            using: vec![FromTable {
                schema: None,
                table: "room".into(),
                alias: Some("rc".into()),
                is_cte_ref: true,
                unnest: None,
            }],
            filter: Some(Expr::Binary {
                left: Box::new(col(Some("rc"), "room_id")),
                op: BinOp::Gt,
                right: Box::new(i32_p(1)),
            }),
            returning: vec![],
            tag: None,
        })),
        tag: None,
    }));
    let del_probe = compile_coverage_probe(&del_with_cte, &schema).unwrap();
    assert!(del_probe
        .branches
        .iter()
        .any(|b| b.kind == SqlBranchKind::WherePredicate && b.outcome == "unknown"));

    // 7) Correlated EXISTS referencing outer CTE (or UNNEST) must NOT be extracted as standalone subquery.
    let mut corr_sub = base_select("booking");
    corr_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("booking"), "room_id")),
        op: BinOp::Eq,
        right: Box::new(col(Some("room"), "room_id")),
    });
    let mut outer_cte_sel = base_select("room");
    outer_cte_sel.schema = None;
    outer_cte_sel.is_cte_ref = true;
    outer_cte_sel.filter = Some(Expr::Exists {
        subquery: Box::new(corr_sub),
        negated: false,
    });
    let with_corr = QueryAst::With(Box::new(WithStmt {
        ctes: vec![room_cte],
        main: QueryAst::Select(Box::new(outer_cte_sel)),
        tag: None,
    }));
    let corr_probe = compile_coverage_probe(&with_corr, &schema).unwrap();
    // Outer WHERE_PREDICATE(EXISTS) (2) + inner correlated `booking.room_id = room.room_id` (3; CTE `room` is nullable).
    assert_eq!(corr_probe.branches.len(), 5);
    assert!(corr_probe
        .branches
        .iter()
        .any(|b| b.sql_fragment == "booking.room_id = room.room_id"));
    let corr_sql = &corr_probe.probe_query.as_ref().unwrap().sql;
    assert!(
        corr_sql.contains("LEFT JOIN LATERAL") && corr_sql.contains("_cov_lat0"),
        "correlated CTE EXISTS must probe via LEFT JOIN LATERAL:\n{corr_sql}"
    );
    assert!(
        !corr_sql.contains("_cov_p1"),
        "correlated CTE EXISTS must not hoist standalone CTE:\n{corr_sql}"
    );

    // Inner UNNEST FROM / JOIN inside uncorrelated subquery does not falsely mark it correlated.
    let mut inner_unnest_sub = base_select("booking");
    inner_unnest_sub.schema = None;
    inner_unnest_sub.table.clear();
    inner_unnest_sub.unnest_from = Some(UnnestTable {
        alias: "u_in".into(),
        columns: vec!["v".into()],
        column_types: vec![PgType::Int4],
        column_arrays: vec![vec![Value::Int4(1)]],
    });
    inner_unnest_sub.joins.push(JoinClause {
        kind: JoinKind::Cross,
        schema: None,
        table: String::new(),
        alias: None,
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: None,
        unnest: Some(UnnestTable {
            alias: "u_j".into(),
            columns: vec!["w".into()],
            column_types: vec![PgType::Int4],
            column_arrays: vec![vec![Value::Int4(2)]],
        }),
        origin: None,
    });
    inner_unnest_sub.filter = Some(Expr::Binary {
        left: Box::new(col(Some("u_in"), "v")),
        op: BinOp::Eq,
        right: Box::new(col(Some("u_j"), "w")),
    });
    let mut outer_with_unnest_sub = base_select("booking");
    outer_with_unnest_sub.filter = Some(Expr::Exists {
        subquery: Box::new(inner_unnest_sub),
        negated: false,
    });
    let unnest_sub_probe =
        compile_coverage_probe(&QueryAst::Select(Box::new(outer_with_unnest_sub)), &schema)
            .unwrap();
    assert!(unnest_sub_probe
        .branches
        .iter()
        .any(|b| b.sql_fragment.contains("u_in.v = u_j.w")));
}
