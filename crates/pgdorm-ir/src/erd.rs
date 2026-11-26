//! GitHub-ready Mermaid `erDiagram` generator directly from `pgdorm-ir` `TableDef`s.

use std::fmt::Write;

use crate::schema::TableDef;

/// Render a clean, compact Mermaid `erDiagram` for a set of `TableDef`s.
pub fn to_mermaid_erd(tables: &[TableDef]) -> String {
    let mut out = String::from("```mermaid\nerDiagram\n");

    for table in tables {
        let _ = writeln!(out, "    {} {{", table.name);
        for col in &table.columns {
            let mut tags: Vec<&str> = Vec::new();
            if col.primary_key {
                tags.push("PK");
            }
            if table
                .foreign_keys
                .iter()
                .any(|fk| fk.columns.iter().any(|c| c == &col.name))
            {
                tags.push("FK");
            }
            if col.unique && !col.primary_key {
                tags.push("UK");
            }
            // Mermaid erDiagram types cannot contain spaces/parens/brackets cleanly
            let mermaid_ty = sanitize_mermaid_type(&col.pg_type.sql_name());
            if tags.is_empty() {
                let _ = writeln!(out, "        {mermaid_ty} {}", col.name);
            } else {
                let _ = writeln!(out, "        {mermaid_ty} {} {}", col.name, tags.join(","));
            }
        }
        out.push_str("    }\n");
    }

    for table in tables {
        for fk in &table.foreign_keys {
            let nullable = fk.columns.iter().all(|c| {
                table
                    .columns
                    .iter()
                    .find(|col| &col.name == c)
                    .is_some_and(|col| col.nullable)
            });
            let parent_card = if nullable { "|o" } else { "||" };
            let label = fk.columns.join(", ");
            let _ = writeln!(
                out,
                "    {} {}--o{{ {} : \"{}\"",
                fk.ref_table, parent_card, table.name, label
            );
        }
    }

    out.push_str("```\n");
    out
}

fn sanitize_mermaid_type(sql_name: &str) -> String {
    sql_name
        .replace("DOUBLE PRECISION", "FLOAT8")
        .replace(", ", "_")
        .replace('(', "_")
        .replace(')', "")
        .replace("[]", "_ARRAY")
        .replace(' ', "_")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ColumnDef, ForeignKeyDef, PgType, ReferentialAction};

    #[test]
    fn generates_clean_mermaid_erd() {
        let users = TableDef {
            schema: None,
            name: "users".into(),
            columns: vec![
                ColumnDef {
                    name: "id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: true,
                    default_sql: None,
                },
                ColumnDef {
                    name: "email".into(),
                    pg_type: PgType::Text,
                    nullable: false,
                    primary_key: false,
                    unique: true,
                    identity: false,
                    default_sql: None,
                },
            ],
            foreign_keys: vec![],
            indexes: vec![],
        };
        let posts = TableDef {
            schema: None,
            name: "posts".into(),
            columns: vec![
                ColumnDef {
                    name: "id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: true,
                    default_sql: None,
                },
                ColumnDef {
                    name: "author_id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: false,
                    unique: false,
                    identity: false,
                    default_sql: None,
                },
            ],
            foreign_keys: vec![ForeignKeyDef {
                name: None,
                columns: vec!["author_id".into()],
                ref_schema: None,
                ref_table: "users".into(),
                ref_columns: vec!["id".into()],
                on_delete: Some(ReferentialAction::Cascade),
                auto_index: true,
            }],
            indexes: vec![],
        };

        let erd = to_mermaid_erd(&[users, posts]);
        assert!(erd.contains("erDiagram"));
        assert!(erd.contains("BIGINT id PK"));
        assert!(erd.contains("TEXT email UK"));
        assert!(erd.contains("BIGINT author_id FK"));
        assert!(erd.contains("users ||--o{ posts : \"author_id\""));
    }
}
