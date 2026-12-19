use pgdorm_ir::{
    auto_ix_ident, ColumnDef, ForeignKeyDef, IndexColumnOrder, IndexDef, IndexMethod, IrError,
    PartitionStrategy, PgType, ReferentialAction, TableDef, UniqueConstraint,
};

fn test_col(name: &str, pg_type: PgType, primary_key: bool, identity: bool) -> ColumnDef {
    ColumnDef {
        name: name.into(),
        pg_type,
        nullable: false,
        primary_key,
        unique: false,
        nulls_not_distinct: false,
        identity,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: None,
    }
}

fn test_fk(
    cols: &[&str],
    ref_table: &str,
    ref_cols: &[&str],
    on_delete: ReferentialAction,
) -> ForeignKeyDef {
    ForeignKeyDef {
        name: None,
        columns: cols.iter().map(|s| (*s).into()).collect(),
        ref_schema: None,
        ref_table: ref_table.into(),
        ref_columns: ref_cols.iter().map(|s| (*s).into()).collect(),
        on_delete: Some(on_delete),
        auto_index: true,
        deferrable: false,
        initially_deferred: false,
        enforced: true,
        period: false,
    }
}

#[test]
fn auto_index_fk_skips_pk_leftmost_prefix_and_indexes_others() {
    let table = TableDef {
        schema: None,
        name: "project_membership".to_string(),
        columns: vec![
            test_col("tenant_id", PgType::Uuid, true, false),
            test_col("user_id", PgType::Uuid, true, false),
            test_col("project_id", PgType::Uuid, true, false),
            test_col("role_id", PgType::Uuid, true, false),
        ],
        pk_order: vec![],
        foreign_keys: vec![
            test_fk(
                &["tenant_id", "user_id"],
                "users",
                &["tenant_id", "id"],
                ReferentialAction::Cascade,
            ),
            test_fk(
                &["tenant_id", "project_id"],
                "projects",
                &["tenant_id", "id"],
                ReferentialAction::Cascade,
            ),
            test_fk(
                &["tenant_id", "role_id"],
                "roles",
                &["tenant_id", "id"],
                ReferentialAction::Restrict,
            ),
        ],
        unique_constraints: vec![],
        indexes: vec![],
        temporal_constraints: vec![],
        excludes: vec![],
        checks: vec![],
        partition_by: None,
        external_partition: false,
        temp_mode: None,
        unlogged: false,
        comment: None,
    };

    let indexes = table.resolved_indexes();
    assert_eq!(indexes.len(), 2);
    assert_eq!(
        indexes[0].name,
        auto_ix_ident(
            "project_membership",
            &["tenant_id", "project_id"],
            &[],
            false,
            None,
            None,
            None,
        )
    );
    assert_eq!(
        indexes[1].name,
        auto_ix_ident(
            "project_membership",
            &["tenant_id", "role_id"],
            &[],
            false,
            None,
            None,
            None,
        )
    );
}

