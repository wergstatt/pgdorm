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
        checks: vec![],
        partition_by: None,
        temp_mode: None,
        unlogged: false,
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
        checks: vec![],
        partition_by: None,
        temp_mode: None,
        unlogged: false,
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
    assert!(matches!(
        ReferentialAction::parse("INVALID", vec![]),
        Err(IrError::InvalidReferentialAction { .. })
    ));

    let actions = [
        (ReferentialAction::NoAction, "NO ACTION", "no action"),
        (ReferentialAction::Restrict, "RESTRICT", "restrict"),
        (ReferentialAction::Cascade, "CASCADE", "cascade"),
        (ReferentialAction::SetDefault, "SET DEFAULT", "set default"),
        (ReferentialAction::SetNull(vec![]), "SET NULL", "set null"),
        (
            ReferentialAction::SetNull(vec!["a".into(), "b".into()]),
            "SET NULL (a, b)",
            "set null(a,b)",
        ),
    ];
    for (act, sql, label) in actions {
        assert_eq!(act.to_sql(), sql);
        assert_eq!(act.short_label(), label);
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
        assert_eq!(IndexMethod::parse(raw), Some(expected));
        assert_eq!(expected.as_sql(), raw.to_ascii_lowercase());
    }
    assert_eq!(IndexMethod::parse("spgist"), None);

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
            opclass: None,
            exprs: vec![],
        }],
        temporal_constraints: vec![],
        checks: vec![],
        partition_by: None,
        temp_mode: None,
        unlogged: false,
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
