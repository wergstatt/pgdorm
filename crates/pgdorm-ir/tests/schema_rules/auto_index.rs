use pgdorm_ir::{
    auto_ix_ident, ColumnDef, ForeignKeyDef, IndexDef, IndexMethod, PgType, RangeSubType,
    ReferentialAction, TableDef, TemporalConstraint, UniqueConstraint,
};

use crate::{test_col, test_fk};

fn test_table(
    schema: Option<&str>,
    name: &str,
    columns: Vec<ColumnDef>,
    foreign_keys: Vec<ForeignKeyDef>,
) -> TableDef {
    TableDef {
        schema: schema.map(str::to_owned),
        name: name.to_owned(),
        columns,
        pk_order: Vec::new(),
        foreign_keys,
        unique_constraints: Vec::new(),
        indexes: Vec::new(),
        temporal_constraints: Vec::new(),
        excludes: Vec::new(),
        checks: Vec::new(),
        partition_by: None,
        external_partition: false,
        temp_mode: None,
        unlogged: false,
        comment: None,
    }
}

fn test_index(name: &str, cols: &[&str], method: IndexMethod, where_sql: Option<&str>) -> IndexDef {
    IndexDef {
        name: name.to_owned(),
        columns: cols.iter().map(|c| (*c).to_owned()).collect(),
        column_orders: Vec::new(),
        unique: false,
        nulls_not_distinct: false,
        where_sql: where_sql.map(str::to_owned),
        method,
        opclasses: Vec::new(),
        include: Vec::new(),
        exprs: Vec::new(),
        storage_params: Vec::new(),
    }
}

