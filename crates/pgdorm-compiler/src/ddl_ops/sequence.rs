//! Sequence DDL emission (`CREATE SEQUENCE`, `ALTER SEQUENCE ... OWNED BY`).

use pgdorm_ir::{PgType, TableDef};

use crate::ddl::{qualify_table, quote_ident};
use crate::ddl_ops::{format_pg_type_sql, DdlStmt};

/// Parse `nextval('...'[::regclass])` into `(optional_schema, sequence_name)`.
pub(crate) fn parse_nextval_sequence(default_sql: &str) -> Option<(Option<String>, String)> {
    let trimmed = default_sql.trim();
    let prefix = trimmed.get(..8)?;
    if !prefix.eq_ignore_ascii_case("nextval(") || !trimmed.ends_with(')') {
        return None;
    }
    let inside = trimmed[8..trimmed.len() - 1].trim();
    let after_quote = inside.strip_prefix('\'')?;
    let mut unescaped = String::new();
    let mut chars = after_quote.chars().peekable();
    let mut closed = false;
    while let Some(ch) = chars.next() {
        if ch == '\'' {
            if chars.peek() == Some(&'\'') {
                chars.next();
                unescaped.push('\'');
            } else {
                closed = true;
                break;
            }
        } else {
            unescaped.push(ch);
        }
    }
    if !closed {
        return None;
    }
    let rest: String = chars.collect();
    let rest = rest.trim();
    if !rest.is_empty() && !rest.eq_ignore_ascii_case("::regclass") {
        return None;
    }
    split_regclass_ident(unescaped.trim())
}

fn split_regclass_ident(raw: &str) -> Option<(Option<String>, String)> {
    if raw.is_empty() {
        return None;
    }
    let mut parts: Vec<String> = Vec::new();
    let mut chars = raw.chars().peekable();
    while chars.peek().is_some() {
        let mut part = String::new();
        if chars.peek() == Some(&'"') {
            chars.next();
            let mut closed = false;
            while let Some(ch) = chars.next() {
                if ch == '"' {
                    if chars.peek() == Some(&'"') {
                        chars.next();
                        part.push('"');
                    } else {
                        closed = true;
                        break;
                    }
                } else {
                    part.push(ch);
                }
            }
            if !closed || part.is_empty() {
                return None;
            }
        } else {
            while let Some(&ch) = chars.peek() {
                if ch == '.' || ch.is_whitespace() || ch == '"' {
                    break;
                }
                part.push(ch);
                chars.next();
            }
            if part.is_empty() {
                return None;
            }
        }
        parts.push(part);
        if let Some(&next) = chars.peek() {
            if next != '.' {
                return None;
            }
            chars.next();
            chars.peek()?;
        }
    }
    match parts.len() {
        1 => Some((None, parts.remove(0))),
        2 => {
            let seq = parts.pop()?;
            let schema = parts.pop()?;
            Some((Some(schema), seq))
        }
        _ => None,
    }
}

fn sequence_data_type(pg_type: &PgType) -> &'static str {
    match pg_type {
        PgType::Int2 => "SMALLINT",
        PgType::Int4 => "INTEGER",
        _ => "BIGINT",
    }
}

/// Emit `(before_create_table, after_create_table)` sequence DDLs for any column using `nextval(...)`.
pub(crate) fn owned_sequence_ddls(
    table: &TableDef,
    table_schema: Option<&str>,
) -> (Vec<String>, Vec<String>) {
    let mut before = Vec::new();
    let mut after = Vec::new();
    let tbl_q = qualify_table(table_schema, &table.name);
    for col in &table.columns {
        if col.identity || col.generated.is_some() {
            continue;
        }
        let Some(def_sql) = col.default_sql.as_deref() else {
            continue;
        };
        let Some((parsed_schema, seq_name)) = parse_nextval_sequence(def_sql) else {
            continue;
        };
        let seq_schema = parsed_schema.as_deref().or(table_schema);
        let seq_q = qualify_table(seq_schema, &seq_name);
        let ty = sequence_data_type(&col.pg_type);
        before.push(format!("CREATE SEQUENCE IF NOT EXISTS {seq_q} AS {ty}"));
        after.push(format!(
            "ALTER SEQUENCE {seq_q} OWNED BY {tbl_q}.{}",
            quote_ident(&col.name)
        ));
    }
    (before, after)
}

pub(super) fn compile_sequence_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateSequence {
            schema,
            name,
            data_type,
            if_not_exists,
        } => {
            let ine = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            let target = qualify_table(Some(schema), name);
            let ty = format_pg_type_sql(data_type);
            format!("CREATE SEQUENCE {ine}{target} AS {ty}")
        }
        DdlStmt::AlterSequenceOwnedBy {
            schema,
            name,
            table_schema,
            table,
            column,
        } => {
            let seq = qualify_table(Some(schema), name);
            let tbl = qualify_table(Some(table_schema), table);
            let col = quote_ident(column);
            format!("ALTER SEQUENCE {seq} OWNED BY {tbl}.{col}")
        }
        DdlStmt::DropSequence {
            schema,
            name,
            if_exists,
        } => {
            let ie = if *if_exists { "IF EXISTS " } else { "" };
            let seq = qualify_table(Some(schema), name);
            format!("DROP SEQUENCE {ie}{seq}")
        }
        _ => unreachable!("non-sequence DDL routed to compile_sequence_ddl"),
    }
}

#[cfg(test)]
mod tests {
    use super::compile_sequence_ddl;
    use crate::ddl_ops::DdlStmt;

    #[test]
    fn emits_create_and_alter_owned_by_sequence_ddl() {
        let create = compile_sequence_ddl(&DdlStmt::CreateSequence {
            schema: "public".into(),
            name: "item_item_id_seq".into(),
            data_type: "bigint".into(),
            if_not_exists: true,
        });
        assert_eq!(
            create,
            "CREATE SEQUENCE IF NOT EXISTS public.item_item_id_seq AS BIGINT"
        );

        let create_strict = compile_sequence_ddl(&DdlStmt::CreateSequence {
            schema: "s".into(),
            name: "seq".into(),
            data_type: "smallint".into(),
            if_not_exists: false,
        });
        assert_eq!(create_strict, "CREATE SEQUENCE s.seq AS SMALLINT");

        let owned = compile_sequence_ddl(&DdlStmt::AlterSequenceOwnedBy {
            schema: "public".into(),
            name: "item_item_id_seq".into(),
            table_schema: "public".into(),
            table: "item".into(),
            column: "item_id".into(),
        });
        assert_eq!(
            owned,
            "ALTER SEQUENCE public.item_item_id_seq OWNED BY public.item.item_id"
        );

        let drop_ie = compile_sequence_ddl(&DdlStmt::DropSequence {
            schema: "public".into(),
            name: "item_item_id_seq".into(),
            if_exists: true,
        });
        assert_eq!(drop_ie, "DROP SEQUENCE IF EXISTS public.item_item_id_seq");

        let drop_strict = compile_sequence_ddl(&DdlStmt::DropSequence {
            schema: "s".into(),
            name: "seq".into(),
            if_exists: false,
        });
        assert_eq!(drop_strict, "DROP SEQUENCE s.seq");
    }
}
