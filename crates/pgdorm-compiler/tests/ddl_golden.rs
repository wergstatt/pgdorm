#![allow(clippy::cognitive_complexity, clippy::too_many_lines)]

use pgdorm_compiler::{compile_create_extension, compile_ddl, DdlColumn, DdlFk, DdlStmt};

fn col(name: &str, pg_type: &str) -> DdlColumn {
    DdlColumn {
        name: name.into(),
        pg_type: pg_type.into(),
        nullable: false,
        identity: false,
        default_sql: None,
        generated_expr: None,
        generated_stored: false,
        collation: None,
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
        period: false,
    };

    let ct = compile_ddl(&DdlStmt::CreateTable {
        schema: "dorm".into(),
        name: "room".into(),
        columns: vec![id_col, col("dormitory_id", "bigint"), gen_col],
        primary_key_name: None,
        pk_columns: vec!["room_id".into()],
        uniques: vec![("uq_room".into(), vec!["dormitory_id".into()], false)],
        temporals: vec![(
            "room_span_pk".into(),
            vec!["room_id".into()],
            "stay".into(),
            true,
        )],
        excludes: vec![],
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
            if_not_exists: true,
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
            if_not_exists: true,
        }),
        "CREATE TABLE IF NOT EXISTS dorm.door_event_2026_05 PARTITION OF dorm.door_event FOR VALUES FROM ('2026-05-01') TO ('2026-06-01')"
    );
    assert_eq!(
        compile_ddl(&DdlStmt::CreatePartition {
            schema: Some("dorm".into()),
            parent: "door_event".into(),
            name: "door_event_2026_06".into(),
            for_values: Some("FROM ('2026-06-01') TO ('2026-07-01')".into()),
            is_default: false,
            if_not_exists: false,
        }),
        "CREATE TABLE dorm.door_event_2026_06 PARTITION OF dorm.door_event FOR VALUES FROM ('2026-06-01') TO ('2026-07-01')"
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
            method: pgdorm_ir::IndexMethod::Btree,
            opclasses: vec![],
            include: vec![],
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
            method: pgdorm_ir::IndexMethod::Btree,
            opclasses: vec![],
            include: vec![],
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
            collation: None,
            comment: None,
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
            period: false,
        }],
        unique_constraints: vec![],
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

    let stmts = compile_create_table(&post, Some("t_test"));
    let pk_name = auto_pk_ident("posts", &["id"]);
    let fk_name = auto_fk_ident("posts", &["author_id"], "users", &["id"]);
    let ix_name = auto_ix_ident("posts", &["author_id"], &[], false, None, None, None);
    assert!(pk_name.starts_with("pk__posts__"));
    assert!(fk_name.starts_with("fk__posts__author_id__users__"));
    assert!(ix_name.starts_with("ix__posts__author_id__"));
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
}

