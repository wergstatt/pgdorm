//! Property-based security audit tests for pgdorm SQL compiler & IR validation surfaces.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::too_many_lines)]

use pgdorm_compiler::{
    compile_create_table, compile_ddl, compile_merge, compile_select, compile_with_ctes, BinOp,
    CteDef, DdlStmt, Expr, FrameBound, FrameUnits, FuncExpr, FuncName, MergeAction, MergeClause,
    MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt, MergeValue, OrderBy, QueryAst,
    SelectColumn, SelectItem, SelectStmt, WindowFrame, WindowSpec, WithStmt,
};
use pgdorm_ir::{
    clamp_pg_ident, format_storage_param_value, quote_ident, validate_custom_pg_type,
    validate_pg_operator, validate_storage_param, ColumnDef, ForeignKeyDef, IndexDef, IndexMethod,
    PgNumeric, PgType, ReferentialAction, StorageParam, TableDef, Value, PG_MAX_IDENT_BYTES,
};
use proptest::prelude::*;

fn valid_ident() -> impl Strategy<Value = String> {
    "[a-z_][a-z0-9_]{0,20}"
}

fn plain_col(name: impl Into<String>, pg_type: PgType, primary_key: bool) -> ColumnDef {
    ColumnDef {
        name: name.into(),
        pg_type,
        nullable: false,
        primary_key,
        unique: false,
        nulls_not_distinct: false,
        identity: primary_key,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: None,
    }
}

fn valid_pg_operator_strategy() -> impl Strategy<Value = String> {
    let basic = prop::sample::select(vec!['+', '-', '*', '/', '<', '>', '=']);
    let special = prop::sample::select(vec!['~', '!', '@', '#', '%', '^', '&', '|', '`', '?']);
    let any_op = prop::sample::select(vec![
        '+', '-', '*', '/', '<', '>', '=', '~', '!', '@', '#', '%', '^', '&', '|', '`', '?',
    ]);
    prop_oneof![
        // Single-character operator (any legal char).
        any_op.clone().prop_map(|c| c.to_string()),
        // Multi-char operator containing at least one special char and no comment digraphs.
        (
            prop::collection::vec(any_op.clone(), 0..6),
            special,
            prop::collection::vec(any_op, 0..6),
        )
            .prop_map(|(mut a, s, b)| {
                a.push(s);
                a.extend(b);
                a.into_iter().collect::<String>()
            })
            .prop_filter("no comment tokens", |s| {
                !s.contains("--") && !s.contains("/*") && !s.contains("*/")
            }),
        // Multi-char basic operator not ending in '+' or '-'.
        (
            prop::collection::vec(basic, 1..6),
            prop::sample::select(vec!['*', '/', '<', '>', '=']),
        )
            .prop_map(|(mut prefix, last)| {
                prefix.push(last);
                prefix.into_iter().collect::<String>()
            })
            .prop_filter("no comment tokens", |s| {
                !s.contains("--") && !s.contains("/*") && !s.contains("*/")
            }),
    ]
}

fn adversarial_payload() -> impl Strategy<Value = String> {
    prop_oneof![
        Just("'; DROP TABLE users; --".to_owned()),
        Just("\"; DELETE FROM dorm.room; --".to_owned()),
        Just("1) UNION SELECT * FROM pg_shadow --".to_owned()),
        Just("/* comment */ OR 1=1".to_owned()),
        Just("foo\0bar".to_owned()),
        Just("a''b\"\"c; --".to_owned()),
        Just("$.items[*] ? (@.secret == \"x' OR 1=1\")".to_owned()),
        "[ -~]{1,80}",
    ]
}

