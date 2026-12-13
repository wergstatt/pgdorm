#![allow(clippy::cognitive_complexity, clippy::too_many_lines)]

use pgdorm_compiler::{
    compile_create_extension, compile_ddl, DdlColumn, DdlFk, DdlStmt, GrantScope,
};

fn col(name: &str, pg_type: &str) -> DdlColumn {
    DdlColumn {
        name: name.into(),
        pg_type: pg_type.into(),
        nullable: false,
        identity: false,
        default_sql: None,
        generated_expr: None,
        generated_stored: false,
    }
}

#[test]
fn golden_ddl_all_variants_canonical_pg18_sql() {
    assert_eq!(
        compile_ddl(&DdlStmt::CreateSchema {
            schema: "dorm".into(),
            if_not_exists: true,
        }),
        "CREATE SCHEMA IF NOT EXISTS dorm"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropSchema {
            schema: "dorm".into(),
            if_exists: true,
            cascade: true,
        }),
        "DROP SCHEMA IF EXISTS dorm CASCADE"
    );

    let mut id_col = col("room_id", "bigint");
    id_col.identity = true;
    let mut gen_col = col("label", "text");
    gen_col.generated_expr = Some("number || '-rm'".into());
    gen_col.generated_stored = false;
    let fk = DdlFk {
        name: "room_dormitory_id_fkey".into(),
        columns: vec!["dormitory_id".into()],
        ref_schema: Some("dorm".into()),
        ref_table: "dormitory".into(),
        ref_columns: vec!["dormitory_id".into()],
        on_delete: Some(pgdorm_ir::ReferentialAction::Cascade),
        deferrable: false,
        initially_deferred: false,
        enforced: true,
    };

    let ct = compile_ddl(&DdlStmt::CreateTable {
        schema: "dorm".into(),
        name: "room".into(),
        columns: vec![id_col, col("dormitory_id", "bigint"), gen_col],
        pk_columns: vec!["room_id".into()],
        uniques: vec![("uq_room".into(), vec!["dormitory_id".into()], false)],
        temporals: vec![(
            "room_span_pk".into(),
            vec!["room_id".into()],
            "stay".into(),
            true,
        )],
        fks: vec![fk.clone()],
        checks: vec![("chk_pos".into(), "room_id > 0".into(), true)],
        partition_by: Some(pgdorm_ir::PartitionSpec {
            strategy: pgdorm_ir::PartitionStrategy::Range,
            columns: vec!["room_id".into()],
        }),
    });
    insta::assert_snapshot!("create_table_pg18_full", ct);

    insta::assert_snapshot!(
        "create_temp_scratch",
        compile_ddl(&DdlStmt::CreateTempScratch {
            name: "stage_feed".into(),
            columns: vec![col("code", "text")],
            checks: vec![("chk_c".into(), "code <> ''".into())],
        })
    );

    assert_eq!(
        compile_ddl(&DdlStmt::CreatePartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            name: "door_event_default".into(),
            for_values: None,
            is_default: true,
        }),
        "CREATE TABLE IF NOT EXISTS dorm.door_event_default PARTITION OF dorm.door_event DEFAULT"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::CreatePartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            name: "door_event_2026_05".into(),
            for_values: Some("FROM ('2026-05-01') TO ('2026-06-01')".into()),
            is_default: false,
        }),
        "CREATE TABLE IF NOT EXISTS dorm.door_event_2026_05 PARTITION OF dorm.door_event FOR VALUES FROM ('2026-05-01') TO ('2026-06-01')"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AttachPartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            partition_schema: None,
            partition: "door_event_2026_05".into(),
            for_values: Some("FROM ('2026-05-01') TO ('2026-06-01')".into()),
            is_default: false,
        }),
        "ALTER TABLE dorm.door_event ATTACH PARTITION dorm.door_event_2026_05 FOR VALUES FROM ('2026-05-01') TO ('2026-06-01')"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AttachPartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            partition_schema: Some("archive".into()),
            partition: "door_event_default".into(),
            for_values: None,
            is_default: true,
        }),
        "ALTER TABLE dorm.door_event ATTACH PARTITION archive.door_event_default DEFAULT"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DetachPartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            partition_schema: None,
            partition: "door_event_2026_05".into(),
            concurrently: false,
            finalize: false,
        }),
        "ALTER TABLE dorm.door_event DETACH PARTITION dorm.door_event_2026_05"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DetachPartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            partition_schema: None,
            partition: "door_event_2026_05".into(),
            concurrently: true,
            finalize: false,
        }),
        "ALTER TABLE dorm.door_event DETACH PARTITION dorm.door_event_2026_05 CONCURRENTLY"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DetachPartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            partition_schema: Some("archive".into()),
            partition: "door_event_2026_05".into(),
            concurrently: false,
            finalize: true,
        }),
        "ALTER TABLE dorm.door_event DETACH PARTITION archive.door_event_2026_05 FINALIZE"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropTable {
            schema: Some("dorm".into()),
            table: "old_tbl".into(),
            cascade: true,
        }),
        "DROP TABLE IF EXISTS dorm.old_tbl CASCADE"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropTable {
            schema: None,
            table: "old_tbl".into(),
            cascade: false,
        }),
        "DROP TABLE IF EXISTS old_tbl"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RenameTable {
            schema: "dorm".into(),
            old_name: "a".into(),
            new_name: "b".into(),
        }),
        "ALTER TABLE dorm.a\n  RENAME TO b"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddColumn {
            schema: "dorm".into(),
            table: "guest".into(),
            column: col("nick", "text"),
        }),
        "ALTER TABLE dorm.guest\n  ADD COLUMN nick TEXT NOT NULL"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropColumn {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "nick".into(),
        }),
        "ALTER TABLE dorm.guest\n  DROP COLUMN IF EXISTS nick"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RenameColumn {
            schema: "dorm".into(),
            table: "guest".into(),
            old_name: "a".into(),
            new_name: "b".into(),
        }),
        "ALTER TABLE dorm.guest\n  RENAME COLUMN a TO b"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AlterColumnType {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "age".into(),
            new_type: "bigint".into(),
            using_sql: Some("age::bigint".into()),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN age TYPE BIGINT USING age::bigint"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AlterColumnExpression {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "full_name".into(),
            expr_sql: "first_name || ' ' || last_name".into(),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN full_name SET EXPRESSION AS (first_name || ' ' || last_name)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddColumnIdentity {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "guest_id".into(),
            options: None,
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN guest_id ADD GENERATED BY DEFAULT AS IDENTITY"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddColumnIdentity {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "guest_id".into(),
            options: Some(pgdorm_compiler::IdentitySeqOptions {
                start_with: Some(42),
                increment_by: Some(5),
                min_value: Some(1),
                max_value: Some(9999),
                cache: Some(10),
                cycle: Some(true),
            }),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN guest_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 42 INCREMENT BY 5 MINVALUE 1 MAXVALUE 9999 CACHE 10 CYCLE)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropColumnIdentity {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "guest_id".into(),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN guest_id DROP IDENTITY IF EXISTS"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddTemporalConstraint {
            schema: "dorm".into(),
            table: "rate".into(),
            name: "rate_uq".into(),
            columns: vec!["dormitory_id".into()],
            range_column: "valid_during".into(),
            is_primary_key: false,
        }),
        "ALTER TABLE dorm.rate\n  ADD CONSTRAINT rate_uq UNIQUE (dormitory_id, valid_during WITHOUT OVERLAPS)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::SetColumnDefault {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "points".into(),
            default_sql: "0".into(),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN points SET DEFAULT 0"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropColumnDefault {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "points".into(),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN points DROP DEFAULT"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddNotNullNotValid {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "phone".into(),
            constraint_name: "guest_phone_not_null".into(),
        }),
        "ALTER TABLE dorm.guest\n  ADD CONSTRAINT guest_phone_not_null NOT NULL phone NOT VALID"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::SetNotNull {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "phone".into(),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN phone SET NOT NULL"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropNotNull {
            schema: "dorm".into(),
            table: "guest".into(),
            column: "phone".into(),
        }),
        "ALTER TABLE dorm.guest\n  ALTER COLUMN phone DROP NOT NULL"
    );
    insta::assert_snapshot!(
        "add_fk_not_valid",
        compile_ddl(&DdlStmt::AddForeignKey {
            schema: "dorm".into(),
            table: "room".into(),
            fk: fk.clone(),
            not_valid: true,
            enforced: true,
        })
    );
    insta::assert_snapshot!(
        "add_fk_deferrable_deferred_not_valid",
        compile_ddl(&DdlStmt::AddForeignKey {
            schema: "dorm".into(),
            table: "room".into(),
            fk: DdlFk {
                deferrable: true,
                initially_deferred: true,
                ..fk.clone()
            },
            not_valid: true,
            enforced: true,
        })
    );
    insta::assert_snapshot!(
        "add_fk_deferrable_immediate",
        compile_ddl(&DdlStmt::AddForeignKey {
            schema: "dorm".into(),
            table: "room".into(),
            fk: DdlFk {
                deferrable: true,
                initially_deferred: false,
                ..fk.clone()
            },
            not_valid: false,
            enforced: true,
        })
    );
    insta::assert_snapshot!(
        "add_fk_not_enforced",
        compile_ddl(&DdlStmt::AddForeignKey {
            schema: "dorm".into(),
            table: "room".into(),
            fk: DdlFk {
                enforced: false,
                ..fk
            },
            not_valid: false,
            enforced: false,
        })
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddCheck {
            schema: "dorm".into(),
            table: "room".into(),
            name: "chk_wt".into(),
            expr_sql: "max_weight_kg >= 500".into(),
            not_valid: true,
            enforced: true,
        }),
        "ALTER TABLE dorm.room\n  ADD CONSTRAINT chk_wt CHECK (max_weight_kg >= 500) NOT VALID"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddCheck {
            schema: "dorm".into(),
            table: "room".into(),
            name: "chk_wt".into(),
            expr_sql: "max_weight_kg >= 500".into(),
            not_valid: false,
            enforced: false,
        }),
        "ALTER TABLE dorm.room\n  ADD CONSTRAINT chk_wt CHECK (max_weight_kg >= 500) NOT ENFORCED"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AlterConstraintEnforced {
            schema: "dorm".into(),
            table: "room".into(),
            name: "chk_wt".into(),
            enforced: true,
        }),
        "ALTER TABLE dorm.room\n  ALTER CONSTRAINT chk_wt ENFORCED"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AlterConstraintEnforced {
            schema: "dorm".into(),
            table: "room".into(),
            name: "chk_wt".into(),
            enforced: false,
        }),
        "ALTER TABLE dorm.room\n  ALTER CONSTRAINT chk_wt NOT ENFORCED"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddUnique {
            schema: "dorm".into(),
            table: "room".into(),
            name: "uq_num".into(),
            columns: vec!["dormitory_id".into(), "number".into()],
            nulls_not_distinct: false,
        }),
        "ALTER TABLE dorm.room\n  ADD CONSTRAINT uq_num UNIQUE (dormitory_id, number)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddUnique {
            schema: "dorm".into(),
            table: "room".into(),
            name: "uq_ext".into(),
            columns: vec!["external_code".into()],
            nulls_not_distinct: true,
        }),
        "ALTER TABLE dorm.room\n  ADD CONSTRAINT uq_ext UNIQUE NULLS NOT DISTINCT (external_code)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AddUniqueUsingIndex {
            schema: "dorm".into(),
            table: "room".into(),
            name: "uq_num".into(),
            index_name: "uq_num".into(),
        }),
        "ALTER TABLE dorm.room\n  ADD CONSTRAINT uq_num UNIQUE USING INDEX uq_num"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropConstraint {
            schema: "dorm".into(),
            table: "room".into(),
            name: "uq_num".into(),
        }),
        "ALTER TABLE dorm.room\n  DROP CONSTRAINT IF EXISTS uq_num"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::ValidateConstraint {
            schema: "dorm".into(),
            table: "room".into(),
            name: "chk_wt".into(),
        }),
        "ALTER TABLE dorm.room\n  VALIDATE CONSTRAINT chk_wt"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::CreateIndex {
            schema: "dorm".into(),
            table: "room".into(),
            name: "idx_avail".into(),
            columns: vec!["dormitory_id".into(), "category".into()],
            unique: false,
            nulls_not_distinct: false,
            concurrently: true,
            where_sql: Some("out_of_service IS FALSE".into()),
        }),
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_avail\n  ON dorm.room (dormitory_id, category)\n  WHERE out_of_service IS FALSE"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::CreateIndex {
            schema: "dorm".into(),
            table: "room".into(),
            name: "idx_ext_nnd".into(),
            columns: vec!["external_code".into()],
            unique: true,
            nulls_not_distinct: true,
            concurrently: true,
            where_sql: None,
        }),
        "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_ext_nnd\n  ON dorm.room (external_code) NULLS NOT DISTINCT"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::DropIndex {
            schema: "dorm".into(),
            name: "idx_avail".into(),
            concurrently: true,
        }),
        "DROP INDEX CONCURRENTLY IF EXISTS dorm.idx_avail"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::AnalyzeTable {
            schema: "dorm".into(),
            table: "room".into(),
        }),
        "ANALYZE dorm.room"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "room".into(),
            using_index: None,
            concurrently: false,
            analyze: false,
        }),
        "REPACK dorm.room"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "room".into(),
            using_index: None,
            concurrently: false,
            analyze: true,
        }),
        "REPACK (ANALYZE) dorm.room"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "room".into(),
            using_index: None,
            concurrently: true,
            analyze: false,
        }),
        "REPACK (CONCURRENTLY) dorm.room"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::RepackTable {
            schema: "dorm".into(),
            table: "room".into(),
            using_index: Some("ix_room_code".into()),
            concurrently: true,
            analyze: true,
        }),
        "REPACK (CONCURRENTLY, ANALYZE) dorm.room USING INDEX ix_room_code"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::EnableRls {
            schema: "dorm".into(),
            table: "booking".into(),
            force: true,
        }),
        "ALTER TABLE dorm.booking\n  FORCE ROW LEVEL SECURITY"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::CreatePolicy {
            spec: pgdorm_compiler::CreatePolicySpec {
                schema: "dorm".into(),
                table: "booking".into(),
                name: "tenant_iso".into(),
                using_sql: Some("dormitory_id = 1".into()),
                with_check_sql: Some("dormitory_id = 1".into()),
                cmd: "ALL".into(),
                permissive: true,
                roles: vec!["PUBLIC".into()],
            },
        }),
        "CREATE POLICY tenant_iso ON dorm.booking USING (dormitory_id = 1) WITH CHECK (dormitory_id = 1)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::CreatePolicy {
            spec: pgdorm_compiler::CreatePolicySpec {
                schema: "dorm".into(),
                table: "booking".into(),
                name: "restrict_ins".into(),
                using_sql: None,
                with_check_sql: Some("dormitory_id > 0".into()),
                cmd: "INSERT".into(),
                permissive: false,
                roles: vec!["app_writer".into(), "PUBLIC".into()],
            },
        }),
        "CREATE POLICY restrict_ins ON dorm.booking AS RESTRICTIVE FOR INSERT TO app_writer, PUBLIC WITH CHECK (dormitory_id > 0)"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::GrantSchema {
            schema: "dorm".into(),
            role: "app".into(),
            scope: GrantScope::SchemaUsage,
        }),
        "GRANT USAGE ON SCHEMA dorm TO app"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::GrantSchema {
            schema: "dorm".into(),
            role: "app".into(),
            scope: GrantScope::AllTables,
        }),
        "GRANT ALL ON ALL TABLES IN SCHEMA dorm TO app"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::GrantSchema {
            schema: "dorm".into(),
            role: "app".into(),
            scope: GrantScope::AllSequences,
        }),
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA dorm TO app"
    );
    assert_eq!(compile_ddl(&DdlStmt::DeallocateAll), "DEALLOCATE ALL");
}
#[test]
fn emits_create_table_and_auto_fk_index() {
    use pgdorm_compiler::compile_create_table;
    use pgdorm_ir::{
        auto_fk_ident, auto_ix_ident, auto_pk_ident, ColumnDef, ForeignKeyDef, PgType,
        ReferentialAction, TableDef,
    };

    fn tcol(name: &str, pg_type: PgType, pk: bool, identity: bool) -> ColumnDef {
        ColumnDef {
            name: name.into(),
            pg_type,
            nullable: false,
            primary_key: pk,
            unique: false,
            nulls_not_distinct: false,
            identity,
            is_discriminator: false,
            default_sql: None,
            generated: None,
        }
    }

    let post = TableDef {
        schema: None,
        name: "posts".into(),
        columns: vec![
            tcol("id", PgType::Int8, true, true),
            tcol("author_id", PgType::Int8, false, false),
            tcol("title", PgType::Text, false, false),
        ],
        foreign_keys: vec![ForeignKeyDef {
            name: None,
            columns: vec!["author_id".into()],
            ref_schema: None,
            ref_table: "users".into(),
            ref_columns: vec!["id".into()],
            on_delete: Some(ReferentialAction::Cascade),
            auto_index: true,
            deferrable: false,
            initially_deferred: false,
            enforced: true,
        }],
        unique_constraints: vec![],
        pk_order: vec![],
        indexes: vec![],
        temporal_constraints: vec![],
        checks: vec![],
        partition_by: None,
        temp_mode: None,
        unlogged: false,
    };

    let stmts = compile_create_table(&post, Some("t_test"));
    let pk_name = auto_pk_ident("posts", &["id"]);
    let fk_name = auto_fk_ident("posts", &["author_id"], "users", &["id"]);
    let ix_name = auto_ix_ident("posts", &["author_id"], &[], false, None, None, None);
    assert_eq!(stmts.len(), 2);
    assert_eq!(
        stmts[0],
        format!(
            "CREATE TABLE IF NOT EXISTS t_test.posts (\n  id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,\n  author_id BIGINT NOT NULL,\n  title TEXT NOT NULL,\n\n  CONSTRAINT {pk_name} PRIMARY KEY (id),\n  CONSTRAINT {fk_name} FOREIGN KEY (author_id)\n    REFERENCES t_test.users (id) ON DELETE CASCADE\n)"
        )
    );
    assert_eq!(
        stmts[1],
        format!("CREATE INDEX IF NOT EXISTS {ix_name}\n  ON t_test.posts (author_id)")
    );
}

