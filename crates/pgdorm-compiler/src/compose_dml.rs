//! Composable query AST enum supporting both read (`SELECT` / set-op / `WITH`) and writable-CTE
//! DML (`INSERT` / `INSERT ... SELECT` / `UPDATE` / `DELETE`) bodies within one `SqlWriter`.

use crate::ast::{DeleteStmt, InsertFromSelectStmt, InsertStmt, SelectStmt, UpdateStmt};
use crate::compose::{write_set_op, write_with_ctes, SetOpStmt, WithStmt};
use crate::emit::{
    write_delete, write_insert, write_insert_from_select, write_select, write_update,
};
use crate::writer::SqlWriter;

/// Composable query AST emitted into a single `SqlWriter` with structural `$1..$N` numbering.
#[derive(Debug, Clone, PartialEq)]
pub enum QueryAst {
    Select(Box<SelectStmt>),
    SetOp(Box<SetOpStmt>),
    With(Box<WithStmt>),
    Insert(Box<InsertStmt>),
    InsertFromSelect(Box<InsertFromSelectStmt>),
    Update(Box<UpdateStmt>),
    Delete(Box<DeleteStmt>),
}

pub(crate) fn write_query_ast(w: &mut SqlWriter, ast: &QueryAst) {
    match ast {
        QueryAst::Select(stmt) => write_select(w, stmt),
        QueryAst::SetOp(stmt) => write_set_op(w, stmt),
        QueryAst::With(stmt) => write_with_ctes(w, stmt),
        QueryAst::Insert(stmt) => write_insert(w, stmt),
        QueryAst::InsertFromSelect(stmt) => write_insert_from_select(w, stmt),
        QueryAst::Update(stmt) => write_update(w, stmt),
        QueryAst::Delete(stmt) => write_delete(w, stmt),
    }
}
