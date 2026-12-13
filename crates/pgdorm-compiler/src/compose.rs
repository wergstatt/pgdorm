//! Composed PostgreSQL queries: AST-composed CTEs (`WITH` / `WITH RECURSIVE`), set operations
//! (`UNION`/`INTERSECT`/`EXCEPT`), plus re-exports for `LATERAL` JSONB and CTI writable CTEs.

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    sql_enum, DeleteStmt, Expr, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue,
    MergeStmt, OrderBy, SelectColumn, SelectItem, SelectStmt, UpdateStmt,
};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{
    write_delete, write_insert, write_insert_from_select, write_insert_many, write_insert_value,
    write_merge, write_select, write_update,
};
use crate::writer::{CompiledQuery, OrderQualify, SqlWriter};

sql_enum! {
    pub enum SetOpKind {
        Union => "UNION",
        UnionAll => "UNION ALL",
        Intersect => "INTERSECT",
        IntersectAll => "INTERSECT ALL",
        Except => "EXCEPT",
        ExceptAll => "EXCEPT ALL",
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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CteSearch {
    pub order: SearchOrder,
    pub by_columns: Vec<String>,
    pub set_column: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CteCycle {
    pub columns: Vec<String>,
    pub set_column: String,
    pub using_column: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct CteDef {
    pub name: String,
    pub columns: Vec<String>,
    pub recursive: bool,
    pub materialized: Option<CteMaterialized>,
    pub base: QueryAst,
    pub recursive_step: Option<(bool, QueryAst)>,
    pub search: Option<CteSearch>,
    pub cycle: Option<CteCycle>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SetOpStmt {
    pub op: SetOpKind,
    pub left: QueryAst,
    pub right: QueryAst,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct WithStmt {
    pub ctes: Vec<CteDef>,
    pub main: QueryAst,
    pub tag: Option<String>,
}

pub(crate) fn write_set_op(w: &mut SqlWriter, stmt: &SetOpStmt) {
    w.with_indented_parens(|w| write_query_ast(w, &stmt.left));
    w.push_str("\n");
    w.push_str(stmt.op.as_sql());
    w.push_str("\n");
    w.with_indented_parens(|w| write_query_ast(w, &stmt.right));

    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        w.write_order_by(&stmt.order_by, OrderQualify::None);
    }
    if let Some(lim) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(lim), PgType::Int8);
    }
}

/// Compile a PostgreSQL set operation (`UNION [ALL]` / `INTERSECT` / `EXCEPT`) from ASTs.
pub fn compile_set_op(stmt: &SetOpStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_set_op(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_with_ctes(w: &mut SqlWriter, stmt: &WithStmt) {
    let any_recursive = stmt.ctes.iter().any(|c| c.recursive);
    w.push_str(if any_recursive {
        "WITH RECURSIVE "
    } else {
        "WITH "
    });

    let prev_cte_len = w.cte_names.len();
    for cte in &stmt.ctes {
        w.cte_names.push(cte.name.clone());
    }
    w.write_sep(&stmt.ctes, ",\n", |w, cte| {
        w.push_str(&quote_ident(&cte.name));
        if !cte.columns.is_empty() {
            w.push_str(" (");
            w.write_idents(&cte.columns);
            w.push_str(")");
        }
        w.push_str(" AS ");
        match cte.materialized {
            Some(CteMaterialized::Materialized) => w.push_str("MATERIALIZED "),
            Some(CteMaterialized::NotMaterialized) => w.push_str("NOT MATERIALIZED "),
            None => {}
        }
        w.with_indented_parens(|w| {
            write_query_ast(w, &cte.base);
            if let Some((union_all, step)) = &cte.recursive_step {
                w.push_str(if *union_all {
                    "\nUNION ALL\n"
                } else {
                    "\nUNION\n"
                });
                write_query_ast(w, step);
            }
        });
        if let Some(search) = &cte.search {
            w.push_str(match search.order {
                SearchOrder::Depth => "\nSEARCH DEPTH FIRST BY ",
                SearchOrder::Breadth => "\nSEARCH BREADTH FIRST BY ",
            });
            w.write_idents(&search.by_columns);
            w.push_str(" SET ");
            w.push_str(&quote_ident(&search.set_column));
        }
        if let Some(cycle) = &cte.cycle {
            w.push_str("\nCYCLE ");
            w.write_idents(&cycle.columns);
            w.push_str(" SET ");
            w.push_str(&quote_ident(&cycle.set_column));
            w.push_str(" USING ");
            w.push_str(&quote_ident(&cycle.using_column));
        }
    });

    w.push_str("\n");
    write_query_ast(w, &stmt.main);
    w.cte_names.truncate(prev_cte_len);
}

/// Compile a `WITH [RECURSIVE] ... <main_select>` composed query from ASTs.
pub fn compile_with_ctes(stmt: &WithStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_with_ctes(&mut w, stmt);
    w.finish()
}

/// Composable query AST emitted into a single `SqlWriter` with structural `$1..$N` numbering.
#[derive(Debug, Clone, PartialEq)]
pub enum QueryAst {
    Select(Box<SelectStmt>),
    SetOp(Box<SetOpStmt>),
    With(Box<WithStmt>),
    Insert(Box<InsertStmt>),
    InsertMany(Box<InsertManyStmt>),
    InsertFromSelect(Box<InsertFromSelectStmt>),
    Update(Box<UpdateStmt>),
    Delete(Box<DeleteStmt>),
    Merge(Box<MergeStmt>),
    LateralJsonb(Box<LateralJsonbStmt>),
}

pub(crate) fn write_query_ast(w: &mut SqlWriter, ast: &QueryAst) {
    match ast {
        QueryAst::Select(stmt) => write_select(w, stmt),
        QueryAst::SetOp(stmt) => write_set_op(w, stmt),
        QueryAst::With(stmt) => write_with_ctes(w, stmt),
        QueryAst::Insert(stmt) => write_insert(w, stmt),
        QueryAst::InsertMany(stmt) => write_insert_many(w, stmt),
        QueryAst::InsertFromSelect(stmt) => write_insert_from_select(w, stmt),
        QueryAst::Update(stmt) => write_update(w, stmt),
        QueryAst::Delete(stmt) => write_delete(w, stmt),
        QueryAst::Merge(stmt) => write_merge(w, stmt),
        QueryAst::LateralJsonb(stmt) => write_lateral_jsonb(w, stmt),
    }
}

/// Emit a lowered wire `QueryAst` into canonical SQL while keeping unqualified relations unqualified.
pub fn compile_wire_query_ast(ast: &QueryAst, op_tag: Option<&str>) -> CompiledQuery {
    let mut writer = SqlWriter::new(op_tag);
    writer.preserve_unqualified = true;
    write_query_ast(&mut writer, ast);
    writer.finish()
}

#[derive(Debug, Clone)]
pub struct CtiInsertStep {
    pub schema: Option<String>,
    pub table: String,
    pub pk_name: String,
    pub disc_name: Option<String>,
    pub extra_cols: Vec<(String, Value, PgType)>,
    pub returning_cols: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct CtiInsertStmt {
    pub root_schema: Option<String>,
    pub root_table: String,
    pub root_cols: Vec<String>,
    pub root_values: Vec<InsertValue>,
    pub root_returning_cols: Vec<String>,
    pub steps: Vec<CtiInsertStep>,
    /// `(cte_alias, column_name)` pairs for the final joined `SELECT`, empty if no `RETURNING`.
    pub returning: Vec<(String, String)>,
    pub tag: Option<String>,
}

fn write_cti_step(
    w: &mut SqlWriter,
    step: &CtiInsertStep,
    prev_alias: &str,
    emit_returning: bool,
    indent: &str,
) {
    w.push_str(indent);
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(step.schema.as_deref(), &step.table));
    w.push_str(" (");
    w.push_str(&quote_ident(&step.pk_name));
    if let Some(disc) = &step.disc_name {
        w.push_str(", ");
        w.push_str(&quote_ident(disc));
    }
    for (col, _, _) in &step.extra_cols {
        w.push_str(", ");
        w.push_str(&quote_ident(col));
    }
    w.push_str(")\n");
    w.push_str(indent);
    w.push_str("SELECT ");
    w.push_str(&quote_ident(&step.pk_name));
    if let Some(disc) = &step.disc_name {
        w.push_str(", ");
        w.push_str(&quote_ident(disc));
    }
    for (_, val, ty) in &step.extra_cols {
        w.push_str(", ");
        w.push_param(val.clone(), ty.clone());
    }
    w.push_str("\n");
    w.push_str(indent);
    w.push_str("FROM ");
    w.push_str(&quote_ident(prev_alias));
    if emit_returning {
        w.push_str("\n");
        w.push_str(indent);
        w.push_str("RETURNING ");
        w.write_idents(&step.returning_cols);
    }
}

fn write_aliased_select(w: &mut SqlWriter, items: &[(String, String)]) {
    w.push_str("SELECT ");
    w.write_sep(items, ", ", |w, (alias, col)| {
        w.push_str(&quote_ident(alias));
        w.push_str(".");
        w.push_str(&quote_ident(col));
    });
}

/// Compile a 1-RTT atomic multi-table CTI INSERT via writable CTEs directly in `SqlWriter` (M1).
pub fn compile_cti_insert(stmt: &CtiInsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("WITH _pgdorm_cti_0 AS (\n  INSERT INTO ");
    w.push_str(&qualify_table(
        stmt.root_schema.as_deref(),
        &stmt.root_table,
    ));
    w.push_str(" (");
    w.write_idents(&stmt.root_cols);
    w.push_str(")\n  VALUES (");
    w.write_sep(&stmt.root_values, ", ", write_insert_value);
    w.push_str(")\n  RETURNING ");
    w.write_idents(&stmt.root_returning_cols);
    w.push_str("\n)");

    let has_ret = !stmt.returning.is_empty();
    let cte_step_count = if has_ret {
        stmt.steps.len()
    } else {
        stmt.steps.len().saturating_sub(1)
    };

    for (idx, step) in stmt.steps.iter().take(cte_step_count).enumerate() {
        let alias = format!("_pgdorm_cti_{}", idx + 1);
        let prev = format!("_pgdorm_cti_{idx}");
        w.push_str(", ");
        w.push_str(&quote_ident(&alias));
        w.push_str(" AS (\n");
        write_cti_step(&mut w, step, &prev, true, "  ");
        w.push_str("\n)");
    }

    if has_ret {
        w.push_str("\n");
        write_aliased_select(&mut w, &stmt.returning);
        w.push_str("\nFROM _pgdorm_cti_0");
        for (idx, step) in stmt.steps.iter().enumerate() {
            let alias = format!("_pgdorm_cti_{}", idx + 1);
            w.push_str("\nJOIN ");
            w.push_str(&quote_ident(&alias));
            w.push_str(" USING (");
            w.push_str(&quote_ident(&step.pk_name));
            w.push_str(")");
        }
    } else if let Some(last) = stmt.steps.last() {
        let prev = format!("_pgdorm_cti_{}", stmt.steps.len() - 1);
        w.push_str("\n");
        write_cti_step(&mut w, last, &prev, false, "");
    }
    w.finish()
}

#[derive(Debug, Clone)]
pub struct InsertSubtypeStmt {
    pub schema: Option<String>,
    pub table: String,
    pub pk_name: String,
    pub columns: Vec<String>,
    pub values: Vec<InsertValue>,
    pub sub_returning_cols: Vec<String>,
    pub ancestors: Vec<(Option<String>, String)>,
    /// When `hydrate_table` is true, `(alias_or_table, col)` for `WITH "_pgdorm_sub" AS (...) SELECT ...`.
    /// Otherwise plain `RETURNING col, ...`.
    pub hydrate_table: bool,
    pub returning: Vec<(String, String)>,
    pub tag: Option<String>,
}

/// Compile a 1-RTT CTI subtype promotion (`pg.insert_subtype`) directly in `SqlWriter` (M1).
pub fn compile_insert_subtype(stmt: &InsertSubtypeStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    let q_sub = qualify_table(stmt.schema.as_deref(), &stmt.table);
    if !stmt.returning.is_empty() && stmt.hydrate_table {
        w.push_str("WITH _pgdorm_sub AS (\n  INSERT INTO ");
        w.push_str(&q_sub);
        w.push_str(" (");
        w.write_idents(&stmt.columns);
        w.push_str(")\n  VALUES (");
        w.write_sep(&stmt.values, ", ", write_insert_value);
        w.push_str(")\n  RETURNING ");
        w.write_idents(&stmt.sub_returning_cols);
        w.push_str("\n)\n");
        write_aliased_select(&mut w, &stmt.returning);
        w.push_str("\nFROM _pgdorm_sub");
        for (anc_schema, anc_table) in &stmt.ancestors {
            w.push_str("\nJOIN ");
            w.push_str(&qualify_table(anc_schema.as_deref(), anc_table));
            w.push_str(" USING (");
            w.push_str(&quote_ident(&stmt.pk_name));
            w.push_str(")");
        }
    } else {
        w.push_str("INSERT INTO ");
        w.push_str(&q_sub);
        w.push_str(" (");
        w.write_idents(&stmt.columns);
        w.push_str(")\nVALUES (");
        w.write_sep(&stmt.values, ", ", write_insert_value);
        w.push_str(")");
        if !stmt.returning.is_empty() {
            w.push_str("\nRETURNING ");
            w.write_sep(&stmt.returning, ", ", |w, (_, col)| {
                w.push_str(&quote_ident(col))
            });
        }
    }
    w.finish()
}

/// PostgreSQL's `FUNC_MAX_ARGS` is 100; `jsonb_build_object(k, v, ...)` takes 2 args per field,
/// so chunking at 50 fields and concatenating with `||` avoids the 100-argument planner cliff.
pub const MAX_JSONB_OBJECT_FIELDS: usize = 50;

fn format_json_kv_call(fn_name: &str, q_alias: &str, fields: &[(String, String)]) -> String {
    let mut s = format!("{fn_name}(");
    for (i, (key, col)) in fields.iter().enumerate() {
        if i > 0 {
            s.push_str(", ");
        }
        s.push('\'');
        s.push_str(&key.replace('\'', "''"));
        s.push_str("', ");
        s.push_str(q_alias);
        s.push('.');
        s.push_str(&quote_ident(col));
    }
    s.push(')');
    s
}

/// Emit a chunked `jsonb_build_object(...) [|| jsonb_build_object(...)]` expression
/// (50 fields per chunk so PostgreSQL's 100-argument `FUNC_MAX_ARGS` limit is never hit).
pub fn format_chunked_jsonb_object(table_alias: &str, fields: &[(String, String)]) -> String {
    if fields.is_empty() {
        return "'{}'::jsonb".to_string();
    }
    let q_alias = quote_ident(table_alias);
    fields
        .chunks(MAX_JSONB_OBJECT_FIELDS)
        .map(|chunk| format_json_kv_call("jsonb_build_object", &q_alias, chunk))
        .collect::<Vec<_>>()
        .join(" || ")
}

#[derive(Debug, Clone, PartialEq)]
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
    /// Emit `json_agg(json_build_object(...))` (plain `JSON`) instead of `JSONB`.
    pub use_json: bool,
}

fn write_filtered_parent_cte(w: &mut SqlWriter, stmt: &LateralJsonbStmt, filter: &Expr) {
    let mut cte_cols = Vec::new();
    for col in stmt
        .parent_cols
        .iter()
        .map(String::as_str)
        .chain(std::iter::once(stmt.parent_key.as_str()))
        .chain(
            stmt.order_by
                .iter()
                .filter(|ob| !ob.column.is_empty())
                .map(|ob| ob.column.as_str()),
        )
    {
        if !cte_cols.iter().any(|c: &String| c == col) {
            cte_cols.push(col.to_string());
        }
    }
    let parent_cte = SelectStmt {
        schema: stmt.parent_schema.clone(),
        table: stmt.parent_table.clone(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        items: cte_cols
            .into_iter()
            .map(|name| {
                SelectItem::Column(SelectColumn {
                    table: Some(stmt.parent_table.clone()),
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

/// Emit a `json_build_object(...)` expression for plain `JSON` streaming output.
/// Falls back to chunked `jsonb_build_object(...) || ...` cast to `json` if >50 fields.
fn format_json_object(table_alias: &str, fields: &[(String, String)]) -> String {
    if fields.is_empty() {
        return "'{}'::json".to_string();
    }
    if fields.len() > MAX_JSONB_OBJECT_FIELDS {
        return format!(
            "({})::json",
            format_chunked_jsonb_object(table_alias, fields)
        );
    }
    format_json_kv_call("json_build_object", &quote_ident(table_alias), fields)
}

pub(crate) fn write_lateral_jsonb(w: &mut SqlWriter, stmt: &LateralJsonbStmt) {
    let p_rel = qualify_table(stmt.parent_schema.as_deref(), &stmt.parent_table);
    let c_rel = qualify_table(stmt.child_schema.as_deref(), &stmt.child_table);
    let lat_alias = quote_ident(&stmt.alias);
    let (obj_sql, agg_fn, empty_lit) = if stmt.use_json {
        (
            format_json_object("_c", &stmt.json_fields),
            "json_agg(",
            "), '[]'::json) AS ",
        )
    } else {
        (
            format_chunked_jsonb_object("_c", &stmt.json_fields),
            "jsonb_agg(",
            "), '[]'::jsonb) AS ",
        )
    };

    if let Some(filter) = &stmt.parent_filter {
        write_filtered_parent_cte(w, stmt, filter);
    }

    w.push_str("SELECT ");
    w.write_sep(&stmt.parent_cols, ", ", |w, col| {
        w.push_str("_p.");
        w.push_str(&quote_ident(col));
    });
    w.push_str(", _lat.");
    w.push_str(&lat_alias);

    write_parent_from(w, stmt.parent_filter.is_some(), &p_rel);
    w.push_str("\nLEFT JOIN LATERAL (\n  SELECT coalesce(");
    w.push_str(agg_fn);
    w.push_str(&obj_sql);
    if !stmt.child_order_by.is_empty() {
        w.push_str(" ORDER BY ");
        w.write_order_by(&stmt.child_order_by, OrderQualify::Fixed("_c"));
    }
    w.push_str(empty_lit);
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

    write_parent_order_limit(w, &stmt.order_by, stmt.limit);
}

/// Compile a typed `LEFT JOIN LATERAL (... jsonb_agg/json_agg(...))` query directly via `SqlWriter`.
pub fn compile_lateral_jsonb(stmt: &LateralJsonbStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_lateral_jsonb(&mut w, stmt);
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