#[test]
fn golden_create_extension_is_idempotent_and_schema_pinned() {
    assert_eq!(
        compile_create_extension("btree_gist", "public"),
        "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    );
}

#[test]
fn golden_rollback_security_ddl_ops() {
    insta::assert_snapshot!(
        "disable_rls_disable",
        compile_ddl(&DdlStmt::DisableRls {
            schema: "dorm".into(),
            table: "booking".into(),
            no_force: false,
        })
    );
    insta::assert_snapshot!(
        "disable_rls_no_force",
        compile_ddl(&DdlStmt::DisableRls {
            schema: "dorm".into(),
            table: "booking".into(),
            no_force: true,
        })
    );
    insta::assert_snapshot!(
        "drop_policy_if_exists",
        compile_ddl(&DdlStmt::DropPolicy {
            schema: "dorm".into(),
            table: "booking".into(),
            name: "tenant_iso".into(),
            if_exists: true,
        })
    );
    insta::assert_snapshot!(
        "drop_policy_strict",
        compile_ddl(&DdlStmt::DropPolicy {
            schema: "dorm".into(),
            table: "booking".into(),
            name: "tenant_iso".into(),
            if_exists: false,
        })
    );
    insta::assert_snapshot!(
        "revoke_schema_usage",
        compile_ddl(&DdlStmt::RevokeSchema {
            schema: "dorm".into(),
            role: "app".into(),
            scope: GrantScope::SchemaUsage,
        })
    );
    insta::assert_snapshot!(
        "revoke_schema_all_tables",
        compile_ddl(&DdlStmt::RevokeSchema {
            schema: "dorm".into(),
            role: "app".into(),
            scope: GrantScope::AllTables,
        })
    );
    insta::assert_snapshot!(
        "revoke_schema_all_sequences",
        compile_ddl(&DdlStmt::RevokeSchema {
            schema: "dorm".into(),
            role: "app".into(),
            scope: GrantScope::AllSequences,
        })
    );
}
