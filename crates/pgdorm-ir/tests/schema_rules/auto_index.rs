use pgdorm_ir::{
    auto_ix_ident, IndexDef, IndexMethod, PgType, ReferentialAction, TableDef, UniqueConstraint,
};

use crate::{test_col, test_fk};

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
