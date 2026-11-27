//! Composed PostgreSQL queries: SELECT-only CTEs (`WITH` / `WITH RECURSIVE`), set operations
//! (`UNION`/`INTERSECT`/`EXCEPT`), and `LATERAL` `jsonb_agg` with 50-field chunking (`||`).

use pgdorm_ir::{PgType, Value};

use crate::ast::OrderBy;
use crate::ddl::quote_ident;
use crate::writer::{CompiledQuery, SqlWriter};

/// PostgreSQL's `FUNC_MAX_ARGS` is 100; `jsonb_build_object(k, v, ...)` takes 2 args per field,
/// so chunking at 50 fields and concatenating with `||` avoids the 100-argument planner cliff.
pub const MAX_JSONB_OBJECT_FIELDS: usize = 50;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SetOpKind {
    Union,
    UnionAll,
    Intersect,
    IntersectAll,
    Except,
    ExceptAll,
}

impl SetOpKind {
    pub const fn as_sql(self) -> &'static str {
        match self {
            SetOpKind::Union => "UNION",
            SetOpKind::UnionAll => "UNION ALL",
            SetOpKind::Intersect => "INTERSECT",
            SetOpKind::IntersectAll => "INTERSECT ALL",
            SetOpKind::Except => "EXCEPT",
            SetOpKind::ExceptAll => "EXCEPT ALL",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CteMaterialized {
    Materialized,
    NotMaterialized,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SearchOrder {
    Depth,
    Breadth,
}

#[derive(Debug, Clone)]
pub struct CteSearch {
    pub order: SearchOrder,
    pub by_columns: Vec<String>,
    pub set_column: String,
}

#[derive(Debug, Clone)]
pub struct CteCycle {
    pub columns: Vec<String>,
    pub set_column: String,
    pub using_column: String,
}

#[derive(Debug, Clone)]
pub struct CteDef {
    pub name: String,
    pub columns: Vec<String>,
    pub recursive: bool,
    pub materialized: Option<CteMaterialized>,
    pub base: CompiledQuery,
    pub recursive_step: Option<(bool, CompiledQuery)>, // (union_all, step_query)
    pub search: Option<CteSearch>,
    pub cycle: Option<CteCycle>,
}

/// Append `sub.sql` into `w`, renumbering `$1..$N` placeholders cleanly and merging bind params.
///
/// Any trailing `/* op:... */` comment from an inner subquery is stripped so the composed outer
/// query carries at most one canonical trailing tag.
fn append_rebound_sql(w: &mut SqlWriter, sub: &CompiledQuery) {
    let sql = strip_trailing_op_comment(&sub.sql);
    let offset = w.param_count();
    let bytes = sql.as_bytes();
    let mut i = 0;
    let mut in_single_quote = false;
    let mut in_double_quote = false;

    while i < bytes.len() {
        let b = bytes[i];
        if b == b'\'' && !in_double_quote {
            in_single_quote = !in_single_quote;
            w.push_str("'");
            i += 1;
            continue;
        }
        if b == b'"' && !in_single_quote {
            in_double_quote = !in_double_quote;
            w.push_str("\"");
            i += 1;
            continue;
        }
        if b == b'$' && !in_single_quote && !in_double_quote {
            let start = i + 1;
            let mut end = start;
            while end < bytes.len() && bytes[end].is_ascii_digit() {
                end += 1;
            }
            if end > start {
                if let Ok(n) = sql[start..end].parse::<usize>() {
                    w.push_placeholder_num(offset + n);
                    i = end;
                    continue;
                }
            }
        }
        // Advance one UTF-8 char
        let ch = sql[i..].chars().next().unwrap();
        let len = ch.len_utf8();
        w.push_str(&sql[i..i + len]);
        i += len;
    }

    for (val, ty) in sub.params.iter().zip(sub.param_types.iter()) {
        w.push_raw_param(val.clone(), ty.clone());
    }
    if !sub.is_safe_to_cache_prepared {
        w.mark_uncacheable();
    }
    if sub.requires_pg19 {
        w.requires_pg19 = true;
    }
}

fn strip_trailing_op_comment(sql: &str) -> &str {
    if let Some(idx) = sql.rfind("\n/* op:") {
        if sql[idx..].ends_with(" */") {
            return &sql[..idx];
        }
    }
    sql
}

/// Compile a PostgreSQL set operation (`UNION [ALL]` / `INTERSECT` / `EXCEPT`).
pub fn compile_set_op(
    op: SetOpKind,
    left: &CompiledQuery,
    right: &CompiledQuery,
    order_by: &[OrderBy],
    limit: Option<i64>,
    tag: Option<&str>,
) -> CompiledQuery {
    let mut w = SqlWriter::new(tag);
    w.push_str("(");
    append_rebound_sql(&mut w, left);
    w.push_str(")\n");
    w.push_str(op.as_sql());
    w.push_str("\n(");
    append_rebound_sql(&mut w, right);
    w.push_str(")");

    if !order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, ob) in order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(&ob.column));
            w.push_str(if ob.descending { " DESC" } else { " ASC" });
            if ob.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }
    if let Some(lim) = limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(lim), PgType::Int8);
    }
    w.finish()
}

