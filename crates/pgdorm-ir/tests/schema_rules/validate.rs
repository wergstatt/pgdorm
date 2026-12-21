use pgdorm_ir::{IndexMethod, IrError};

#[test]
fn validates_sql_ident_paths_and_custom_pg_types() {
    use pgdorm_ir::{
        civil_from_pg_days, civil_from_pg_micros, format_inet_addr, validate_custom_pg_type,
        validate_sql_ident_path,
    };

    for ok_ident in [
        "citext",
        "public.ltree",
        "\"Role\"",
        "\"My\"\"Schema\".\"UserRole\"",
        "pg_catalog.gist_trgm_ops",
        "col$1",
    ] {
        assert!(
            validate_sql_ident_path(ok_ident),
            "expected valid: {ok_ident}"
        );
    }
    for bad_ident in [
        "",
        "   ",
        "123bad",
        "a.b.c",
        "\"unterminated",
        "\"bad\"quote\"",
        "\"\"",
        "\"a\0b\"",
        "foo; DROP TABLE x",
        "a.b c",
    ] {
        assert!(
            !validate_sql_ident_path(bad_ident),
            "expected invalid: {bad_ident}"
        );
    }

    for ok_ty in [
        "citext",
        "public.ltree",
        "\"Role\"",
        "character(5)",
        "character varying(64)",
        "numeric(10, 2)",
        "vector(1536)[]",
        "time(6) with time zone",
        "timestamp without time zone[]",
        "double precision",
        "bit varying(16)",
    ] {
        assert!(
            validate_custom_pg_type(ok_ty).is_ok(),
            "expected ok: {ok_ty}"
        );
    }
    for bad_ty in [
        "",
        "   ",
        "text\0",
        "text; DROP TABLE x",
        "text DEFAULT 'x'",
        "numeric()",
        "numeric(1, 2, 3)",
        "numeric(abc)",
        "numeric(10",
        "int with time zone",
        "foo bar",
    ] {
        assert!(
            validate_custom_pg_type(bad_ty).is_err(),
            "expected err: {bad_ty}"
        );
    }

    // Extreme PG dates and BC dates without i64 microsecond overflow
    assert_eq!(civil_from_pg_days(0), (2000, 1, 1));
    assert_eq!(civil_from_pg_days(206_920_000), (568_527, 9, 20));
    assert_eq!(civil_from_pg_days(-730_485), (0, 1, 1)); // 0001-01-01 BC
    assert_eq!(civil_from_pg_micros(0), Some((2000, 1, 1, 0, 0, 0, 0)));
    assert_eq!(civil_from_pg_micros(i64::MAX), None);

    // INET/CIDR formatting
    assert_eq!(
        format_inet_addr(2, 32, &[10, 0, 0, 1], false).as_deref(),
        Some("10.0.0.1")
    );
    assert_eq!(
        format_inet_addr(2, 24, &[10, 0, 0, 1], false).as_deref(),
        Some("10.0.0.1/24")
    );
    assert_eq!(
        format_inet_addr(2, 32, &[10, 0, 0, 1], true).as_deref(),
        Some("10.0.0.1/32")
    );
    assert_eq!(
        format_inet_addr(3, 128, &std::net::Ipv6Addr::LOCALHOST.octets(), false).as_deref(),
        Some("::1")
    );
    assert_eq!(
        format_inet_addr(3, 64, &std::net::Ipv6Addr::LOCALHOST.octets(), true).as_deref(),
        Some("::1/64")
    );
    assert_eq!(format_inet_addr(2, 32, &[1, 2, 3], false), None);
    assert_eq!(format_inet_addr(9, 24, &[1, 2, 3, 4], false), None);
}

