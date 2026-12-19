//! Property tests for JSONB operators, logical FKs, MERGE CTEs, window frames, and partitions.

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_merge, compile_select, compile_with_ctes, BinOp,
    CteDef, DdlStmt, Expr, FrameBound, FrameUnits, FuncExpr, FuncName, MergeAction, MergeClause,
    MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt, MergeValue, OrderBy, QueryAst,
    SelectColumn, SelectItem, SelectStmt, WindowFrame, WindowSpec, WithStmt,
};
use pgdorm_ir::{
    clamp_pg_ident, quote_ident, ForeignKeyDef, PgNumeric, PgType, ReferentialAction, TableDef,
    Value, PG_MAX_IDENT_BYTES,
};
use proptest::prelude::*;

use crate::helpers::{
    adversarial_payload, assert_single_sql_identifier_token, plain_col, valid_ident,
};

proptest! {
    #![proptest_config(ProptestConfig::with_cases(128))]

    // 4. pg.logical_fk (DDL non-emission) & pg.jsonb() path operators bind-parameter isolation
    #[test]
    fn jsonb_operators_isolate_adversarial_payloads_and_logical_fk_omits_fk_ddl(
        table in valid_ident(),
        col in valid_ident(),
        key_payload in adversarial_payload(),
        json_payload in adversarial_payload(),
        jsonpath_payload in adversarial_payload(),
        op_idx in 0usize..6,
    ) {
        let ops = [
            BinOp::JsonGet,
            BinOp::JsonGetText,
            BinOp::Contains,
            BinOp::JsonHasKey,
            BinOp::JsonHasAnyKey,
            BinOp::JsonHasAllKeys,
        ];
        let op = ops[op_idx].clone();
        let (rhs_val, rhs_ty) = match op {
            BinOp::Contains => (Value::Jsonb(json_payload.clone()), PgType::Jsonb),
            BinOp::JsonHasAnyKey | BinOp::JsonHasAllKeys => (
                Value::Array(PgType::Text, vec![Value::Text(key_payload.clone())]),
                PgType::Array(Box::new(PgType::Text)),
            ),
            _ => (Value::Text(key_payload.clone()), PgType::Text),
        };
        let path_fn = Expr::Func(Box::new(FuncExpr {
            name: FuncName::parse("jsonb_path_exists").unwrap(),
            args: vec![
                Expr::Column {
                    table: Some(table.clone()),
                    name: col.clone(),
                },
                Expr::Param {
                    value: Value::Text(jsonpath_payload.clone()),
                    pg_type: PgType::Jsonpath,
                },
            ],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        }));
        let filter = Expr::Binary {
            left: Box::new(Expr::Binary {
                left: Box::new(Expr::Column {
                    table: Some(table.clone()),
                    name: col.clone(),
                }),
                op,
                right: Box::new(Expr::Param {
                    value: rhs_val,
                    pg_type: rhs_ty,
                }),
            }),
            op: BinOp::And,
            right: Box::new(path_fn),
        };
        let stmt = SelectStmt {
            schema: Some("dorm".into()),
            table: table.clone(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![SelectItem::Column(SelectColumn {
                table: Some(table.clone()),
                name: col.clone(),
            })],
            joins: vec![],
            filter: Some(filter),
            group_by: vec![],
            having: None,
            order_by: vec![],
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        };
        let compiled = compile_select(&stmt);
        // Payloads must ALWAYS be bound as parameters, never interpolated into SQL.
        prop_assert_eq!(compiled.params.len(), 2);
        prop_assert!(compiled.sql.contains("$1"));
        prop_assert!(compiled.sql.contains("$2"));
        prop_assert!(!compiled.sql.contains("DROP TABLE"));
        prop_assert!(!compiled.sql.contains("pg_shadow"));
        prop_assert!(!compiled.sql.contains("DELETE FROM"));

        // Logical FKs (omitted from `foreign_keys`, leaving only indexed column) emit zero FK DDL.
        let pk_name = format!("{col}_id");
        let tbl_def = TableDef {
            schema: Some("dorm".into()),
            name: table,
            columns: vec![
                plain_col(&pk_name, PgType::Int8, true),
                plain_col("ext_ref_id", PgType::Int8, false),
            ],
            pk_order: vec![pk_name],
            foreign_keys: vec![],
            unique_constraints: vec![],
            indexes: vec![],
            checks: vec![],
            excludes: vec![],
            temporal_constraints: vec![],
            partition_by: None,
            external_partition: false,
            temp_mode: None,
            unlogged: false,
            comment: None,
        };
        let ddls = compile_create_table(&tbl_def, None);
        prop_assert!(ddls.iter().all(|d| !d.contains("REFERENCES")));

        // Physical FK always quotes target schema/table/column safely.
        let mut tbl_with_fk = tbl_def;
        tbl_with_fk.foreign_keys.push(ForeignKeyDef {
            name: Some(format!("fk_{col}")),
            columns: vec!["ext_ref_id".into()],
            ref_schema: Some("ext".into()),
            ref_table: "source\"tbl".into(),
            ref_columns: vec!["id".into()],
            on_delete: Some(ReferentialAction::Restrict),
            auto_index: true,
            deferrable: false,
            initially_deferred: false,
            enforced: true,
            period: false,
        });
        let fk_ddls = compile_create_table(&tbl_with_fk, None);
        prop_assert!(fk_ddls.iter().any(|d| d.contains("\"source\"\"tbl\"")));
    }

    // 5. tx.iterate_keyed() identifier clamping/quoting & Merge ON FALSE / SourceCol / Cte + FrameBound
    #[test]
    fn keyed_identifiers_clamp_and_quote_and_merge_cte_on_never_isolates_names(
        raw_ident in ".{1,140}",
        cte_name in "[a-zA-Z0-9_ \"';-]{1,40}",
        src_col in "[a-zA-Z0-9_ \"';-]{1,40}",
        tgt_col in valid_ident(),
        days in 0i32..365,
        micros in 0i64..86_400_000_000,
        float_off in 0.0f64..1000.0,
    ) {
        // clamp_pg_ident: deterministic, <= 63 UTF-8 bytes, valid UTF-8.
        let clamped = clamp_pg_ident(&raw_ident);
        prop_assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
        prop_assert_eq!(&clamped, &clamp_pg_ident(&raw_ident));
        let quoted = quote_ident(&clamped);
        assert_single_sql_identifier_token(&quoted);

        // Merge with MergeSource::Cte, on_never=true, and MergeReturningItem::SourceCol
        let merge = MergeStmt {
            target_schema: Some("dorm".into()),
            target_table: "room".into(),
            source: MergeSource::Cte(cte_name.clone()),
            on: vec![],
            on_never: true,
            target_filter: None,
            clauses: vec![MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![(tgt_col.clone(), MergeValue::SourceCol(src_col.clone()))],
                },
            }],
            returning: vec![
                MergeReturningItem::TargetCol(tgt_col.clone()),
                MergeReturningItem::SourceCol(src_col.clone()),
            ],
            tag: None,
        };
        let q_cte = quote_ident(&cte_name);
        let q_src = quote_ident(&src_col);
        let q_tgt = quote_ident(&tgt_col);
        assert_single_sql_identifier_token(&q_cte);
        assert_single_sql_identifier_token(&q_src);

        let expected_using = format!("USING {q_cte} AS s\nON FALSE");
        let expected_ret = format!("RETURNING t.{q_tgt}, s.{q_src}");
        let standalone_merge = compile_merge(&merge);
        prop_assert!(standalone_merge.sql.contains(&expected_using));
        prop_assert!(standalone_merge.sql.contains(&expected_ret));

        let with_stmt = WithStmt {
            ctes: vec![CteDef {
                name: cte_name.clone(),
                columns: vec![],
                recursive: false,
                materialized: None,
                base: QueryAst::Select(Box::new(SelectStmt {
                    schema: Some("dorm".into()),
                    table: "guest".into(),
                    table_alias: None,
                    is_cte_ref: false,
                    unnest_from: None,
                    from_source: None,
                    items: vec![SelectItem::Column(SelectColumn {
                        table: Some("guest".into()),
                        name: "guest_id".into(),
                    })],
                    joins: vec![],
                    filter: None,
                    group_by: vec![],
                    having: None,
                    order_by: vec![],
                    limit: None,
                    offset: None,
                    for_lock: None,
                    tag: None,
                })),
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Merge(Box::new(merge)),
            tag: None,
        };
        let compiled = compile_with_ctes(&with_stmt);
        prop_assert!(compiled.sql.contains(&expected_using));
        prop_assert!(compiled.sql.contains(&expected_ret));

        // Window FrameBound value offsets always emit $1/$2 params (never inline SQL strings).
        let win_expr = Expr::Func(Box::new(FuncExpr {
            name: FuncName::parse("sum").unwrap(),
            args: vec![Expr::Column {
                table: Some("metric".into()),
                name: "val".into(),
            }],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: Some(WindowSpec {
                partition_by: vec![],
                order_by: vec![OrderBy {
                    table: Some("metric".into()),
                    column: "ts".into(),
                    descending: false,
                    nulls_first: false,
                    nulls_last: false,
                    expr: None,
                }],
                frame: Some(WindowFrame {
                    units: FrameUnits::Range,
                    start: FrameBound::PrecedingValue(
                        Value::Interval {
                            micros,
                            days,
                            months: 0,
                        },
                        PgType::Interval,
                    ),
                    end: Some(FrameBound::FollowingValue(
                        Value::Float8(float_off),
                        PgType::Float8,
                    )),
                }),
            }),
        }));
        let win_q = compile_select(&SelectStmt {
            schema: Some("dorm".into()),
            table: "metric".into(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![SelectItem::Expr {
                expr: win_expr,
                alias: Some("rolling".into()),
            }],
            joins: vec![],
            filter: None,
            group_by: vec![],
            having: None,
            order_by: vec![],
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        });
        prop_assert!(win_q.sql.contains("RANGE BETWEEN $1 PRECEDING AND $2 FOLLOWING"));
        prop_assert_eq!(win_q.params.len(), 2);
        prop_assert_eq!(
            win_q.param_types,
            vec![PgType::Interval, PgType::Float8]
        );
    }

    // 6. CreatePartition if_not_exists quoting invariance
    #[test]
    fn create_partition_quotes_names_and_toggles_if_not_exists(
        parent in valid_ident(),
        part in "[a-zA-Z0-9_ \"';-]{1,32}",
        if_not_exists in any::<bool>(),
    ) {
        let sql = compile_ddl(&DdlStmt::CreatePartition {
            schema: Some("dorm".into()),
            parent: parent.clone(),
            name: part.clone(),
            for_values: None,
            is_default: true,
            if_not_exists,
        });
        let q_part = quote_ident(&part);
        let q_parent = quote_ident(&parent);
        assert_single_sql_identifier_token(&q_part);
        let expected_prefix = if if_not_exists {
            format!("CREATE TABLE IF NOT EXISTS dorm.{q_part} PARTITION OF dorm.{q_parent} DEFAULT")
        } else {
            format!("CREATE TABLE dorm.{q_part} PARTITION OF dorm.{q_parent} DEFAULT")
        };
        prop_assert_eq!(sql, expected_prefix);
    }
}

#[test]
fn numeric_frame_bound_emits_typed_numeric_param() {
    let win_expr = Expr::Func(Box::new(FuncExpr {
        name: FuncName::parse("avg").unwrap(),
        args: vec![Expr::Column {
            table: Some("charge".into()),
            name: "amount".into(),
        }],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: Some(WindowSpec {
            partition_by: vec![],
            order_by: vec![OrderBy {
                table: Some("charge".into()),
                column: "amount".into(),
                descending: false,
                nulls_first: false,
                nulls_last: false,
                expr: None,
            }],
            frame: Some(WindowFrame {
                units: FrameUnits::Range,
                start: FrameBound::PrecedingValue(
                    Value::Numeric("10.50".parse::<PgNumeric>().unwrap()),
                    PgType::Numeric {
                        precision: None,
                        scale: None,
                    },
                ),
                end: Some(FrameBound::CurrentRow),
            }),
        }),
    }));
    let compiled = compile_select(&SelectStmt {
        schema: Some("dorm".into()),
        table: "charge".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![SelectItem::Expr {
            expr: win_expr,
            alias: Some("band_avg".into()),
        }],
        joins: vec![],
        filter: None,
        group_by: vec![],
        having: None,
        order_by: vec![],
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    });
    assert!(compiled
        .sql
        .contains("RANGE BETWEEN $1 PRECEDING AND CURRENT ROW"));
    assert_eq!(
        compiled.param_types,
        vec![PgType::Numeric {
            precision: None,
            scale: None
        }]
    );
}
