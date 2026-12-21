//! Property tests for JSONB operators, logical FKs, MERGE CTEs, window frames, and partitions.

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_merge, compile_select, compile_with_ctes, BinOp,
    DdlStmt, Expr, FrameBound, FrameUnits, MergeAction, MergeMatchKind, MergeReturningItem,
    MergeSource, MergeValue, QueryAst, SelectItem, WindowFrame, WindowSpec, WithStmt,
};
use pgdorm_ir::{
    clamp_pg_ident, quote_ident, ForeignKeyDef, PgNumeric, PgType, ReferentialAction, Value,
    PG_MAX_IDENT_BYTES,
};
use proptest::prelude::*;

use crate::common::{
    base_select, bin, cte_def, func, func_expr, merge_clause, merge_stmt, order_col, plain_table,
    qcol,
};
use crate::helpers::{
    adversarial_payload, assert_single_sql_identifier_token, plain_col, valid_ident,
};

fn range_win_select(
    table: &str,
    agg: &str,
    arg_col: &str,
    ord_col: &str,
    frame: WindowFrame,
    alias: &str,
) -> pgdorm_compiler::SelectStmt {
    let mut fe = func_expr(agg, vec![qcol(table, arg_col)]);
    fe.over = Some(WindowSpec {
        partition_by: vec![],
        order_by: vec![order_col(Some(table), ord_col, false)],
        frame: Some(frame),
    });
    let mut sel = base_select(Some("dorm"), table, &[]);
    sel.items = vec![SelectItem::Expr {
        expr: Expr::Func(Box::new(fe)),
        alias: Some(alias.into()),
    }];
    sel
}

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
        let path_fn = func(
            "jsonb_path_exists",
            vec![
                qcol(&table, &col),
                Expr::Param {
                    value: Value::Text(jsonpath_payload.clone()),
                    pg_type: PgType::Jsonpath,
                },
            ],
        );
        let mut stmt = base_select(Some("dorm"), &table, &[&col]);
        stmt.filter = Some(bin(
            bin(qcol(&table, &col), op, Expr::Param { value: rhs_val, pg_type: rhs_ty }),
            BinOp::And,
            path_fn,
        ));
        let compiled = compile_select(&stmt);
        prop_assert_eq!(compiled.params.len(), 2);
        prop_assert!(compiled.sql.contains("$1") && compiled.sql.contains("$2"));
        prop_assert!(!compiled.sql.contains("DROP TABLE") && !compiled.sql.contains("pg_shadow") && !compiled.sql.contains("DELETE FROM"));

        // Logical FKs emit zero FK DDL; physical FKs quote target names safely.
        let pk_name = format!("{col}_id");
        let mut tbl_def = plain_table(
            Some("dorm"),
            &table,
            vec![
                plain_col(&pk_name, PgType::Int8, true),
                plain_col("ext_ref_id", PgType::Int8, false),
            ],
        );
        tbl_def.pk_order = vec![pk_name];
        prop_assert!(compile_create_table(&tbl_def, None).iter().all(|d| !d.contains("REFERENCES")));

        tbl_def.foreign_keys.push(ForeignKeyDef {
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
        prop_assert!(compile_create_table(&tbl_def, None).iter().any(|d| d.contains("\"source\"\"tbl\"")));
    }

    // 5. tx.iterate_keyed() identifier clamping/quoting & Merge ON FALSE / SourceCol / Cte + FrameBound
    #[test]
    fn keyed_identifiers_clamp_and_quote_and_merge_cte_on_never_isolates_names(
        raw_ident in ".{1,140}",
        cte_name in "[a-zA-Z0-9_ \"';-]{1,40}",
        src_col_name in "[a-zA-Z0-9_ \"';-]{1,40}",
        tgt_col in valid_ident(),
        days in 0i32..365,
        micros in 0i64..86_400_000_000,
        float_off in 0.0f64..1000.0,
    ) {
        let clamped = clamp_pg_ident(&raw_ident);
        prop_assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
        prop_assert_eq!(&clamped, &clamp_pg_ident(&raw_ident));
        assert_single_sql_identifier_token(&quote_ident(&clamped));

        let mut merge = merge_stmt(
            Some("dorm"),
            "room",
            MergeSource::Cte(cte_name.clone()),
            &[],
            vec![merge_clause(
                MergeMatchKind::NotMatchedByTarget,
                None,
                MergeAction::Insert {
                    columns: vec![(tgt_col.clone(), MergeValue::SourceCol(src_col_name.clone()))],
                },
            )],
        );
        merge.on_never = true;
        merge.returning = vec![
            MergeReturningItem::TargetCol(tgt_col.clone()),
            MergeReturningItem::SourceCol(src_col_name.clone()),
        ];
        let (q_cte, q_src, q_tgt) = (quote_ident(&cte_name), quote_ident(&src_col_name), quote_ident(&tgt_col));
        assert_single_sql_identifier_token(&q_cte);
        assert_single_sql_identifier_token(&q_src);

        let expected_using = format!("USING {q_cte} AS s\nON FALSE");
        let expected_ret = format!("RETURNING t.{q_tgt}, s.{q_src}");
        let standalone = compile_merge(&merge);
        prop_assert!(standalone.sql.contains(&expected_using) && standalone.sql.contains(&expected_ret));

        let with_stmt = WithStmt {
            ctes: vec![cte_def(
                &cte_name,
                QueryAst::Select(Box::new(base_select(Some("dorm"), "guest", &["guest_id"]))),
            )],
            main: QueryAst::Merge(Box::new(merge)),
            tag: None,
        };
        let compiled = compile_with_ctes(&with_stmt);
        prop_assert!(compiled.sql.contains(&expected_using) && compiled.sql.contains(&expected_ret));

        let win_q = compile_select(&range_win_select(
            "metric",
            "sum",
            "val",
            "ts",
            WindowFrame {
                units: FrameUnits::Range,
                start: FrameBound::PrecedingValue(
                    Value::Interval { micros, days, months: 0 },
                    PgType::Interval,
                ),
                end: Some(FrameBound::FollowingValue(Value::Float8(float_off), PgType::Float8)),
            },
            "rolling",
        ));
        prop_assert!(win_q.sql.contains("RANGE BETWEEN $1 PRECEDING AND $2 FOLLOWING"));
        prop_assert_eq!(win_q.params.len(), 2);
        prop_assert_eq!(win_q.param_types, vec![PgType::Interval, PgType::Float8]);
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
        let (q_part, q_parent) = (quote_ident(&part), quote_ident(&parent));
        assert_single_sql_identifier_token(&q_part);
        let expected = if if_not_exists {
            format!("CREATE TABLE IF NOT EXISTS dorm.{q_part} PARTITION OF dorm.{q_parent} DEFAULT")
        } else {
            format!("CREATE TABLE dorm.{q_part} PARTITION OF dorm.{q_parent} DEFAULT")
        };
        prop_assert_eq!(sql, expected);
    }
}

#[test]
fn numeric_frame_bound_emits_typed_numeric_param() {
    let num_ty = PgType::Numeric {
        precision: None,
        scale: None,
    };
    let compiled = compile_select(&range_win_select(
        "charge",
        "avg",
        "amount",
        "amount",
        WindowFrame {
            units: FrameUnits::Range,
            start: FrameBound::PrecedingValue(
                Value::Numeric("10.50".parse::<PgNumeric>().unwrap()),
                num_ty.clone(),
            ),
            end: Some(FrameBound::CurrentRow),
        },
        "band_avg",
    ));
    assert!(compiled
        .sql
        .contains("RANGE BETWEEN $1 PRECEDING AND CURRENT ROW"));
    assert_eq!(compiled.param_types, vec![num_ty]);
}
