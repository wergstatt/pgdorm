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
mod compose_cti;
mod compose_dml;
mod compose_lateral;
pub mod ddl;
pub mod ddl_expr;
mod ddl_literal;
pub mod ddl_ops;
pub mod emit;
mod expr;
mod layout;
pub mod writer;

pub use ast::{
    validate_func_name, BinOp, DeleteStmt, Expr, FrameBound, FrameUnits, FromTable, GroupByItem,
    InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, JoinClause, JoinCondition,
    JoinKind, LockMode, MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt,
    OnConflict, OnConflictAction, OrderBy, ReturningItem, RowLock, RowLockWait, SelectColumn,
    SelectItem, SelectStmt, UnnestTable, UpdateStmt, UpdateValue, WindowFrame, WindowSpec,
};
pub use compose::{
    compile_cti_insert, compile_insert_subtype, compile_lateral_jsonb, compile_set_op,
    compile_with_ctes, format_chunked_jsonb_object, CteCycle, CteDef, CteMaterialized, CteSearch,
    CtiInsertStep, CtiInsertStmt, InsertSubtypeStmt, LateralJsonbStmt, QueryAst, SearchOrder,
    SetOpKind, SetOpStmt, WithStmt, MAX_JSONB_OBJECT_FIELDS,
};
pub use ddl::compile_create_table;
pub use ddl_expr::{compile_ddl_expr, compile_plpgsql_expr};
pub use ddl_ops::{
    compile_create_extension, compile_ddl, DdlColumn, DdlFk, DdlStmt, GrantScope,
    IdentitySeqOptions,
};
pub use emit::{
    compile_delete, compile_explain, compile_insert, compile_insert_from_select,
    compile_insert_many, compile_merge, compile_raw, compile_select, compile_type_table_prune,
    compile_type_table_seed, compile_update, wrap_server_json,
};
pub use writer::CompiledQuery;

#[cfg(test)]
mod writer_tests {
    use pgdorm_ir::PgType;

    use crate::writer::{compute_shape_hash, SqlWriter};

    #[test]
    fn shape_hash_is_deterministic_and_type_sensitive() {
        let h1 = compute_shape_hash("SELECT $1", &[PgType::Int4]);
        let h2 = compute_shape_hash("SELECT $1", &[PgType::Int4]);
        let h3 = compute_shape_hash("SELECT $1", &[PgType::Int8]);
        assert_eq!(h1, h2);
        assert_ne!(h1, h3);
        assert_eq!(
            compute_shape_hash(
                "SELECT \"t_id\", \"name\"\nFROM \"t\"\nWHERE \"t_id\" = $1",
                &[PgType::Int8],
            ),
            0xf85e_89a5_8da1_c52f,
        );
    }

    #[test]
    #[should_panic(expected = "invalid func name")]
    fn write_expr_rejects_invalid_func_name_at_runtime() {
        let mut w = SqlWriter::new(None);
        let bad = crate::ast::Expr::Func {
            name: "bad; DROP TABLE users".into(),
            args: vec![],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        };
        w.write_expr(&bad, 0, false);
    }
}