#[test]
fn auto_index_fk_skips_pk_leftmost_prefix_and_indexes_others() {
    let table = test_table(
        None,
        "project_membership",
        vec![
            test_col("tenant_id", PgType::Uuid, true, false),
            test_col("user_id", PgType::Uuid, true, false),
            test_col("project_id", PgType::Uuid, true, false),
            test_col("role_id", PgType::Uuid, true, false),
        ],
        vec![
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
    );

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
    let mut table = test_table(
        None,
        "project_membership",
        vec![
            test_col("project_membership_id", PgType::Int8, true, true),
            test_col("tenant_id", PgType::Int8, false, false),
            test_col("member_id", PgType::Int8, false, false),
            test_col("project_id", PgType::Int8, false, false),
        ],
        vec![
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
    );
    table.unique_constraints.push(UniqueConstraint {
        name: None,
        columns: vec!["tenant_id".into(), "member_id".into(), "project_id".into()],
        nulls_not_distinct: false,
    });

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
fn resolved_indexes_handles_pk_order_nullable_fk_and_disabled_auto_index() {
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

    let mut table = test_table(
        Some("core"),
        "item",
        vec![
            test_col("item_id", PgType::Int8, true, true),
            nullable_col,
            unique_col,
            test_col("explicit_id", PgType::Int8, false, false),
            test_col("other_id", PgType::Int8, false, false),
        ],
        vec![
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
    );
    table.pk_order = vec!["item_id".into()];
    table.indexes = vec![test_index(
        "ix_item_explicit",
        &["explicit_id"],
        IndexMethod::Btree,
        None,
    )];

    assert_eq!(table.primary_key_columns(), vec!["item_id"]);
    let indexes = table.resolved_indexes();
    assert_eq!(indexes.len(), 2);
    let Some(auto_parent) = indexes.iter().find(|ix| ix.columns == ["parent_id"]) else {
        panic!("expected partial auto FK index for nullable parent_id");
    };
    assert_eq!(
        auto_parent.where_sql.as_deref(),
        Some("parent_id IS NOT NULL")
    );
}

#[test]
fn partial_non_btree_and_expression_indexes_do_not_suppress_auto_fk_indexes() {
    let mut nullable_col = test_col("parent_id", PgType::Int8, false, false);
    nullable_col.nullable = true;
    let mut table = test_table(
        Some("core"),
        "item",
        vec![
            test_col("item_id", PgType::Int8, true, true),
            nullable_col,
            test_col("partial_id", PgType::Int8, false, false),
            test_col("hash_id", PgType::Int8, false, false),
            test_col("email", PgType::Text, false, false),
        ],
        vec![
            test_fk(
                &["partial_id"],
                "part",
                &["part_id"],
                ReferentialAction::Cascade,
            ),
            test_fk(
                &["hash_id"],
                "hash_ref",
                &["hash_id"],
                ReferentialAction::Cascade,
            ),
            test_fk(
                &["email"],
                "account",
                &["email"],
                ReferentialAction::Cascade,
            ),
        ],
    );
    let mut expr_idx = test_index("ix_item_lower_email", &["email"], IndexMethod::Btree, None);
    expr_idx.exprs = vec![Some("lower(email)".into())];
    table.indexes = vec![
        test_index(
            "ix_item_partial",
            &["partial_id"],
            IndexMethod::Btree,
            Some("partial_id > 0"),
        ),
        test_index("ix_item_hash", &["hash_id"], IndexMethod::Hash, None),
        expr_idx,
    ];

    let indexes = table.resolved_indexes();
    // 3 explicit + 3 full auto-FK (non-nullable FKs must NOT inherit parent_id's nullability)
    assert_eq!(indexes.len(), 6);
    for col_name in ["partial_id", "hash_id", "email"] {
        let auto_ix = indexes
            .iter()
            .find(|ix| {
                ix.columns == [col_name]
                    && ix.where_sql.is_none()
                    && ix.method == IndexMethod::Btree
                    && ix.exprs.is_empty()
            })
            .unwrap_or_else(|| panic!("expected full auto B-tree FK index for {col_name}"));
        assert!(auto_ix.name.starts_with("ix__item__"));
    }

    // Mixed (partial_id, lower(email)) covers plain prefix ["partial_id"] only, not ["email"].
    let mut mixed_idx = test_index(
        "ix_item_mixed",
        &["partial_id", "email"],
        IndexMethod::Btree,
        None,
    );
    mixed_idx.exprs = vec![None, Some("lower(email)".into())];
    table.indexes = vec![mixed_idx];
    let resolved_mixed = table.resolved_indexes();
    assert!(!resolved_mixed
        .iter()
        .any(|ix| ix.columns == ["partial_id"] && ix.name.starts_with("ix__item__")));
    assert!(resolved_mixed
        .iter()
        .any(|ix| ix.columns == ["email"] && ix.exprs.is_empty()));
}

#[test]
fn period_fk_auto_generates_gist_index_and_deduplicates_against_temporal_and_gist_indexes() {
    let mut period_fk = test_fk(
        &["room_id", "during"],
        "room_slot",
        &["room_id", "during"],
        ReferentialAction::NoAction,
    );
    period_fk.period = true;

    // B-tree PK does NOT satisfy a temporal PERIOD FK: auto-generates GiST index.
    let base_table = test_table(
        Some("dorm"),
        "stay",
        vec![
            test_col("room_id", PgType::Int8, true, false),
            test_col("during", PgType::Range(RangeSubType::Date), true, false),
        ],
        vec![period_fk.clone(), period_fk],
    );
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

    let mut with_gist_idx = base_table.clone();
    with_gist_idx.indexes.push(test_index(
        "ix_stay_room_during_gist",
        &["room_id", "during"],
        IndexMethod::Gist,
        None,
    ));
    assert_eq!(with_gist_idx.resolved_indexes().len(), 1);
    assert_eq!(
        with_gist_idx.resolved_indexes()[0].name,
        "ix_stay_room_during_gist"
    );

    let mut with_partial_gist = base_table;
    with_partial_gist.indexes.push(test_index(
        "ix_stay_partial_gist",
        &["room_id", "during"],
        IndexMethod::Gist,
        Some("room_id > 0"),
    ));
    assert_eq!(with_partial_gist.resolved_indexes().len(), 2);
}
