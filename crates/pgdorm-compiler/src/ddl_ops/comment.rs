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
