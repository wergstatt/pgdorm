//! Composed PostgreSQL queries: AST-composed CTEs (`WITH` / `WITH RECURSIVE`), set operations
//! (`UNION`/`INTERSECT`/`EXCEPT`), `LATERAL` `jsonb_agg` with 50-field chunking (`||`), and
//! typed CTI writable-CTE inserts/promotions — all emitted through one `SqlWriter` (M1, M2).

use pgdorm_ir::{PgType, Value};

use crate::ast::{Expr, InsertValue, OrderBy, SelectColumn, SelectItem, SelectStmt};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{write_insert_value, write_select};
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
    pub base: QueryAst,
    pub recursive_step: Option<(bool, QueryAst)>,
    pub search: Option<CteSearch>,
    pub cycle: Option<CteCycle>,
}

#[derive(Debug, Clone)]
pub struct SetOpStmt {
    pub op: SetOpKind,
    pub left: QueryAst,
    pub right: QueryAst,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone)]
pub struct WithStmt {
    pub ctes: Vec<CteDef>,
    pub main: QueryAst,
    pub tag: Option<String>,
}

/// Composable query AST emitted into a single `SqlWriter` with structural `$1..$N` numbering (M2).
#[derive(Debug, Clone)]
pub enum QueryAst {
    Select(Box<SelectStmt>),
    SetOp(Box<SetOpStmt>),
    With(Box<WithStmt>),
}

fn write_query_ast(w: &mut SqlWriter, ast: &QueryAst) {
    match ast {
        QueryAst::Select(stmt) => write_select(w, stmt),
        QueryAst::SetOp(stmt) => write_set_op(w, stmt),
        QueryAst::With(stmt) => write_with_ctes(w, stmt),
    }
}

fn write_set_op(w: &mut SqlWriter, stmt: &SetOpStmt) {
    w.push_str("(");
    write_query_ast(w, &stmt.left);
    w.push_str(")\n");
    w.push_str(stmt.op.as_sql());
    w.push_str("\n(");
    write_query_ast(w, &stmt.right);
    w.push_str(")");

    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, ob) in stmt.order_by.iter().enumerate() {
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

fn write_with_ctes(w: &mut SqlWriter, stmt: &WithStmt) {
    let any_recursive = stmt.ctes.iter().any(|c| c.recursive);
    w.push_str(if any_recursive {
        "WITH RECURSIVE "
    } else {
        "WITH "
    });

    for (idx, cte) in stmt.ctes.iter().enumerate() {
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
        write_query_ast(w, &cte.base);
        if let Some((union_all, step)) = &cte.recursive_step {
            w.push_str(if *union_all {
                "\nUNION ALL\n"
            } else {
                "\nUNION\n"
            });
            write_query_ast(w, step);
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
    write_query_ast(w, &stmt.main);
}

/// Compile a `WITH [RECURSIVE] ... <main_select>` composed query from ASTs.
pub fn compile_with_ctes(stmt: &WithStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_with_ctes(&mut w, stmt);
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

/// Compile a typed `LEFT JOIN LATERAL (... jsonb_agg(...))` query directly via `SqlWriter` (M1).
pub fn compile_lateral_jsonb(stmt: &LateralJsonbStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    let p_rel = qualify_table(stmt.parent_schema.as_deref(), &stmt.parent_table);
    let c_rel = qualify_table(stmt.child_schema.as_deref(), &stmt.child_table);
    let lat_alias = quote_ident(&stmt.alias);
    let obj_sql = format_chunked_jsonb_object("_c", &stmt.json_fields);

    if let Some(filter) = &stmt.parent_filter {
        let mut cte_cols = Vec::new();
        for col in stmt
            .parent_cols
            .iter()
            .chain(std::iter::once(&stmt.parent_key))
        {
            if !cte_cols.contains(col) {
                cte_cols.push(col.clone());
            }
        }
        let parent_cte = SelectStmt {
            schema: stmt.parent_schema.clone(),
            table: stmt.parent_table.clone(),
            table_alias: None,
            is_cte_ref: false,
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
            for_lock: None,
            tag: None,
        };
        w.push_str("WITH \"_p\" AS NOT MATERIALIZED (\n");
        write_select(&mut w, &parent_cte);
        w.push_str("\n)\n");
    }

    w.push_str("SELECT ");
    for (i, col) in stmt.parent_cols.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str("\"_p\".");
        w.push_str(&quote_ident(col));
    }
    w.push_str(", \"_lat\".");
    w.push_str(&lat_alias);

    if stmt.parent_filter.is_some() {
        w.push_str("\nFROM \"_p\"\n");
    } else {
        w.push_str("\nFROM ");
        w.push_str(&p_rel);
        w.push_str(" AS \"_p\"\n");
    }

    w.push_str("LEFT JOIN LATERAL (\n  SELECT COALESCE(jsonb_agg(");
    w.push_str(&obj_sql);
    if !stmt.child_order_by.is_empty() {
        w.push_str(" ORDER BY ");
        for (i, o) in stmt.child_order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("\"_c\".");
            w.push_str(&quote_ident(&o.column));
            w.push_str(if o.descending { " DESC" } else { " ASC" });
            if o.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }
    w.push_str("), '[]'::jsonb) AS ");
    w.push_str(&lat_alias);
    w.push_str("\n  FROM ");
    w.push_str(&c_rel);
    w.push_str(" AS \"_c\"\n  WHERE \"_c\".");
    w.push_str(&quote_ident(&stmt.child_fk));
    w.push_str(" = \"_p\".");
    w.push_str(&quote_ident(&stmt.parent_key));
    if let Some(cf) = &stmt.child_filter {
        w.push_str(" AND (");
        w.write_expr(cf, 0, true);
        w.push_str(")");
    }
    w.push_str("\n) AS \"_lat\" ON TRUE");

    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, o) in stmt.order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("\"_p\".");
            w.push_str(&quote_ident(&o.column));
            w.push_str(if o.descending { " DESC" } else { " ASC" });
            if o.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }
    if let Some(lim) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(lim), PgType::Int8);
    }
    w.finish()
}