/// Compile a `WITH [RECURSIVE] ... <main_select>` composed query (SELECT-only CTEs).
pub fn compile_with_ctes(
    ctes: &[CteDef],
    main: &CompiledQuery,
    tag: Option<&str>,
) -> CompiledQuery {
    let mut w = SqlWriter::new(tag);
    let any_recursive = ctes.iter().any(|c| c.recursive);
    w.push_str(if any_recursive {
        "WITH RECURSIVE "
    } else {
        "WITH "
    });

    for (idx, cte) in ctes.iter().enumerate() {
        if idx > 0 {
            w.push_str(",\n");
        }
        w.push_str(&quote_ident(&cte.name));
        if !cte.columns.is_empty() {
            w.push_str(" (");
            for (ci, col) in cte.columns.iter().enumerate() {
                if ci > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(col));
            }
            w.push_str(")");
        }
        w.push_str(" AS ");
        match cte.materialized {
            Some(CteMaterialized::Materialized) => w.push_str("MATERIALIZED "),
            Some(CteMaterialized::NotMaterialized) => w.push_str("NOT MATERIALIZED "),
            None => {}
        }
        w.push_str("(\n");
        append_rebound_sql(&mut w, &cte.base);
        if let Some((union_all, step)) = &cte.recursive_step {
            w.push_str(if *union_all {
                "\nUNION ALL\n"
            } else {
                "\nUNION\n"
            });
            append_rebound_sql(&mut w, step);
        }
        w.push_str("\n)");
        if let Some(search) = &cte.search {
            w.push_str(match search.order {
                SearchOrder::Depth => "\nSEARCH DEPTH FIRST BY ",
                SearchOrder::Breadth => "\nSEARCH BREADTH FIRST BY ",
            });
            for (si, col) in search.by_columns.iter().enumerate() {
                if si > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(col));
            }
            w.push_str(" SET ");
            w.push_str(&quote_ident(&search.set_column));
        }
        if let Some(cycle) = &cte.cycle {
            w.push_str("\nCYCLE ");
            for (ci, col) in cycle.columns.iter().enumerate() {
                if ci > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(col));
            }
            w.push_str(" SET ");
            w.push_str(&quote_ident(&cycle.set_column));
            w.push_str(" USING ");
            w.push_str(&quote_ident(&cycle.using_column));
        }
    }

    w.push_str("\n");
    append_rebound_sql(&mut w, main);
    w.finish()
}

/// Emit a chunked `jsonb_build_object(...) [|| jsonb_build_object(...)]` expression
/// (50 fields per chunk so PostgreSQL's 100-argument `FUNC_MAX_ARGS` limit is never hit).
pub fn format_chunked_jsonb_object(table_alias: &str, fields: &[(String, String)]) -> String {
    if fields.is_empty() {
        return "'{}'::jsonb".to_string();
    }
    let q_alias = quote_ident(table_alias);
    let mut chunks = Vec::new();
    for chunk in fields.chunks(MAX_JSONB_OBJECT_FIELDS) {
        let mut s = String::from("jsonb_build_object(");
        for (i, (key, col)) in chunk.iter().enumerate() {
            if i > 0 {
                s.push_str(", ");
            }
            let escaped_key = key.replace('\'', "''");
            s.push('\'');
            s.push_str(&escaped_key);
            s.push_str("', ");
            s.push_str(&q_alias);
            s.push('.');
            s.push_str(&quote_ident(col));
        }
        s.push(')');
        chunks.push(s);
    }
    chunks.join(" || ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jsonb_build_object_chunks_at_50_fields() {
        let fields: Vec<(String, String)> = (0..60)
            .map(|i| (format!("f{i}"), format!("c{i}")))
            .collect();
        let sql = format_chunked_jsonb_object("child", &fields);
        assert_eq!(sql.matches("jsonb_build_object(").count(), 2);
        assert!(sql.contains(" || "));
        assert!(sql.contains("'f0', \"child\".\"c0\""));
        assert!(sql.contains("'f59', \"child\".\"c59\""));
    }
}
