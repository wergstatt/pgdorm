//! Shared DDL test builders and snapshot macro preserving `ddl_golden__*` snapshot names.

use pgdorm_compiler::{compile_ddl, DdlColumn, DdlStmt};

pub(crate) fn col(name: &str, pg_type: &str) -> DdlColumn {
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

macro_rules! assert_ddl_snapshot {
    ($name:expr, $value:expr $(,)?) => {
        insta::with_settings!({
            snapshot_path => "../snapshots",
            prepend_module_to_snapshot => false,
        }, {
            insta::assert_snapshot!(format!("ddl_golden__{}", $name), $value);
        });
    };
}

pub(crate) fn assert_partition_ddl_cases() {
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
}