/// Typed `ARRAY(SELECT ROW("_c"."c1", ...) FROM ...)` binary nested load (E10).
#[derive(Debug, Clone, PartialEq)]
pub struct NestedRecordsStmt {
    pub parent_schema: Option<String>,
    pub parent_table: String,
    pub parent_cols: Vec<String>,
    pub parent_key: String,
    pub child_schema: Option<String>,
    pub child_table: String,
    pub child_cols: Vec<String>,
    pub child_fk: String,
    pub alias: String,
    pub child_order_by: Vec<OrderBy>,
    pub parent_filter: Option<Expr>,
    pub child_filter: Option<Expr>,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub tag: Option<String>,
}

/// Compile a 1-RTT binary `RECORD[]` (OID 2287) nested load directly via `SqlWriter` (E10).
pub fn compile_nested_records(stmt: &NestedRecordsStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    let p_rel = qualify_table(stmt.parent_schema.as_deref(), &stmt.parent_table);
    let c_rel = qualify_table(stmt.child_schema.as_deref(), &stmt.child_table);
    let arr_alias = quote_ident(&stmt.alias);

    if let Some(filter) = &stmt.parent_filter {
        let mut cte_cols = Vec::new();
        for col in stmt
            .parent_cols
            .iter()
            .chain(std::iter::once(&stmt.parent_key))
        {
            if !cte_cols.contains(col) {
                cte_cols.push(col.clone());
            }
        }
        let parent_cte = SelectStmt {
            schema: stmt.parent_schema.clone(),
            table: stmt.parent_table.clone(),
            table_alias: None,
            is_cte_ref: false,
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
            for_lock: None,
            tag: None,
        };
        w.push_str("WITH \"_p\" AS NOT MATERIALIZED (\n");
        write_select(&mut w, &parent_cte);
        w.push_str("\n)\n");
    }

    w.push_str("SELECT ");
    for (i, col) in stmt.parent_cols.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str("\"_p\".");
        w.push_str(&quote_ident(col));
    }
    w.push_str(",\n  ARRAY(\n    SELECT ROW(");
    for (i, col) in stmt.child_cols.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str("\"_c\".");
        w.push_str(&quote_ident(col));
    }
    w.push_str(")\n    FROM ");
    w.push_str(&c_rel);
    w.push_str(" AS \"_c\"\n    WHERE \"_c\".");
    w.push_str(&quote_ident(&stmt.child_fk));
    w.push_str(" = \"_p\".");
    w.push_str(&quote_ident(&stmt.parent_key));
    if let Some(cf) = &stmt.child_filter {
        w.push_str(" AND (");
        w.write_expr(cf, 0, true);
        w.push_str(")");
    }
    if !stmt.child_order_by.is_empty() {
        w.push_str("\n    ORDER BY ");
        for (i, o) in stmt.child_order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("\"_c\".");
            w.push_str(&quote_ident(&o.column));
            w.push_str(if o.descending { " DESC" } else { " ASC" });
            if o.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }
    w.push_str("\n  ) AS ");
    w.push_str(&arr_alias);

    if stmt.parent_filter.is_some() {
        w.push_str("\nFROM \"_p\"");
    } else {
        w.push_str("\nFROM ");
        w.push_str(&p_rel);
        w.push_str(" AS \"_p\"");
    }

    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, o) in stmt.order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("\"_p\".");
            w.push_str(&quote_ident(&o.column));
            w.push_str(if o.descending { " DESC" } else { " ASC" });
            if o.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }
    if let Some(limit) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(limit), PgType::Int8);
    }
    w.finish()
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