#[test]
fn auto_index_fk_skips_table_unique_leftmost_prefix() {
    let table = TableDef {
        schema: None,
        name: "project_membership".to_string(),
        columns: vec![
            test_col("project_membership_id", PgType::Int8, true, true),
            test_col("tenant_id", PgType::Int8, false, false),
            test_col("member_id", PgType::Int8, false, false),
            test_col("project_id", PgType::Int8, false, false),
        ],
        foreign_keys: vec![
            test_fk(
                &["tenant_id", "member_id"],
                "member",
                &["tenant_id", "member_id"],
                ReferentialAction::Cascade,
            ),
            test_fk(
                &["tenant_id", "project_id"],
                "project",
                &["tenant_id", "project_id"],
                ReferentialAction::Cascade,
            ),
        ],
        unique_constraints: vec![UniqueConstraint {
            name: None,
            columns: vec!["tenant_id".into(), "member_id".into(), "project_id".into()],
            nulls_not_distinct: false,
        }],
        pk_order: vec![],
        indexes: vec![],
        temporal_constraints: vec![],
        excludes: vec![],
        checks: vec![],
        partition_by: None,
        external_partition: false,
        temp_mode: None,
        unlogged: false,
        comment: None,
    };

    let indexes = table.resolved_indexes();
    assert_eq!(indexes.len(), 1);
    assert_eq!(
        indexes[0].name,
        auto_ix_ident(
            "project_membership",
            &["tenant_id", "project_id"],
            &[],
            false,
            None,
            None,
            None,
        )
    );
}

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
fn parses_and_formats_referential_actions() {
    assert_eq!(
        ReferentialAction::parse("no_action", vec![]),
        Ok(ReferentialAction::NoAction)
    );
    assert_eq!(
        ReferentialAction::parse("RESTRICT", vec![]),
        Ok(ReferentialAction::Restrict)
    );
    assert_eq!(
        ReferentialAction::parse("cascade", vec![]),
        Ok(ReferentialAction::Cascade)
    );
    assert_eq!(
        ReferentialAction::parse("SET DEFAULT", vec![]),
        Ok(ReferentialAction::SetDefault)
    );
    assert_eq!(
        ReferentialAction::parse("set_null", vec![]),
        Ok(ReferentialAction::SetNull(vec![]))
    );
    assert_eq!(
        ReferentialAction::parse("SET NULL (\"a\"\"b\", col2)", vec![]),
        Ok(ReferentialAction::SetNull(vec![
            "a\"b".into(),
            "col2".into()
        ]))
    );
    assert_eq!(
        ReferentialAction::parse("SET NULL (\"a, b\", \"c\")", vec![]),
        Ok(ReferentialAction::SetNull(vec!["a, b".into(), "c".into()]))
    );
    assert!(matches!(
        ReferentialAction::parse("INVALID", vec![]),
        Err(IrError::InvalidReferentialAction { .. })
    ));

    let actions = [
        (ReferentialAction::NoAction, "NO ACTION"),
        (ReferentialAction::Restrict, "RESTRICT"),
        (ReferentialAction::Cascade, "CASCADE"),
        (ReferentialAction::SetDefault, "SET DEFAULT"),
        (ReferentialAction::SetNull(vec![]), "SET NULL"),
        (
            ReferentialAction::SetNull(vec!["a".into(), "b".into()]),
            "SET NULL (a, b)",
        ),
    ];
    for (act, sql) in actions {
        assert_eq!(act.to_sql(), sql);
    }
}

#[test]
fn parses_and_formats_index_and_partition_enums() {
    for (raw, expected) in [
        ("btree", IndexMethod::Btree),
        ("GIN", IndexMethod::Gin),
        ("gist", IndexMethod::Gist),
        ("brin", IndexMethod::Brin),
        ("hash", IndexMethod::Hash),
    ] {
        assert_eq!(IndexMethod::parse(raw), Ok(expected.clone()));
        assert_eq!(expected.as_sql(), raw.to_ascii_lowercase());
    }
    assert_eq!(
        IndexMethod::parse("spgist"),
        Ok(IndexMethod::Custom("spgist".to_owned()))
    );
    assert_eq!(IndexMethod::Custom("hnsw".to_owned()).as_sql(), "hnsw");

    for (raw, expected, sql) in [
        ("", IndexColumnOrder::Asc, ""),
        ("asc", IndexColumnOrder::Asc, ""),
        ("desc", IndexColumnOrder::Desc, "DESC"),
        (
            "asc_nulls_first",
            IndexColumnOrder::AscNullsFirst,
            "ASC NULLS FIRST",
        ),
        (
            "ASC NULLS LAST",
            IndexColumnOrder::AscNullsLast,
            "ASC NULLS LAST",
        ),
        (
            "desc_nulls_first",
            IndexColumnOrder::DescNullsFirst,
            "DESC NULLS FIRST",
        ),
        (
            "DESC NULLS LAST",
            IndexColumnOrder::DescNullsLast,
            "DESC NULLS LAST",
        ),
    ] {
        assert_eq!(raw.parse::<IndexColumnOrder>(), Ok(expected));
        assert_eq!(expected.as_sql(), sql);
    }
    assert!(matches!(
        "sideways".parse::<IndexColumnOrder>(),
        Err(IrError::InvalidIndexColumnOrder { .. })
    ));

    for (raw, expected, sql) in [
        ("range", PartitionStrategy::Range, "RANGE"),
        ("LIST", PartitionStrategy::List, "LIST"),
        ("hash", PartitionStrategy::Hash, "HASH"),
    ] {
        assert_eq!(raw.parse::<PartitionStrategy>(), Ok(expected));
        assert_eq!(expected.as_sql(), sql);
    }
    assert!(matches!(
        "custom".parse::<PartitionStrategy>(),
        Err(IrError::InvalidPartitionStrategy { .. })
    ));
}