#[test]
fn golden_rbac_role_and_privilege_ddl_variants() {
    use pgdorm_compiler::{compile_ddl_checked, compile_rbac_ddl};

    let cases: &[(&str, DdlStmt)] = &[
        (
            "rbac_create_role",
            DdlStmt::CreateRole {
                name: "app_reader".into(),
            },
        ),
        (
            "rbac_create_role_quoted",
            DdlStmt::CreateRole {
                name: "user".into(),
            },
        ),
        (
            "rbac_grant_role",
            DdlStmt::GrantRole {
                role: "app_reader".into(),
                grantee: "app_writer".into(),
            },
        ),
        (
            "rbac_revoke_role",
            DdlStmt::RevokeRole {
                role: "app_reader".into(),
                grantee: "app_writer".into(),
            },
        ),
        (
            "rbac_grant_schema",
            DdlStmt::GrantSchema {
                schema: "core".into(),
                role: "app_reader".into(),
                privileges: vec!["usage".into(), "CREATE".into(), "USAGE".into()],
            },
        ),
        (
            "rbac_revoke_schema_public",
            DdlStmt::RevokeSchema {
                schema: "public".into(),
                role: "PUBLIC".into(),
                privileges: vec!["CREATE".into()],
            },
        ),
        (
            "rbac_grant_table",
            DdlStmt::GrantTable {
                schema: "core".into(),
                table: "room".into(),
                role: "app_writer".into(),
                privileges: vec!["SELECT".into(), "INSERT".into(), "UPDATE".into()],
            },
        ),
        (
            "rbac_revoke_table",
            DdlStmt::RevokeTable {
                schema: "core".into(),
                table: "order".into(),
                role: "PUBLIC".into(),
                privileges: vec!["ALL".into()],
            },
        ),
        (
            "rbac_grant_schema_sequences",
            DdlStmt::GrantSchemaSequences {
                schema: "core".into(),
                role: "app_writer".into(),
                privileges: vec!["USAGE".into(), "SELECT".into()],
            },
        ),
        (
            "rbac_revoke_schema_sequences",
            DdlStmt::RevokeSchemaSequences {
                schema: "core".into(),
                role: "app_reader".into(),
                privileges: vec!["UPDATE".into()],
            },
        ),
        (
            "rbac_alter_default_privs_grant_tables",
            DdlStmt::AlterDefaultPrivileges {
                schema: "core".into(),
                role: "app_reader".into(),
                object_kind: "tables".into(),
                privileges: vec!["SELECT".into()],
                revoke: false,
            },
        ),
        (
            "rbac_alter_default_privs_revoke_sequences",
            DdlStmt::AlterDefaultPrivileges {
                schema: "core".into(),
                role: "app_writer".into(),
                object_kind: "SEQUENCES".into(),
                privileges: vec!["USAGE".into(), "SELECT".into()],
                revoke: true,
            },
        ),
    ];

    for (snap_name, stmt) in cases {
        let checked = match compile_rbac_ddl(stmt) {
            Ok(sql) => sql,
            Err(err) => panic!("unexpected RBAC DDL error for {snap_name}: {err}"),
        };
        assert_eq!(compile_ddl_checked(stmt), Ok(checked.clone()));
        assert_eq!(checked, compile_ddl(stmt));
        insta::assert_snapshot!(*snap_name, checked);
    }

    assert_eq!(
        compile_ddl_checked(&DdlStmt::DeallocateAll),
        Ok("DEALLOCATE ALL".to_owned())
    );
    assert!(compile_rbac_ddl(&DdlStmt::DeallocateAll).is_err());
}

#[test]
fn rbac_ddl_rejects_invalid_privileges_object_kinds_and_identifiers() {
    use pgdorm_compiler::compile_rbac_ddl;
    use pgdorm_ir::IrError;

    let bad_cases: &[DdlStmt] = &[
        DdlStmt::CreateRole { name: "".into() },
        DdlStmt::CreateRole {
            name: "bad\0role".into(),
        },
        DdlStmt::CreateRole {
            name: "PUBLIC".into(),
        },
        DdlStmt::GrantRole {
            role: "app_reader".into(),
            grantee: "PUBLIC".into(),
        },
        DdlStmt::RevokeRole {
            role: "  ".into(),
            grantee: "app_writer".into(),
        },
        DdlStmt::GrantSchema {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec![],
        },
        DdlStmt::GrantSchema {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec!["SELECT".into()],
        },
        DdlStmt::RevokeSchema {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec!["ALL".into()],
        },
        DdlStmt::GrantTable {
            schema: "core".into(),
            table: "room".into(),
            role: "app_reader".into(),
            privileges: vec![],
        },
        DdlStmt::GrantTable {
            schema: "core".into(),
            table: "room".into(),
            role: "app_reader".into(),
            privileges: vec!["CREATE".into()],
        },
        DdlStmt::RevokeTable {
            schema: "".into(),
            table: "room".into(),
            role: "app_reader".into(),
            privileges: vec!["SELECT".into()],
        },
        DdlStmt::GrantSchemaSequences {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec!["DELETE".into()],
        },
        DdlStmt::RevokeSchemaSequences {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec![],
        },
        DdlStmt::AlterDefaultPrivileges {
            schema: "core".into(),
            role: "app_reader".into(),
            object_kind: "FUNCTIONS".into(),
            privileges: vec!["EXECUTE".into()],
            revoke: false,
        },
        DdlStmt::AlterDefaultPrivileges {
            schema: "core".into(),
            role: "app_reader".into(),
            object_kind: "TABLES".into(),
            privileges: vec!["USAGE".into()],
            revoke: false,
        },
        DdlStmt::AlterDefaultPrivileges {
            schema: "core".into(),
            role: "app_reader".into(),
            object_kind: "SEQUENCES".into(),
            privileges: vec!["DELETE".into()],
            revoke: true,
        },
    ];

    for stmt in bad_cases {
        assert!(
            matches!(
                compile_rbac_ddl(stmt),
                Err(IrError::InvalidDdlExpression { .. })
            ),
            "expected IrError::InvalidDdlExpression for {stmt:?}"
        );
    }
}