fn write_ident_list(w: &mut SqlWriter, cols: &[String]) {
    for (i, c) in cols.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&quote_ident(c));
    }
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
        write_ident_list(w, &step.returning_cols);
    }
}

fn write_aliased_select(w: &mut SqlWriter, items: &[(String, String)]) {
    if items.len() > 3 {
        w.push_str("SELECT\n");
        for (i, (alias, col)) in items.iter().enumerate() {
            if i > 0 {
                w.push_str(",\n");
            }
            w.push_str("  ");
            w.push_str(&quote_ident(alias));
            w.push_str(".");
            w.push_str(&quote_ident(col));
        }
    } else {
        w.push_str("SELECT ");
        for (i, (alias, col)) in items.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(alias));
            w.push_str(".");
            w.push_str(&quote_ident(col));
        }
    }
}

/// Compile a 1-RTT atomic multi-table CTI INSERT via writable CTEs directly in `SqlWriter` (M1).
pub fn compile_cti_insert(stmt: &CtiInsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("WITH \"_pgdorm_cti_0\" AS (\n  INSERT INTO ");
    w.push_str(&qualify_table(
        stmt.root_schema.as_deref(),
        &stmt.root_table,
    ));
    w.push_str(" (");
    write_ident_list(&mut w, &stmt.root_cols);
    w.push_str(")\n  VALUES (");
    for (i, item) in stmt.root_values.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        write_insert_value(&mut w, item);
    }
    w.push_str(")\n  RETURNING ");
    write_ident_list(&mut w, &stmt.root_returning_cols);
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
        w.push_str("\nFROM \"_pgdorm_cti_0\"");
        for (idx, step) in stmt.steps.iter().enumerate() {
            let alias = format!("_pgdorm_cti_{}", idx + 1);
            w.push_str("\nINNER JOIN ");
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
        w.push_str("WITH \"_pgdorm_sub\" AS (\n  INSERT INTO ");
        w.push_str(&q_sub);
        w.push_str(" (");
        write_ident_list(&mut w, &stmt.columns);
        w.push_str(")\n  VALUES (");
        for (i, item) in stmt.values.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            write_insert_value(&mut w, item);
        }
        w.push_str(")\n  RETURNING ");
        write_ident_list(&mut w, &stmt.sub_returning_cols);
        w.push_str("\n)\n");
        write_aliased_select(&mut w, &stmt.returning);
        w.push_str("\nFROM \"_pgdorm_sub\"");
        for (anc_schema, anc_table) in &stmt.ancestors {
            w.push_str("\nINNER JOIN ");
            w.push_str(&qualify_table(anc_schema.as_deref(), anc_table));
            w.push_str(" USING (");
            w.push_str(&quote_ident(&stmt.pk_name));
            w.push_str(")");
        }
    } else {
        w.push_str("INSERT INTO ");
        w.push_str(&q_sub);
        w.push_str(" (");
        write_ident_list(&mut w, &stmt.columns);
        w.push_str(")\nVALUES (");
        for (i, item) in stmt.values.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            write_insert_value(&mut w, item);
        }
        w.push_str(")");
        if !stmt.returning.is_empty() {
            w.push_str("\nRETURNING ");
            for (i, (_, col)) in stmt.returning.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(col));
            }
        }
    }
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
        assert!(sql.contains("'f0', \"child\".\"c0\""));
        assert!(sql.contains("'f59', \"child\".\"c59\""));
    }
}