#[test]
fn resolved_indexes_handles_pk_order_nullable_fk_unique_col_and_explicit_indexes() {
    let mut nullable_col = test_col("parent_id", PgType::Int8, false, false);
    nullable_col.nullable = true;
    let mut unique_col = test_col("code_id", PgType::Int8, false, false);
    unique_col.unique = true;

    let mut disabled_fk = test_fk(
        &["other_id"],
        "other",
        &["other_id"],
        ReferentialAction::NoAction,
    );
    disabled_fk.auto_index = false;

    let table = TableDef {
        schema: Some("core".into()),
        name: "item".into(),
        columns: vec![
            test_col("item_id", PgType::Int8, true, true),
            nullable_col,
            unique_col,
            test_col("explicit_id", PgType::Int8, false, false),
            test_col("other_id", PgType::Int8, false, false),
        ],
        pk_order: vec!["item_id".into()],
        foreign_keys: vec![
            test_fk(
                &["parent_id"],
                "item",
                &["item_id"],
                ReferentialAction::SetNull(vec![]),
            ),
            test_fk(
                &["parent_id"],
                "item",
                &["item_id"],
                ReferentialAction::NoAction,
            ),
            test_fk(
                &["code_id"],
                "code",
                &["code_id"],
                ReferentialAction::Restrict,
            ),
            test_fk(
                &["explicit_id"],
                "exp",
                &["exp_id"],
                ReferentialAction::Cascade,
            ),
            disabled_fk,
        ],
        unique_constraints: vec![],
        indexes: vec![IndexDef {
            name: "ix_item_explicit".into(),
            columns: vec!["explicit_id".into()],
            column_orders: vec![],
            unique: false,
            nulls_not_distinct: false,
            where_sql: None,
            method: IndexMethod::Btree,
            opclasses: vec![],
            include: vec![],
            exprs: vec![],
            storage_params: vec![],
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

    assert_eq!(table.primary_key_columns(), vec!["item_id"]);
    let indexes = table.resolved_indexes();
    assert_eq!(indexes.len(), 2);
    assert_eq!(indexes[0].name, "ix_item_explicit");
    assert_eq!(indexes[1].columns, vec!["parent_id"]);
    assert_eq!(
        indexes[1].where_sql.as_deref(),
        Some("parent_id IS NOT NULL")
    );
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
        &"+".repeat(64),
    ] {
        assert!(matches!(
            validate_pg_operator(bad_op),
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
fn period_fk_auto_generates_gist_index_and_deduplicates_against_temporal_and_gist_indexes() {
    use pgdorm_ir::{RangeSubType, TemporalConstraint};

    let mut period_fk = test_fk(
        &["room_id", "during"],
        "room_slot",
        &["room_id", "during"],
        ReferentialAction::NoAction,
    );
    period_fk.period = true;

    // B-tree PK does NOT satisfy a temporal PERIOD FK: auto-generates GiST index.
    let base_table = TableDef {
        schema: Some("dorm".into()),
        name: "stay".into(),
        columns: vec![
            test_col("room_id", PgType::Int8, true, false),
            test_col("during", PgType::Range(RangeSubType::Date), true, false),
        ],
        pk_order: vec![],
        foreign_keys: vec![period_fk.clone(), period_fk.clone()],
        unique_constraints: vec![],
        indexes: vec![],
        temporal_constraints: vec![],
        excludes: vec![],
        checks: vec![],
        partition_by: None,
        external_partition: false,
        temp_mode: None,
        unlogged: false,
        comment: None,
    };
    let resolved = base_table.resolved_indexes();
    assert_eq!(resolved.len(), 1);
    assert_eq!(resolved[0].method, IndexMethod::Gist);
    assert_eq!(
        resolved[0].name,
        auto_ix_ident(
            "stay",
            &["room_id", "during"],
            &[],
            false,
            None,
            Some("gist"),
            None,
        )
    );

    // TemporalPrimaryKey (or TemporalUnique) creates a GiST index -> deduplicated!
    let mut with_temporal_pk = base_table.clone();
    with_temporal_pk
        .temporal_constraints
        .push(TemporalConstraint {
            name: None,
            columns: vec!["room_id".into()],
            range_column: "during".into(),
            is_primary_key: true,
        });
    assert!(with_temporal_pk.resolved_indexes().is_empty());

    // Explicit non-partial GiST index -> deduplicated!
    let mut with_gist_idx = base_table.clone();
    with_gist_idx.indexes.push(IndexDef {
        name: "ix_stay_room_during_gist".into(),
        columns: vec!["room_id".into(), "during".into()],
        column_orders: vec![],
        unique: false,
        nulls_not_distinct: false,
        where_sql: None,
        method: IndexMethod::Gist,
        opclasses: vec![],
        include: vec![],
        exprs: vec![],
        storage_params: vec![],
    });
    assert_eq!(with_gist_idx.resolved_indexes().len(), 1);
    assert_eq!(
        with_gist_idx.resolved_indexes()[0].name,
        "ix_stay_room_during_gist"
    );

    // Partial GiST index does NOT suppress the auto-generated GiST FK index.
    let mut with_partial_gist = base_table;
    with_partial_gist.indexes.push(IndexDef {
        name: "ix_stay_partial_gist".into(),
        columns: vec!["room_id".into(), "during".into()],
        column_orders: vec![],
        unique: false,
        nulls_not_distinct: false,
        where_sql: Some("room_id > 0".into()),
        method: IndexMethod::Gist,
        opclasses: vec![],
        include: vec![],
        exprs: vec![],
        storage_params: vec![],
    });
    assert_eq!(with_partial_gist.resolved_indexes().len(), 2);
}

#[test]
fn expression_index_does_not_suppress_auto_fk_index() {
    let mut table = TableDef {
        schema: None,
        name: "invite".into(),
        columns: vec![
            test_col("invite_id", PgType::Int8, true, false),
            test_col("tenant_id", PgType::Int8, false, false),
            test_col("email", PgType::Text, false, false),
        ],
        pk_order: vec![],
        foreign_keys: vec![
            test_fk(
                &["email"],
                "account",
                &["email"],
                ReferentialAction::Cascade,
            ),
            test_fk(
                &["tenant_id"],
                "tenant",
                &["tenant_id"],
                ReferentialAction::Cascade,
            ),
        ],
        unique_constraints: vec![],
        indexes: vec![IndexDef {
            name: "ix_invite_lower_email".into(),
            columns: vec!["email".into()],
            column_orders: vec![],
            unique: false,
            nulls_not_distinct: false,
            where_sql: None,
            method: IndexMethod::Btree,
            opclasses: vec![],
            include: vec![],
            exprs: vec![Some("lower(email)".into())],
            storage_params: vec![],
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

    // Pure expression index on lower(email) must NOT suppress auto-FK on email.
    let resolved = table.resolved_indexes();
    assert_eq!(resolved.len(), 3);
    assert!(resolved
        .iter()
        .any(|ix| ix.columns == ["email"] && ix.exprs.is_empty()));
    assert!(resolved.iter().any(|ix| ix.columns == ["tenant_id"]));

    // Mixed (tenant_id, lower(email)) covers plain prefix ["tenant_id"] only, not ["email"].
    table.indexes = vec![IndexDef {
        name: "ix_invite_tenant_lower_email".into(),
        columns: vec!["tenant_id".into(), "email".into()],
        column_orders: vec![],
        unique: false,
        nulls_not_distinct: false,
        where_sql: None,
        method: IndexMethod::Btree,
        opclasses: vec![],
        include: vec![],
        exprs: vec![None, Some("lower(email)".into())],
        storage_params: vec![],
    }];
    let resolved_mixed = table.resolved_indexes();
    assert_eq!(resolved_mixed.len(), 2);
    assert!(resolved_mixed
        .iter()
        .any(|ix| ix.columns == ["email"] && ix.exprs.is_empty()));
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