#[test]
fn compiles_custom_index_storage_params_period_fks_excludes_and_external_partition(
) -> Result<(), Box<dyn std::error::Error>> {
    use pgdorm_compiler::compile_create_table;
    use pgdorm_ir::{
        ColumnDef, ExcludeConstraintDef, ForeignKeyDef, IndexDef, IndexMethod, PartitionSpec,
        PartitionStrategy, PgType, RangeSubType, ReferentialAction, StorageParam, TableDef,
    };

    let tcol = |name: &str, pg_type: PgType, pk: bool| ColumnDef {
        name: name.into(),
        pg_type,
        nullable: false,
        primary_key: pk,
        unique: false,
        nulls_not_distinct: false,
        identity: false,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: None,
    };

    let booking = TableDef {
        schema: Some("dorm".into()),
        name: "booking".into(),
        columns: vec![
            tcol("booking_id", PgType::Int8, true),
            tcol("room_id", PgType::Int8, false),
            tcol("during", PgType::Range(RangeSubType::Date), false),
            tcol("embedding", PgType::Custom("vector(1536)".into()), false),
            tcol("active", PgType::Bool, false),
        ],
        pk_order: vec![],
        foreign_keys: vec![ForeignKeyDef {
            name: Some("fk_booking_room_slot".into()),
            columns: vec!["room_id".into(), "during".into()],
            ref_schema: Some("dorm".into()),
            ref_table: "room_slot".into(),
            ref_columns: vec!["room_id".into(), "during".into()],
            on_delete: Some(ReferentialAction::Restrict),
            auto_index: true,
            deferrable: false,
            initially_deferred: false,
            enforced: true,
            period: true,
        }],
        unique_constraints: vec![],
        indexes: vec![IndexDef {
            name: "ix_booking_embedding_hnsw".into(),
            columns: vec!["embedding".into()],
            column_orders: vec![],
            unique: false,
            nulls_not_distinct: false,
            where_sql: Some("active IS TRUE".into()),
            method: IndexMethod::Custom("hnsw".into()),
            opclasses: vec![Some("vector_cosine_ops".into())],
            include: vec![],
            exprs: vec![],
            storage_params: vec![
                StorageParam::new("m", "16")?,
                StorageParam::new("ef_construction", "64")?,
            ],
        }],
        temporal_constraints: vec![],
        excludes: vec![ExcludeConstraintDef {
            name: "ex_booking_room_during".into(),
            using: IndexMethod::Gist,
            elements: vec![
                ("room_id".into(), "=".into()),
                ("during".into(), "&&".into()),
            ],
            where_sql: Some("active IS TRUE".into()),
        }],
        checks: vec![],
        partition_by: Some(PartitionSpec {
            strategy: PartitionStrategy::Range,
            columns: vec!["booking_id".into()],
        }),
        external_partition: true,
        temp_mode: None,
        unlogged: false,
        comment: None,
    };

    let stmts = compile_create_table(&booking, Some("dorm"));
    assert_eq!(stmts.len(), 3);
    assert!(!stmts[0].contains("PARTITION BY"));
    insta::assert_snapshot!(
        "create_table_period_fk_exclude_and_hnsw",
        stmts.join("\n\n")
    );
    Ok(())
}

