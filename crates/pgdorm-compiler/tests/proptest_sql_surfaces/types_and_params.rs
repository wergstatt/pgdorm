//! Property tests for custom types, infix operators, and index storage parameters.

use pgdorm_compiler::{compile_create_table, BinOp};
use pgdorm_ir::{
    format_storage_param_value, validate_custom_pg_type, validate_pg_operator,
    validate_storage_param, IndexDef, IndexMethod, PgType, StorageParam, TableDef,
    PG_MAX_IDENT_BYTES,
};
use proptest::prelude::*;

use crate::helpers::{plain_col, valid_ident, valid_pg_operator_strategy};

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
}
