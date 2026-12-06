//! `LATERAL` `jsonb_agg` with 50-field chunking (`||`) to stay below PostgreSQL's 100-arg limit.

use pgdorm_ir::{PgType, Value};

use crate::ast::{Expr, OrderBy, SelectColumn, SelectItem, SelectStmt};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::write_select;
use crate::writer::{CompiledQuery, OrderQualify, SqlWriter};

/// PostgreSQL's `FUNC_MAX_ARGS` is 100; `jsonb_build_object(k, v, ...)` takes 2 args per field,
/// so chunking at 50 fields and concatenating with `||` avoids the 100-argument planner cliff.
pub const MAX_JSONB_OBJECT_FIELDS: usize = 50;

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

#[derive(Debug, Clone)]
pub struct LateralJsonbStmt {
    pub parent_schema: Option<String>,
    pub parent_table: String,
    pub parent_cols: Vec<String>,
    pub parent_key: String,
    pub child_schema: Option<String>,
    pub child_table: String,
    pub child_fk: String,
    pub json_fields: Vec<(String, String)>,
    pub alias: String,
    pub child_order_by: Vec<OrderBy>,
    pub parent_filter: Option<Expr>,
    pub child_filter: Option<Expr>,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub tag: Option<String>,
}

fn write_filtered_parent_cte(
    w: &mut SqlWriter,
    parent_schema: &Option<String>,
    parent_table: &str,
    parent_cols: &[String],
    parent_key: &str,
    filter: &Expr,
) {
    let mut cte_cols = Vec::new();
    for col in parent_cols
        .iter()
        .map(String::as_str)
        .chain(std::iter::once(parent_key))
    {
        if !cte_cols.iter().any(|c: &String| c == col) {
            cte_cols.push(col.to_string());
        }
    }
    let parent_cte = SelectStmt {
        schema: parent_schema.clone(),
        table: parent_table.to_string(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        items: cte_cols
            .into_iter()
            .map(|name| {
                SelectItem::Column(SelectColumn {
                    table: Some(parent_table.to_string()),
                    name,
                })
            })
            .collect(),
        joins: Vec::new(),
        filter: Some(filter.clone()),
        group_by: Vec::new(),
        having: None,
        qualify: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };
    w.push_str("WITH _p AS NOT MATERIALIZED ");
    w.with_indented_parens(|w| write_select(w, &parent_cte));
    w.push_str("\n");
}

fn write_parent_from(w: &mut SqlWriter, has_filter: bool, p_rel: &str) {
    if has_filter {
        w.push_str("\nFROM _p");
    } else {
        w.push_str("\nFROM ");
        w.push_str(p_rel);
        w.push_str(" AS _p");
    }
}

fn write_parent_order_limit(w: &mut SqlWriter, order_by: &[OrderBy], limit: Option<i64>) {
    if !order_by.is_empty() {
        w.push_str("\nORDER BY ");
        w.write_order_by(order_by, OrderQualify::Fixed("_p"));
    }
    if let Some(lim) = limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(lim), PgType::Int8);
    }
}

/// Compile a typed `LEFT JOIN LATERAL (... jsonb_agg(...))` query directly via `SqlWriter` (M1).
pub fn compile_lateral_jsonb(stmt: &LateralJsonbStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    let p_rel = qualify_table(stmt.parent_schema.as_deref(), &stmt.parent_table);
    let c_rel = qualify_table(stmt.child_schema.as_deref(), &stmt.child_table);
    let lat_alias = quote_ident(&stmt.alias);
    let obj_sql = format_chunked_jsonb_object("_c", &stmt.json_fields);

    if let Some(filter) = &stmt.parent_filter {
        write_filtered_parent_cte(
            &mut w,
            &stmt.parent_schema,
            &stmt.parent_table,
            &stmt.parent_cols,
            &stmt.parent_key,
            filter,
        );
    }

    w.push_str("SELECT ");
    w.write_sep(&stmt.parent_cols, ", ", |w, col| {
        w.push_str("_p.");
        w.push_str(&quote_ident(col));
    });
    w.push_str(", _lat.");
    w.push_str(&lat_alias);

    write_parent_from(&mut w, stmt.parent_filter.is_some(), &p_rel);
    w.push_str("\nLEFT JOIN LATERAL (\n  SELECT coalesce(jsonb_agg(");
    w.push_str(&obj_sql);
    if !stmt.child_order_by.is_empty() {
        w.push_str(" ORDER BY ");
        w.write_order_by(&stmt.child_order_by, OrderQualify::Fixed("_c"));
    }
    w.push_str("), '[]'::jsonb) AS ");
    w.push_str(&lat_alias);
    w.push_str("\n  FROM ");
    w.push_str(&c_rel);
    w.push_str(" AS _c\n  WHERE _c.");
    w.push_str(&quote_ident(&stmt.child_fk));
    w.push_str(" = _p.");
    w.push_str(&quote_ident(&stmt.parent_key));
    if let Some(cf) = &stmt.child_filter {
        w.push_str(" AND (");
        w.write_expr(cf, 0, true);
        w.push_str(")");
    }
    w.push_str("\n) AS _lat ON TRUE");

    write_parent_order_limit(&mut w, &stmt.order_by, stmt.limit);
    w.finish()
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
        assert!(sql.contains("'f0', child.c0"));
        assert!(sql.contains("'f59', child.c59"));
    }
}
