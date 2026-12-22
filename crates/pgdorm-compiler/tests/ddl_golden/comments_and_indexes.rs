//! `COMMENT ON` and index `INCLUDE`/opclass DDL tests.

use pgdorm_compiler::DdlStmt;

#[test]
fn compiles_comment_on_table_and_column_ddl_and_rejects_invalid_comments(
) -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_compiler::{compile_create_table, compile_ddl, compile_ddl_checked, DdlStmt};
    use pgdorm_ir::{ColumnDef, IrError, PgType, TableDef};

    let tbl_set = compile_ddl_checked(&DdlStmt::CommentOnTable {
        schema: Some("dorm".into()),
        table: "room".into(),
        comment: Some("Elephant's sleeping quarters".into()),
    })?;
    assert_eq!(
        tbl_set,
        "COMMENT ON TABLE dorm.room IS 'Elephant''s sleeping quarters'"
    );

    let tbl_clear = compile_ddl_checked(&DdlStmt::CommentOnTable {
        schema: None,
        table: "order".into(),
        comment: None,
    })?;
    assert_eq!(tbl_clear, "COMMENT ON TABLE \"order\" IS NULL");

    let col_set = compile_ddl_checked(&DdlStmt::CommentOnColumn {
        schema: Some("dorm".into()),
        table: "room".into(),
        column: "max_weight_kg".into(),
        comment: Some("Floor load limit (kg)".into()),
    })?;
    assert_eq!(
        col_set,
        "COMMENT ON COLUMN dorm.room.max_weight_kg IS 'Floor load limit (kg)'"
    );

    let col_clear = compile_ddl(&DdlStmt::CommentOnColumn {
        schema: Some("dorm".into()),
        table: "room".into(),
        column: "max_weight_kg".into(),
        comment: None,
    });
    assert_eq!(
        col_clear,
        "COMMENT ON COLUMN dorm.room.max_weight_kg IS NULL"
    );

    assert!(matches!(
        compile_ddl_checked(&DdlStmt::CommentOnTable {
            schema: Some("dorm".into()),
            table: "room".into(),
            comment: Some(String::new()),
        }),
        Err(IrError::InvalidDdlExpression { .. })
    ));
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::CommentOnColumn {
            schema: Some("dorm".into()),
            table: "room".into(),
            column: "code".into(),
            comment: Some("bad\0text".into()),
        }),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let base_col = |name: &str, pg_type: PgType, pk: bool, comment: Option<&str>| ColumnDef {
        name: name.into(),
        pg_type,
        nullable: false,
        primary_key: pk,
        unique: false,
        nulls_not_distinct: false,
        identity: pk,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: comment.map(str::to_owned),
    };
    let mut room = TableDef {
        schema: Some("dorm".into()),
        name: "room".into(),
        columns: vec![
            base_col("room_id", PgType::Int8, true, None),
            base_col("code", PgType::Text, false, None),
        ],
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
    assert_eq!(compile_create_table(&room, None).len(), 1);

    room.comment = Some("Room's catalog".into());
    room.columns[1].comment = Some("Short room code".into());
    let with_comments = compile_create_table(&room, None);
    assert_eq!(with_comments.len(), 3);
    assert_eq!(
        with_comments[1],
        "COMMENT ON TABLE dorm.room IS 'Room''s catalog'"
    );
    assert_eq!(
        with_comments[2],
        "COMMENT ON COLUMN dorm.room.code IS 'Short room code'"
    );
    Ok(())
}

