mod auto_index;
mod validate;

use pgdorm_ir::{
    ColumnDef, ForeignKeyDef, IndexColumnOrder, IndexMethod, IrError, PartitionStrategy, PgType,
    ReferentialAction,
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
    assert_eq!(
        ReferentialAction::parse("SET NULL (col\")", vec![]),
        Ok(ReferentialAction::SetNull(vec!["col\"".into()]))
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
