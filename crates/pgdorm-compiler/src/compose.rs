//! Composed PostgreSQL queries: AST-composed CTEs (`WITH` / `WITH RECURSIVE`), set operations
//! (`UNION`/`INTERSECT`/`EXCEPT`), plus re-exports for `LATERAL` JSONB and CTI writable CTEs.

use pgdorm_ir::{PgType, Value};

use crate::ast::{sql_enum, OrderBy};
use crate::ddl::quote_ident;
use crate::writer::{CompiledQuery, OrderQualify, SqlWriter};

pub use crate::compose_cti::{
    compile_cti_insert, compile_insert_subtype, CtiInsertStep, CtiInsertStmt, InsertSubtypeStmt,
};
pub(crate) use crate::compose_dml::write_query_ast;
pub use crate::compose_dml::QueryAst;
pub use crate::compose_lateral::{
    compile_lateral_jsonb, format_chunked_jsonb_object, LateralJsonbStmt, MAX_JSONB_OBJECT_FIELDS,
};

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
}

/// Compile a `WITH [RECURSIVE] ... <main_select>` composed query from ASTs.
pub fn compile_with_ctes(stmt: &WithStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_with_ctes(&mut w, stmt);
    w.finish()
}
