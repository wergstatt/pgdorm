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
pub mod compose;
pub mod coverage;
pub mod ddl;
pub mod ddl_expr;
pub mod ddl_ops;
pub mod emit;
pub mod error;
mod expr;
mod layout;
pub mod refs;
mod visit;
pub mod writer;

pub use ast::{
    validate_func_name, BinOp, DeleteStmt, DmlOrigin, Expr, ExprOrigin, ExtractField, FrameBound,
    FrameUnits, FromSource, FromTable, FuncExpr, FuncName, GroupByItem, InsertFromSelectStmt,
    InsertManyStmt, InsertStmt, InsertValue, JoinClause, JoinCondition, JoinKind, JoinOrigin,
    LockMode, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, OnConflict, OnConflictAction, OrderBy, ReturningItem, RowLock, RowLockWait,
    SelectColumn, SelectItem, SelectStmt, SqlKeyword, TableFilterKind, TruncateStmt, UnnestTable,
    UpdateStmt, UpdateValue, WindowFrame, WindowSpec,
};
pub use compose::{
    compile_set_op, compile_with_ctes, flatten_with_stmt, CteCycle, CteDef, CteMaterialized,
    CteSearch, QueryAst, SearchOrder, SetOpKind, SetOpStmt, WithStmt,
};
pub use coverage::{
    check_probe_safety, check_probe_safety_with_schema, compile_coverage_probe,
    compile_coverage_probe_with_slots, finalize_probe_hits, is_deceptive_stable_builtin,
    is_session_mutating_builtin, lookup_builtin, BuiltinFuncMeta, BuiltinKind, BuiltinVolatility,
    CoverageProbe, NullabilityRule, ProbeSkipReason, ProbeTiming, ResultDerivedRule,
    SchemaNullability, SqlBranchKind, SqlBranchSpec, BUILTIN_FUNC_TABLE, DECEPTIVE_STABLE_BUILTINS,
    SESSION_MUTATING_BUILTINS,
};
pub use ddl::compile_create_table;
pub use ddl_expr::{
    collect_policy_subqueries, compile_ddl_expr, compile_policy_expr, PolicySubqueryRef,
};
pub use ddl_ops::{
    compile_create_extension, compile_ddl, compile_ddl_checked, compile_rbac_ddl, CreatePolicySpec,
    DdlColumn, DdlFk, DdlStmt,
};
pub use emit::{
    compile_delete, compile_explain, compile_explain_opts, compile_insert,
    compile_insert_from_select, compile_insert_many, compile_lock_table, compile_merge,
    compile_raw, compile_select, compile_truncate, compile_type_table_prune,
    compile_type_table_seed, compile_update, validate_on_conflict, wrap_server_json, TableLockMode,
};
pub use error::CompileError;
pub use refs::{
    is_query_ast_retry_safe, query_referenced_functions, query_unknown_func_names,
    referenced_columns, referenced_functions,
};
pub use writer::CompiledQuery;

#[cfg(test)]
mod writer_tests {
    use pgdorm_ir::PgType;

    use crate::writer::compute_shape_hash;
    use crate::{CompileError, FuncName};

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
    fn func_name_rejects_invalid_identifiers_at_construction() {
        assert!(matches!(
            FuncName::parse("bad; DROP TABLE users"),
            Err(CompileError::InvalidFuncName { .. })
        ));
        assert!(matches!(
            FuncName::parse(""),
            Err(CompileError::EmptyFuncName)
        ));
    }
}
