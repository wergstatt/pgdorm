//! Deterministic PostgreSQL SQL compiler, AST, and `ShapeHash` cache keys.
#![cfg_attr(
    test,
    allow(
        clippy::unwrap_used,
        clippy::cognitive_complexity,
        clippy::too_many_lines
    )
)]

pub mod ast;
mod ast_dml;
mod ast_ops;
pub mod compose;
mod compose_dml;
pub mod ddl;
pub mod ddl_expr;
mod ddl_literal;
pub mod ddl_ops;
pub mod emit;
mod expr;
pub mod writer;

pub use ast::{
    validate_func_name, BinOp, DeleteStmt, Expr, FrameBound, FrameUnits, FromTable, GroupByItem,
    InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, JoinClause, JoinCondition,
    JoinKind, LockMode, MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt,
    OnConflict, OnConflictAction, OrderBy, ReturningItem, RowLock, RowLockWait, SelectColumn,
    SelectItem, SelectStmt, UpdateStmt, UpdateValue, WindowFrame, WindowSpec,
};
pub use compose::{
    compile_cti_insert, compile_insert_subtype, compile_lateral_jsonb, compile_set_op,
    compile_with_ctes, format_chunked_jsonb_object, CteCycle, CteDef, CteMaterialized, CteSearch,
    CtiInsertStep, CtiInsertStmt, InsertSubtypeStmt, LateralJsonbStmt, QueryAst, SearchOrder,
    SetOpKind, SetOpStmt, WithStmt, MAX_JSONB_OBJECT_FIELDS,
};
pub use ddl::compile_create_table;
pub use ddl_expr::compile_ddl_expr;
pub use ddl_ops::{compile_create_extension, compile_ddl, DdlColumn, DdlFk, DdlStmt, GrantScope};
pub use emit::{
    compile_delete, compile_explain, compile_insert, compile_insert_from_select,
    compile_insert_many, compile_merge, compile_raw, compile_select, compile_type_table_prune,
    compile_type_table_seed, compile_update, wrap_server_json,
};
pub use writer::CompiledQuery;