#[test]
fn compiles_create_index_with_include_and_per_column_opclasses(
) -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_compiler::compile_ddl_checked;
    use pgdorm_compiler::ddl::{format_create_index_sql_checked, CreateIndexSqlSpec};
    use pgdorm_ir::{IndexColumnOrder, IndexMethod, IrError};

    let sql = compile_ddl_checked(&DdlStmt::CreateIndex {
        schema: "dorm".into(),
        table: "guest".into(),
        name: "ix_guest_lookup".into(),
        columns: vec!["last_name".into(), "dormitory_id".into(), "code".into()],
        unique: true,
        nulls_not_distinct: true,
        concurrently: false,
        where_sql: Some("active IS TRUE".into()),
        method: IndexMethod::Btree,
        opclasses: vec![
            Some("varchar_pattern_ops".into()),
            None,
            Some("pg_catalog.text_ops".into()),
        ],
        include: vec!["email".into(), "phone".into()],
    })?;
    assert_eq!(
        sql,
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_guest_lookup\n  ON dorm.guest (last_name varchar_pattern_ops, dormitory_id, code pg_catalog.text_ops) INCLUDE (email, phone) NULLS NOT DISTINCT\n  WHERE active IS TRUE"
    );

    let bad = compile_ddl_checked(&DdlStmt::CreateIndex {
        schema: "dorm".into(),
        table: "guest".into(),
        name: "ix_bad".into(),
        columns: vec!["last_name".into()],
        unique: false,
        nulls_not_distinct: false,
        concurrently: false,
        where_sql: None,
        method: IndexMethod::Gist,
        opclasses: vec![Some("ops; DROP TABLE guest".into())],
        include: vec![],
    });
    assert!(matches!(bad, Err(IrError::InvalidIndexOpclass { .. })));

    let checked_spec = format_create_index_sql_checked(&CreateIndexSqlSpec {
        unique: false,
        nulls_not_distinct: false,
        concurrently: true,
        only: false,
        name: "ix_guest_gist",
        schema: Some("dorm"),
        table: "guest",
        cols: &["last_name".into(), "note".into()],
        column_orders: &[IndexColumnOrder::Asc, IndexColumnOrder::Desc],
        where_sql: None,
        method: &IndexMethod::Gist,
        opclasses: &[Some("gist_trgm_ops".into()), None],
        include: &["email".into()],
        exprs: &[],
        storage_params: &[],
    })?;
    assert_eq!(
        checked_spec,
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_guest_gist\n  ON dorm.guest USING gist (last_name gist_trgm_ops, note DESC) INCLUDE (email)"
    );
    Ok(())
}

#[test]
fn partitioned_index_only_attach_and_partition_ident_limit() -> Result<(), pgdorm_ir::IrError> {
    use pgdorm_compiler::ddl::{format_create_index_sql_checked, CreateIndexSqlSpec};
    use pgdorm_compiler::ddl_ops::compile_ddl_checked;
    use pgdorm_ir::{IndexMethod, IrError};

    let only_sql = format_create_index_sql_checked(&CreateIndexSqlSpec {
        unique: false,
        nulls_not_distinct: false,
        concurrently: false,
        only: true,
        name: "ix_event_parent",
        schema: Some("dorm"),
        table: "event",
        cols: &["created_at".into()],
        column_orders: &[],
        where_sql: None,
        method: &IndexMethod::Btree,
        opclasses: &[],
        include: &[],
        exprs: &[],
        storage_params: &[],
    })?;
    assert_eq!(
        only_sql,
        "CREATE INDEX IF NOT EXISTS ix_event_parent\n  ON ONLY dorm.event (created_at)"
    );
    assert!(matches!(
        format_create_index_sql_checked(&CreateIndexSqlSpec {
            unique: false,
            nulls_not_distinct: false,
            concurrently: true,
            only: true,
            name: "ix_bad",
            schema: Some("dorm"),
            table: "event",
            cols: &["created_at".into()],
            column_orders: &[],
            where_sql: None,
            method: &IndexMethod::Btree,
            opclasses: &[],
            include: &[],
            exprs: &[],
            storage_params: &[],
        }),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let attach_sql = compile_ddl_checked(&DdlStmt::AttachIndexPartition {
        schema: "dorm".into(),
        parent_index: "ix_event_parent".into(),
        child_schema: "dorm".into(),
        child_index: "ix_event_2026_01".into(),
    })?;
    assert_eq!(
        attach_sql,
        "ALTER INDEX dorm.ix_event_parent\n  ATTACH PARTITION dorm.ix_event_2026_01"
    );

    let long_part = "p".repeat(64);
    assert!(matches!(
        compile_ddl_checked(&DdlStmt::CreatePartition {
            schema: Some("dorm".into()),
            parent: "event".into(),
            name: long_part,
            for_values: Some("FROM ('2026-01-01') TO ('2026-02-01')".into()),
            is_default: false,
            if_not_exists: true,
        }),
        Err(IrError::IdentifierTooLong { bytes: 64, .. })
    ));
    let ok_part = compile_ddl_checked(&DdlStmt::CreatePartition {
        schema: Some("dorm".into()),
        parent: "event".into(),
        name: "event_2026_01".into(),
        for_values: Some("FROM ('2026-01-01') TO ('2026-02-01')".into()),
        is_default: false,
        if_not_exists: true,
    })?;
    assert!(ok_part.contains("CREATE TABLE IF NOT EXISTS dorm.event_2026_01"));
    Ok(())
}
