//! Composed PostgreSQL queries: AST-composed CTEs (`WITH` / `WITH RECURSIVE`), set operations
//! (`UNION`/`INTERSECT`/`EXCEPT`).

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    sql_enum, DeleteStmt, InsertFromSelectStmt, InsertManyStmt, InsertStmt, MergeStmt, OrderBy,
    SelectStmt, TruncateStmt, UpdateStmt,
};
use crate::ddl::quote_ident;
use crate::emit::{
    write_delete, write_insert, write_insert_from_select, write_insert_many, write_merge,
    write_select, write_truncate, write_update,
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
    let mut q = w.finish();
    q.is_retry_safe = crate::refs::is_set_op_retry_safe(stmt);
    q
}

pub(crate) fn write_cte_def(
    w: &mut SqlWriter,
    cte: &CteDef,
    transform: Option<&dyn Fn(&QueryAst) -> QueryAst>,
) {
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
        match transform {
            Some(f) => write_query_ast(w, &f(&cte.base)),
            None => write_query_ast(w, &cte.base),
        }
        if let Some((union_all, step)) = &cte.recursive_step {
            w.push_str(if *union_all {
                "\nUNION ALL\n"
            } else {
                "\nUNION\n"
            });
            match transform {
                Some(f) => write_query_ast(w, &f(step)),
                None => write_query_ast(w, step),
            }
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
    w.write_sep(&stmt.ctes, ",\n", |w, cte| write_cte_def(w, cte, None));

    w.push_str("\n");
    write_query_ast(w, &stmt.main);
    w.cte_names.truncate(prev_cte_len);
}

/// Compile a `WITH [RECURSIVE] ... <main_select>` composed query from ASTs.
pub fn compile_with_ctes(stmt: &WithStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_with_ctes(&mut w, stmt);
    let mut q = w.finish();
    q.is_retry_safe = crate::refs::is_with_retry_safe(stmt);
    q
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
    Truncate(Box<TruncateStmt>),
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
        QueryAst::Truncate(stmt) => write_truncate(w, stmt),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn write_query_ast_emits_truncate() {
        let mut w = SqlWriter::new(None);
        write_query_ast(
            &mut w,
            &QueryAst::Truncate(Box::new(TruncateStmt {
                schema: Some("pg_temp".into()),
                table: "stage_buf".into(),
                tag: None,
            })),
        );
        assert_eq!(w.finish().sql, "TRUNCATE TABLE pg_temp.stage_buf");
    }
}