#[test]
fn compiles_alter_table_add_period_fk_and_add_exclude() {
    use pgdorm_ir::{ExcludeConstraintDef, IndexMethod, ReferentialAction};

    let add_period_fk = compile_ddl(&DdlStmt::AddForeignKey {
        schema: "dorm".into(),
        table: "booking".into(),
        fk: DdlFk {
            name: "fk_booking_room_slot".into(),
            columns: vec!["room_id".into(), "during".into()],
            ref_schema: Some("dorm".into()),
            ref_table: "room_slot".into(),
            ref_columns: vec!["room_id".into(), "during".into()],
            on_delete: Some(ReferentialAction::Cascade),
            deferrable: false,
            initially_deferred: false,
            enforced: true,
            period: true,
        },
        not_valid: false,
        enforced: true,
    });
    insta::assert_snapshot!("alter_table_add_period_fk", add_period_fk);

    let add_exclude = compile_ddl(&DdlStmt::AddExclude {
        schema: "dorm".into(),
        table: "booking".into(),
        exclude: ExcludeConstraintDef {
            name: "ex_booking_room_during".into(),
            using: IndexMethod::Gist,
            elements: vec![
                ("room_id".into(), "=".into()),
                ("during".into(), "&&".into()),
            ],
            where_sql: Some("active IS TRUE".into()),
        },
    });
    insta::assert_snapshot!("alter_table_add_exclude", add_exclude);

    let single_period = compile_ddl(&DdlStmt::AddForeignKey {
        schema: "dorm".into(),
        table: "slot_event".into(),
        fk: DdlFk {
            name: "fk_slot_event_during".into(),
            columns: vec!["during".into()],
            ref_schema: Some("dorm".into()),
            ref_table: "slot".into(),
            ref_columns: vec!["during".into()],
            on_delete: None,
            deferrable: false,
            initially_deferred: false,
            enforced: true,
            period: true,
        },
        not_valid: false,
        enforced: true,
    });
    assert!(single_period.contains("FOREIGN KEY (PERIOD during)"));
    assert!(single_period.contains("REFERENCES dorm.slot (PERIOD during)"));
}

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
fn compiles_create_table_explicit_primary_key_name() {
    let ct = compile_ddl(&DdlStmt::CreateTable {
        schema: "dorm".into(),
        name: "guest".into(),
        columns: vec![col("guest_id", "bigint"), col("name", "text")],
        primary_key_name: Some("pk_guest_custom".into()),
        pk_columns: vec!["guest_id".into()],
        uniques: vec![],
        temporals: vec![],
        excludes: vec![],
        fks: vec![],
        checks: vec![],
        partition_by: None,
    });
    assert!(
        ct.contains("CONSTRAINT pk_guest_custom PRIMARY KEY (guest_id)"),
        "{ct}"
    );

    let ct_quoted = compile_ddl(&DdlStmt::CreateTable {
        schema: "dorm".into(),
        name: "guest".into(),
        columns: vec![col("guest_id", "bigint")],
        primary_key_name: Some("GuestPK".into()),
        pk_columns: vec!["guest_id".into()],
        uniques: vec![],
        temporals: vec![],
        excludes: vec![],
        fks: vec![],
        checks: vec![],
        partition_by: None,
    });
    assert!(
        ct_quoted.contains("CONSTRAINT \"GuestPK\" PRIMARY KEY (guest_id)"),
        "{ct_quoted}"
    );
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
