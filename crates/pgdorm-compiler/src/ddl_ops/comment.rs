//! `COMMENT ON TABLE / COLUMN / SCHEMA ... IS '...' | NULL` DDL compilation.

use crate::ddl::{qualify_table, quote_ident};
use crate::ddl_ops::ast::{CommentTarget, DdlStmt};

fn quote_sql_literal(s: &str) -> String {
    let escaped = s.replace('\'', "''");
    format!("'{escaped}'")
}

pub(super) fn compile_comment_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::SetComment { target, comment } => {
            let target_sql = match target {
                CommentTarget::Schema { schema } => format!("SCHEMA {}", quote_ident(schema)),
                CommentTarget::Table { schema, table } => {
                    format!("TABLE {}", qualify_table(Some(schema), table))
                }
                CommentTarget::Column {
                    schema,
                    table,
                    column,
                } => format!(
                    "COLUMN {}.{}",
                    qualify_table(Some(schema), table),
                    quote_ident(column)
                ),
                CommentTarget::View { schema, view } => {
                    format!("VIEW {}", qualify_table(Some(schema), view))
                }
                CommentTarget::MaterializedView { schema, view } => {
                    format!("MATERIALIZED VIEW {}", qualify_table(Some(schema), view))
                }
                CommentTarget::Function {
                    schema,
                    name,
                    arg_types,
                } => format!(
                    "FUNCTION {}({})",
                    qualify_table(Some(schema), name),
                    crate::ddl_ops::routine::format_arg_types(arg_types),
                ),
            };
            let val_sql = match comment {
                Some(text) => quote_sql_literal(text),
                None => "NULL".to_string(),
            };
            format!("COMMENT ON {target_sql} IS {val_sql}")
        }
        _ => unreachable!("compile_comment_ddl only handles SetComment"),
    }
}

#[cfg(test)]
mod tests {
    use super::compile_comment_ddl;
    use crate::ddl_ops::ast::{CommentTarget, DdlStmt};

    #[test]
    fn emits_comments_for_all_targets_and_null() {
        let cases = [
            (
                CommentTarget::Schema {
                    schema: "front_desk".into(),
                },
                Some("Guest's schema".into()),
                "COMMENT ON SCHEMA front_desk IS 'Guest''s schema'",
            ),
            (
                CommentTarget::Table {
                    schema: "front_desk".into(),
                    table: "guest".into(),
                },
                Some("Dormitory guests".into()),
                "COMMENT ON TABLE front_desk.guest IS 'Dormitory guests'",
            ),
            (
                CommentTarget::Column {
                    schema: "front_desk".into(),
                    table: "guest".into(),
                    column: "email".into(),
                },
                None,
                "COMMENT ON COLUMN front_desk.guest.email IS NULL",
            ),
            (
                CommentTarget::View {
                    schema: "front_desk".into(),
                    view: "active_guest".into(),
                },
                Some("Active view".into()),
                "COMMENT ON VIEW front_desk.active_guest IS 'Active view'",
            ),
            (
                CommentTarget::MaterializedView {
                    schema: "front_desk".into(),
                    view: "guest_stats".into(),
                },
                Some("Cached stats".into()),
                "COMMENT ON MATERIALIZED VIEW front_desk.guest_stats IS 'Cached stats'",
            ),
            (
                CommentTarget::Function {
                    schema: "front_desk".into(),
                    name: "nightly_price".into(),
                    arg_types: vec!["integer".into(), "numeric".into()],
                },
                Some("Compute rate".into()),
                "COMMENT ON FUNCTION front_desk.nightly_price(INTEGER, NUMERIC) IS 'Compute rate'",
            ),
        ];
        for (target, comment, expected) in cases {
            let sql = compile_comment_ddl(&DdlStmt::SetComment { target, comment });
            assert_eq!(sql, expected);
        }
    }
}
