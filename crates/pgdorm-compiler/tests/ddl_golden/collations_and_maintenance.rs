//! Collation, `REINDEX`, `REPACK`, and `TRUNCATE` DDL tests.

use pgdorm_compiler::{compile_ddl, DdlStmt};

use crate::helpers::col;

#[test]
fn compiles_column_collations_and_collation_ddl() -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_compiler::{compile_create_table, compile_ddl_checked};
    use pgdorm_ir::{ColumnDef, IrError, PgType, TableDef};

    let mut name_col = col("name", "text");
    name_col.collation = Some("dorm.case_insensitive".into());
    let ct = compile_ddl_checked(&DdlStmt::CreateTable {
        schema: "dorm".into(),
        name: "guest".into(),
        columns: vec![col("guest_id", "bigint"), name_col],
        primary_key_name: None,
        pk_columns: vec!["guest_id".into()],
        uniques: vec![],
        temporals: vec![],
        excludes: vec![],
        fks: vec![],
        checks: vec![],
        partition_by: None,
        unlogged: false,
    })?;
    assert!(
        ct.contains("name TEXT COLLATE dorm.case_insensitive NOT NULL"),
        "{ct}"
    );

    let mut quoted_col = col("label", "text");
    quoted_col.collation = Some("\"en-US\"".into());
    let add_col = compile_ddl_checked(&DdlStmt::AddColumn {
        schema: "dorm".into(),
        table: "guest".into(),
        column: quoted_col,
    })?;
    assert_eq!(
        add_col,
        "ALTER TABLE dorm.guest\n  ADD COLUMN label TEXT COLLATE \"en-US\" NOT NULL"
    );

    let tbl = TableDef {
        schema: Some("dorm".into()),
        name: "guest".into(),
        columns: vec![ColumnDef {
            name: "email".into(),
            pg_type: PgType::Text,
            nullable: false,
            primary_key: false,
            unique: false,
            nulls_not_distinct: false,
            identity: false,
            is_discriminator: false,
            default_sql: None,
            generated: None,
            collation: Some("dorm.\"CaseInsensitive\"".into()),
            comment: None,
        }],
        pk_order: vec![],
        foreign_keys: vec![],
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
    let table_sql = compile_create_table(&tbl, None);
    assert!(
        table_sql[0].contains("email TEXT COLLATE dorm.\"CaseInsensitive\" NOT NULL"),
        "{}",
        table_sql[0]
    );

    let mut bad_col = col("bad", "text");
    bad_col.collation = Some("en-US; DROP TABLE guest".into());
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::AddColumn {
            schema: "dorm".into(),
            table: "guest".into(),
            column: bad_col.clone(),
        }),
        Err(IrError::InvalidCollation { .. })
    ));
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::CreateTable {
            schema: "dorm".into(),
            name: "guest".into(),
            columns: vec![bad_col.clone()],
            primary_key_name: None,
            pk_columns: vec![],
            uniques: vec![],
            temporals: vec![],
            excludes: vec![],
            fks: vec![],
            checks: vec![],
            partition_by: None,
            unlogged: false,
        }),
        Err(IrError::InvalidCollation { .. })
    ));
    let safe_fallback = compile_ddl(&DdlStmt::AddColumn {
        schema: "dorm".into(),
        table: "guest".into(),
        column: bad_col,
    });
    assert!(
        safe_fallback.contains("COLLATE \"en-US; DROP TABLE guest\""),
        "{safe_fallback}"
    );

    assert_eq!(
        compile_ddl_checked(&DdlStmt::CreateCollation {
            schema: "dorm".into(),
            name: "case_insensitive".into(),
            provider: "ICU".into(),
            locale: "und-u-ks-level2".into(),
            deterministic: false,
            if_not_exists: true,
        })?,
        "CREATE COLLATION IF NOT EXISTS dorm.case_insensitive (provider = icu, locale = 'und-u-ks-level2', deterministic = false)"
    );
    assert_eq!(
        compile_ddl_checked(&DdlStmt::CreateCollation {
            schema: "dorm".into(),
            name: "PhoneBook".into(),
            provider: "icu".into(),
            locale: "de'test".into(),
            deterministic: true,
            if_not_exists: false,
        })?,
        "CREATE COLLATION dorm.\"PhoneBook\" (provider = icu, locale = 'de''test', deterministic = true)"
    );
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::CreateCollation {
            schema: "dorm".into(),
            name: "bad".into(),
            provider: "sql".into(),
            locale: "en".into(),
            deterministic: true,
            if_not_exists: false,
        }),
        Err(IrError::InvalidCollation { .. })
    ));

    assert_eq!(
        compile_ddl_checked(&DdlStmt::DropCollation {
            schema: "dorm".into(),
            name: "case_insensitive".into(),
            if_exists: true,
            cascade: true,
        })?,
        "DROP COLLATION IF EXISTS dorm.case_insensitive CASCADE"
    );
    assert_eq!(
        compile_ddl_checked(&DdlStmt::DropCollation {
            schema: "dorm".into(),
            name: "case_insensitive".into(),
            if_exists: false,
            cascade: false,
        })?,
        "DROP COLLATION dorm.case_insensitive"
    );
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::DropCollation {
            schema: "".into(),
            name: "ci".into(),
            if_exists: true,
            cascade: false,
        }),
        Err(IrError::InvalidCollation { .. })
    ));
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::DropCollation {
            schema: "dorm".into(),
            name: "ci\0".into(),
            if_exists: true,
            cascade: false,
        }),
        Err(IrError::InvalidCollation { .. })
    ));
    Ok(())
}

