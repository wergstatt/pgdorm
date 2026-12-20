//! Multi-line DDL layout must never rewrite the bytes of string literals or quoted identifiers.

use pgdorm_compiler::{compile_ddl, DdlColumn, DdlStmt};

const NOTE: &str = "'Mind the\npeanut shelf'";

fn col(name: &str, default_sql: Option<&str>) -> DdlColumn {
    DdlColumn {
        name: name.into(),
        pg_type: "text".into(),
        nullable: false,
        identity: false,
        default_sql: default_sql.map(Into::into),
        generated_expr: None,
        generated_stored: false,
        collation: None,
    }
}

#[test]
fn create_table_check_keeps_multiline_literal() {
    let sql = compile_ddl(&DdlStmt::CreateTable {
        schema: "public".into(),
        name: "front_desk_note".into(),
        columns: vec![col("front_desk_note_id", None), col("message", None)],
        primary_key_name: None,
        pk_columns: vec!["front_desk_note_id".into()],
        uniques: vec![],
        temporals: vec![],
        excludes: vec![],
        fks: vec![],
        checks: vec![("ck_note".into(), format!("message <> {NOTE}"), true)],
        partition_by: None,
        unlogged: false,
    });
    assert!(sql.contains(NOTE), "{sql}");
}

#[test]
fn alter_table_actions_keep_multiline_literals() {
    let add_check = compile_ddl(&DdlStmt::AddCheck {
        schema: "public".into(),
        table: "front_desk_note".into(),
        name: "ck_note".into(),
        expr_sql: format!("message <> {NOTE}"),
        not_valid: false,
        enforced: true,
    });
    assert!(add_check.contains(NOTE), "{add_check}");

    let set_default = compile_ddl(&DdlStmt::SetColumnDefault {
        schema: "public".into(),
        table: "front_desk_note".into(),
        column: "message".into(),
        default_sql: NOTE.into(),
    });
    assert!(set_default.contains(NOTE), "{set_default}");

    let add_column = compile_ddl(&DdlStmt::AddColumn {
        schema: "public".into(),
        table: "front_desk_note".into(),
        column: col("footer", Some(NOTE)),
    });
    assert!(add_column.contains(NOTE), "{add_column}");
}

#[test]
fn quoted_identifiers_with_newlines_are_not_reindented() {
    let sql = compile_ddl(&DdlStmt::AddCheck {
        schema: "public".into(),
        table: "front_desk_note".into(),
        name: "ck_quoted".into(),
        expr_sql: "\"odd\ncol\" <> ''".into(),
        not_valid: false,
        enforced: true,
    });
    assert!(sql.contains("\"odd\ncol\""), "{sql}");
}