#[test]
fn validates_custom_index_methods_and_storage_params() -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_ir::{
        format_storage_param_value, is_valid_plain_pg_ident, validate_storage_param, StorageParam,
    };

    for ok_am in ["hnsw", "ivfflat", "spgist", "bm25", "_custom_am1"] {
        assert_eq!(
            ok_am.parse::<IndexMethod>(),
            Ok(IndexMethod::Custom(ok_am.to_owned()))
        );
        assert!(is_valid_plain_pg_ident(ok_am));
    }
    for bad_am in [
        "",
        "123am",
        "HNSW",
        "hnsw; DROP TABLE x",
        "\"hnsw\"",
        "a b",
        "hnsw-1",
        &"a".repeat(64),
    ] {
        assert!(matches!(
            IndexMethod::parse(bad_am),
            Err(IrError::InvalidIndexMethod { .. })
        ));
    }

    for (k, v, expected) in [
        ("m", "16", "16"),
        ("ef_construction", "64", "64"),
        ("offset", "-5", "-5"),
        ("ratio", "0.75", "0.75"),
        ("fastupdate", "OFF", "off"),
        ("autosummarize", "true", "true"),
        ("buffering", "auto", "'auto'"),
        ("buffering", "'auto'", "'auto'"),
        ("note", "'it''s ok'", "'it''s ok'"),
    ] {
        assert_eq!(validate_storage_param(k, v).as_deref(), Ok(expected));
        let param = StorageParam::new(k, v)?;
        assert_eq!(param.key(), k);
        assert_eq!(param.value_sql(), expected);
    }
    for (k, v) in [
        ("", "16"),
        ("1bad", "16"),
        ("BadKey", "16"),
        ("m; DROP TABLE x", "16"),
        ("m k", "16"),
        ("m", ""),
        ("m", "16\0"),
        ("m", "16); DROP TABLE x; --"),
        ("m", "'a'; DROP TABLE x"),
        ("m", "'unterminated"),
        ("m", "'bad'quote'"),
        ("m", "foo bar"),
        ("m", "1.2.3"),
        ("m", "-"),
        ("m", "'a\0b'"),
    ] {
        assert!(matches!(
            validate_storage_param(k, v),
            Err(IrError::InvalidStorageParam { .. })
        ));
        assert!(matches!(
            StorageParam::new(k, v),
            Err(IrError::InvalidStorageParam { .. })
        ));
    }
    assert!(format_storage_param_value("m", "16; DROP TABLE x").is_err());
    Ok(())
}

#[test]
fn validates_pg_operators_excludes_and_comma_typmods() {
    use pgdorm_ir::{validate_custom_pg_type, validate_pg_operator, ExcludeConstraintDef};

    for ok_op in [
        "=", "<>", "+", "-", "<->", "<=>", "<#>", "<+>", "<~>", "<%>", "&&", "@>", "<@", "-|-",
        "?", "?|", "?&", "->", "->>", "#>>", "~*", "!-", "@+",
    ] {
        assert!(validate_pg_operator(ok_op).is_ok());
    }
    assert!(validate_pg_operator(&"=".repeat(63)).is_ok());
    for bad_op in [
        "",
        "--",
        "a--b",
        "/*",
        "*/",
        "= ",
        " =",
        "AND",
        "=; DROP TABLE x",
        "'",
        "\"",
        "+-",
        "*+",
        "=-",
        "<+-",
        ">-",
    ] {
        assert!(matches!(
            validate_pg_operator(bad_op),
            Err(IrError::InvalidOperator { .. })
        ));
    }
    for len in [64, 65] {
        assert!(matches!(
            validate_pg_operator(&"=".repeat(len)),
            Err(IrError::InvalidOperator { .. })
        ));
    }

    let valid_ex = ExcludeConstraintDef {
        name: "ex_booking_room".into(),
        using: IndexMethod::Gist,
        elements: vec![
            ("room_id".into(), "=".into()),
            ("during".into(), "&&".into()),
        ],
        where_sql: Some("active IS TRUE".into()),
    };
    assert!(valid_ex.validate().is_ok());
    assert!(matches!(
        ExcludeConstraintDef {
            name: "ex_empty".into(),
            using: IndexMethod::Gist,
            elements: vec![],
            where_sql: None,
        }
        .validate(),
        Err(IrError::InvalidExcludeConstraint { .. })
    ));
    assert!(matches!(
        ExcludeConstraintDef {
            name: "ex_blank".into(),
            using: IndexMethod::Gist,
            elements: vec![("   ".into(), "=".into())],
            where_sql: None,
        }
        .validate(),
        Err(IrError::InvalidExcludeConstraint { .. })
    ));
    assert!(matches!(
        ExcludeConstraintDef {
            name: "ex_bad_op".into(),
            using: IndexMethod::Gist,
            elements: vec![("room_id".into(), "=; DROP TABLE x".into())],
            where_sql: None,
        }
        .validate(),
        Err(IrError::InvalidOperator { .. })
    ));

    for ok_ty in [
        "geometry(Polygon, 4326)",
        "geography(Point, 4326)",
        "public.geometry(MultiPolygonZ, 4326)[]",
        "vector(1536)",
        "halfvec(768)",
    ] {
        assert!(validate_custom_pg_type(ok_ty).is_ok());
    }
    for bad_ty in [
        "geometry()",
        "geometry(Polygon, )",
        "geometry(123bad, 4326)",
        "geometry('Polygon', 4326)",
        "geometry(Polygon; DROP TABLE x)",
        "geometry(Polygon, 4326); DROP TABLE x",
        "geometry(a, b, c, d, e)",
    ] {
        assert!(validate_custom_pg_type(bad_ty).is_err());
    }
}