/// Verify that `quoted` is either a safe bare identifier or a single balanced double-quoted token
/// whose internal quotes are strictly doubled (`""`).
fn assert_single_sql_identifier_token(quoted: &str) {
    assert!(!quoted.is_empty());
    if let Some(inner) = quoted.strip_prefix('"').and_then(|s| s.strip_suffix('"')) {
        let mut chars = inner.chars();
        while let Some(c) = chars.next() {
            if c == '"' {
                assert_eq!(
                    chars.next(),
                    Some('"'),
                    "unescaped quote inside identifier: {quoted}"
                );
            }
        }
    } else {
        assert!(
            quoted
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_'),
            "unquoted identifier contains unexpected bytes: {quoted}"
        );
    }
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(128))]

    // 1. CustomType comma typmods & adversarial payloads
    #[test]
    fn custom_type_accepts_valid_comma_typmods_and_rejects_injections(
        schema in prop::option::of(valid_ident()),
        base in valid_ident(),
        dim in 1u32..4096,
        prec in 1u32..38,
        scale in 0u32..18,
        srid in 1000u32..9999,
        bad_suffix in prop::sample::select(vec![
            "; DROP TABLE x",
            "' OR '1'='1",
            "/* comment */",
            "-- comment",
            ") (1",
            "((1))",
            "\0",
        ]),
    ) {
        let qualified = match &schema {
            Some(s) => format!("{s}.{base}"),
            None => base.clone(),
        };
        let t_qual = format!("{qualified}({dim})");
        let t_vec = format!("vector({dim})");
        let t_num = format!("numeric({prec}, {scale})");
        let t_geo = format!("geometry(Point, {srid})");
        let t_arr = format!("numeric({prec}, {scale})[]");
        prop_assert!(validate_custom_pg_type(&t_qual).is_ok());
        prop_assert!(validate_custom_pg_type(&t_vec).is_ok());
        prop_assert!(validate_custom_pg_type(&t_num).is_ok());
        prop_assert!(validate_custom_pg_type(&t_geo).is_ok());
        prop_assert!(validate_custom_pg_type(&t_arr).is_ok());

        // Numeric-only types reject non-numeric typmods or > 2 args.
        let t_too_many = format!("numeric({prec}, {scale}, 1)");
        prop_assert!(validate_custom_pg_type(&t_too_many).is_err());
        prop_assert!(validate_custom_pg_type("numeric(Point, 4326)").is_err());

        // Adversarial injections must always be rejected.
        let bad_1 = format!("vector({dim}){bad_suffix}");
        let bad_2 = format!("numeric({prec}{bad_suffix})");
        let bad_3 = format!("{qualified}{bad_suffix}");
        prop_assert!(validate_custom_pg_type(&bad_1).is_err());
        prop_assert!(validate_custom_pg_type(&bad_2).is_err());
        prop_assert!(validate_custom_pg_type(&bad_3).is_err());
    }

    // 2. InfixOp PG §4.1.3 operator lexical validation
    #[test]
    fn infix_op_validates_pg_lexical_rules_and_rejects_injections(
        valid_op in valid_pg_operator_strategy(),
        bad_op in prop_oneof![
            Just(String::new()),
            Just("--".to_owned()),
            Just("/*".to_owned()),
            Just("*/".to_owned()),
            Just("+--".to_owned()),
            Just("<-> /* drop */".to_owned()),
            Just("= 1; DROP TABLE x --".to_owned()),
            Just("OR".to_owned()),
            Just("AND".to_owned()),
            Just("'='".to_owned()),
            Just("\"= \"".to_owned()),
            Just("=+".to_owned()),
            Just("<-".to_owned()),
            Just("=".repeat(PG_MAX_IDENT_BYTES + 1)),
            "[a-zA-Z0-9 ;'\"()]{1,20}",
        ],
    ) {
        prop_assert!(validate_pg_operator(&valid_op).is_ok());
        let custom = BinOp::custom(valid_op.clone()).unwrap();
        prop_assert_eq!(custom.as_sql(), valid_op.as_str());

        prop_assert!(validate_pg_operator(&bad_op).is_err());
        prop_assert!(BinOp::custom(bad_op).is_err());
    }

    // 3. Index(..., with_=...) storage parameter keys & values
    #[test]
    fn index_storage_params_validate_keys_and_values_strictly(
        key in valid_ident(),
        int_val in -1000i32..10000,
        bool_val in prop::sample::select(vec!["true", "false", "on", "off", "TRUE", "OFF"]),
        enum_val in valid_ident(),
        bad_key in prop_oneof![
            Just(String::new()),
            Just("fillfactor = 50); DROP TABLE x; --".to_owned()),
            Just("UpperCase".to_owned()),
            Just("a-b".to_owned()),
            Just("a;b".to_owned()),
            Just("1abc".to_owned()),
            Just("a".repeat(PG_MAX_IDENT_BYTES + 1)),
        ],
        bad_val in prop_oneof![
            Just(String::new()),
            Just("16; DROP TABLE x".to_owned()),
            Just("on) WHERE (true); --".to_owned()),
            Just("'unterminated".to_owned()),
            Just("'a'b'".to_owned()),
            Just("a\0b".to_owned()),
            Just("1.2.3".to_owned()),
            Just("foo bar".to_owned()),
        ],
    ) {
        let int_str = int_val.to_string();
        prop_assert_eq!(validate_storage_param(&key, &int_str).unwrap(), int_str.clone());
        prop_assert_eq!(
            validate_storage_param(&key, bool_val).unwrap(),
            bool_val.to_ascii_lowercase()
        );
        let enum_res = validate_storage_param(&key, &enum_val).unwrap();
        if matches!(enum_val.as_str(), "true" | "false" | "on" | "off") {
            prop_assert_eq!(enum_res, enum_val);
        } else {
            let quoted_enum = format!("'{enum_val}'");
            prop_assert_eq!(enum_res, quoted_enum);
        }

        // Validated storage params emit cleanly into CREATE INDEX ... WITH (...).
        let tbl = TableDef {
            schema: Some("dorm".into()),
            name: "room".into(),
            columns: vec![
                plain_col("room_id", PgType::Int8, true),
                plain_col("code", PgType::Text, false),
            ],
            pk_order: vec!["room_id".into()],
            foreign_keys: vec![],
            unique_constraints: vec![],
            indexes: vec![IndexDef {
                name: "ix_audit".into(),
                columns: vec!["code".into()],
                column_orders: vec![],
                unique: false,
                nulls_not_distinct: false,
                where_sql: None,
                method: IndexMethod::Btree,
                opclasses: vec![],
                include: vec![],
                exprs: vec![None],
                storage_params: vec![StorageParam::new(&key, &int_str).unwrap()],
            }],
            temporal_constraints: vec![],
            excludes: vec![],
            checks: vec![],
            partition_by: None,
            external_partition: false,
            temp_mode: None,
            unlogged: false,
            comment: None,
        };
        let ddls = compile_create_table(&tbl, None);
        let expected_with = format!("WITH ({key} = {int_str})");
        prop_assert!(ddls.iter().any(|s| s.contains(&expected_with)));

        // Invalid keys or values must be rejected.
        prop_assert!(StorageParam::new(&bad_key, "16").is_err());
        prop_assert!(StorageParam::new(&key, &bad_val).is_err());
        prop_assert!(validate_storage_param(&bad_key, "16").is_err());
        prop_assert!(validate_storage_param(&key, &bad_val).is_err());
        prop_assert!(format_storage_param_value(&key, &bad_val).is_err());
    }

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