#[test]
fn compiles_reindex_repack_and_truncate() {
    use pgdorm_compiler::{
        compile_coverage_probe, compile_truncate, query_referenced_functions, QueryAst,
        SchemaNullability, TruncateStmt,
    };

    assert_eq!(
        compile_ddl(&DdlStmt::ReindexIndex {
            schema: "dorm".into(),
            name: "ix_guest_email".into(),
            concurrently: false,
        }),
        "REINDEX INDEX dorm.ix_guest_email"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::ReindexIndex {
            schema: "dorm".into(),
            name: "ix_guest_email".into(),
            concurrently: true,
        }),
        "REINDEX INDEX CONCURRENTLY dorm.ix_guest_email"
    );

    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "booking".into(),
            using_index: None,
            concurrently: true,
            analyze: false,
        }),
        "REPACK (CONCURRENTLY) dorm.booking"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "booking".into(),
            using_index: None,
            concurrently: true,
            analyze: true,
        }),
        "REPACK (CONCURRENTLY, ANALYZE) dorm.booking"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "booking".into(),
            using_index: None,
            concurrently: false,
            analyze: true,
        }),
        "REPACK (ANALYZE) dorm.booking"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "booking".into(),
            using_index: None,
            concurrently: false,
            analyze: false,
        }),
        "REPACK dorm.booking"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "booking".into(),
            using_index: Some("ix_booking_room".into()),
            concurrently: true,
            analyze: true,
        }),
        "REPACK (CONCURRENTLY, ANALYZE) dorm.booking USING INDEX ix_booking_room"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "booking".into(),
            using_index: Some("   ".into()),
            concurrently: false,
            analyze: false,
        }),
        "REPACK dorm.booking"
    );

    let trunc = TruncateStmt {
        schema: Some("pg_temp".into()),
        table: "stage_items".into(),
        tag: Some("stage.clear".into()),
    };
    let compiled = compile_truncate(&trunc);
    assert_eq!(
        compiled.sql,
        "TRUNCATE TABLE pg_temp.stage_items\n/* op:stage.clear */"
    );
    assert_eq!(
        compile_truncate(&TruncateStmt {
            schema: None,
            table: "stage_items".into(),
            tag: None,
        })
        .sql,
        "TRUNCATE TABLE stage_items"
    );
    let ast = QueryAst::Truncate(Box::new(trunc));
    assert!(query_referenced_functions(&ast).is_empty());
    let probe = compile_coverage_probe(&ast, &SchemaNullability::default());
    assert!(probe.is_ok());
}