#[test]
fn validates_index_opclass_identifier_paths() {
    use pgdorm_ir::{validate_opclass, validate_opclasses};

    assert_eq!(validate_opclass(""), Ok(()));
    assert_eq!(validate_opclass("   "), Ok(()));
    assert_eq!(validate_opclass("varchar_pattern_ops"), Ok(()));
    assert_eq!(validate_opclass("pg_catalog.text_ops"), Ok(()));
    assert_eq!(validate_opclass("\"MySchema\".\"MyOps\""), Ok(()));
    assert!(matches!(
        validate_opclass("text_ops; DROP TABLE room"),
        Err(IrError::InvalidIndexOpclass { .. })
    ));
    assert!(matches!(
        validate_opclass("a.b.c"),
        Err(IrError::InvalidIndexOpclass { .. })
    ));

    assert_eq!(
        validate_opclasses(&[
            Some("varchar_pattern_ops".into()),
            None,
            Some("pg_catalog.text_ops".into()),
        ]),
        Ok(())
    );
    assert!(matches!(
        validate_opclasses(&[None, Some("bad; DROP".into())]),
        Err(IrError::InvalidIndexOpclass { .. })
    ));
}

#[test]
fn validates_collation_names_and_definitions() {
    use pgdorm_ir::{parse_collation_name, validate_collation_def};

    assert_eq!(parse_collation_name("C"), Ok((None, "C".into())));
    assert_eq!(
        parse_collation_name("case_insensitive"),
        Ok((None, "case_insensitive".into()))
    );
    assert_eq!(
        parse_collation_name("dorm.case_insensitive"),
        Ok((Some("dorm".into()), "case_insensitive".into()))
    );
    assert_eq!(
        parse_collation_name("\"MySchema\".\"en-US\""),
        Ok((Some("MySchema".into()), "en-US".into()))
    );
    assert_eq!(
        parse_collation_name("\"a\"\"b\""),
        Ok((None, "a\"b".into()))
    );
    assert_eq!(
        parse_collation_name("\"a\"\"\".b"),
        Ok((Some("a\"".into()), "b".into()))
    );
    for bad in [
        "",
        "   ",
        "bad\0name",
        "a.b.c",
        "\"unclosed",
        "\"\"",
        "\"a\"b\"",
        "ci; DROP TABLE room",
        "123bad",
    ] {
        assert!(
            matches!(
                parse_collation_name(bad),
                Err(IrError::InvalidCollation { .. })
            ),
            "expected InvalidCollation for {bad:?}"
        );
    }

    assert_eq!(
        validate_collation_def("dorm", "ci", "icu", "und-u-ks-level2"),
        Ok(())
    );
    assert_eq!(
        validate_collation_def("dorm", "posix_ci", "LIBC", "en_US.UTF-8"),
        Ok(())
    );
    assert_eq!(
        validate_collation_def("dorm", "utf8_bin", "builtin", "C.UTF-8"),
        Ok(())
    );
    for (s, n, p, l) in [
        ("", "ci", "icu", "und"),
        ("dorm\0", "ci", "icu", "und"),
        ("dorm", "  ", "icu", "und"),
        ("dorm", "ci\0", "icu", "und"),
        ("dorm", "ci", "unknown", "und"),
        ("dorm", "ci", "icu", ""),
        ("dorm", "ci", "icu", "und\0"),
    ] {
        assert!(
            matches!(
                validate_collation_def(s, n, p, l),
                Err(IrError::InvalidCollation { .. })
            ),
            "expected InvalidCollation for ({s:?}, {n:?}, {p:?}, {l:?})"
        );
    }
}

#[test]
fn pg_type_text_param_format_and_array_dims_match_wire_contract() {
    use pgdorm_ir::{PgType, RangeSubType};

    let arr = |ty: PgType| PgType::Array(Box::new(ty));
    for (ty, expected_text) in [
        (PgType::Custom("citext".into()), true),
        (PgType::Unknown, true),
        (PgType::Jsonpath, true),
        (PgType::Tsvector, true),
        (PgType::Tsquery, true),
        (PgType::Regconfig, true),
        (arr(PgType::Unknown), true),
        (PgType::Int4, false),
        (PgType::Text, false),
        (PgType::Jsonb, false),
        (PgType::Range(RangeSubType::Int4), false),
        (arr(PgType::Text), false),
        (arr(PgType::Custom("point".into())), false),
    ] {
        assert_eq!(
            ty.uses_text_param_format(),
            expected_text,
            "uses_text_param_format({ty:?})"
        );
    }

    for (ty, expected_dims) in [
        (PgType::Int4, 0u8),
        (arr(PgType::Int4), 1),
        (arr(arr(PgType::Int4)), 2),
        (arr(arr(arr(PgType::Text))), 3),
    ] {
        assert_eq!(ty.array_dims(), expected_dims, "array_dims({ty:?})");
    }
}
