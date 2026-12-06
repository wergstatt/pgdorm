//! DML statement AST nodes (`INSERT`, `INSERT ... SELECT`, `UPDATE`, `DELETE`, `MERGE`, `ON CONFLICT`).

use pgdorm_ir::{PgType, Value};

use crate::ast::{sql_enum, Expr, SelectStmt};
use crate::compose::QueryAst;

/// Projection item inside a `RETURNING` clause (including PG 18 `OLD` / `NEW`!).
#[derive(Debug, Clone, PartialEq)]
pub enum ReturningItem {
    Column(String),
    /// `qualifier.column`: a joined-table subtype's ancestor column next to `FROM` / `USING`.
    Qualified(String, String),
    Old(String),
    New(String),
    Expr {
        expr: Expr,
        alias: Option<String>,
    },
}

sql_enum! {
    /// Row locking clause for PG 19 `ON CONFLICT DO SELECT FOR ...`.
    pub enum LockMode {
        ForUpdate => "FOR UPDATE",
        ForNoKeyUpdate => "FOR NO KEY UPDATE",
        ForShare => "FOR SHARE",
        ForKeyShare => "FOR KEY SHARE",
    }
}

/// PostgreSQL `ON CONFLICT` action (`DO NOTHING`, `DO UPDATE`, and PG 19 `DO SELECT`).
#[allow(clippy::large_enum_variant)]
#[derive(Debug, Clone, PartialEq)]
pub enum OnConflictAction {
    DoNothing,
    DoUpdate {
        sets: Vec<(String, UpdateValue)>,
        where_clause: Option<Expr>,
    },
    /// PostgreSQL 19+: `DO SELECT [FOR UPDATE|...]` atomic get-or-create!
    DoSelect {
        lock: Option<LockMode>,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub struct OnConflict {
    pub target_columns: Vec<String>,
    pub action: OnConflictAction,
}

/// Value bound in an `INSERT` column: either a binary bind parameter or a typed `currval(...)`
/// reference for 1-RTT pipelined parent->child inserts.
#[derive(Debug, Clone, PartialEq)]
pub enum InsertValue {
    Param(Value, PgType),
    ParamSlot(String, PgType),
    Currval {
        schema: Option<String>,
        table: String,
        column: String,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub struct InsertStmt {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub values: Vec<InsertValue>,
    pub on_conflict: Option<OnConflict>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct InsertManyStmt {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub column_types: Vec<PgType>,
    /// Columnar arrays: `column_arrays[col_idx][row_idx]`.
    pub column_arrays: Vec<Vec<Value>>,
    /// Optional per-column mixed-default info: `Some((provided_per_row, default_sql_expr))`.
    /// When empty, every cell is explicitly provided.
    pub column_defaults: Vec<Option<(Vec<bool>, Option<String>)>>,
    pub on_conflict: Option<OnConflict>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct InsertFromSelectStmt {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub source: QueryAst,
    pub on_conflict: Option<OnConflict>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

/// Table or CTE relation referenced in `UPDATE ... FROM` or `DELETE ... USING`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FromTable {
    pub schema: Option<String>,
    pub table: String,
    pub alias: Option<String>,
    pub is_cte_ref: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub enum UpdateValue {
    Param(Value, PgType),
    Expr(Expr),
}

#[derive(Debug, Clone, PartialEq)]
pub struct UpdateStmt {
    pub schema: Option<String>,
    pub table: String,
    pub sets: Vec<(String, UpdateValue)>,
    pub from: Vec<FromTable>,
    pub filter: Option<Expr>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DeleteStmt {
    pub schema: Option<String>,
    pub table: String,
    pub using: Vec<FromTable>,
    pub filter: Option<Expr>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

/// Action inside a PostgreSQL `MERGE ... WHEN [NOT] MATCHED THEN ...` clause.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MergeAction {
    /// `UPDATE SET "tcol" = s."scol", ...`
    Update {
        sets: Vec<(String, String)>,
    },
    /// `INSERT ("tcol", ...) VALUES (s."scol", ...)`
    Insert {
        columns: Vec<(String, String)>,
    },
    Delete,
    DoNothing,
}

#[derive(Debug, Clone, PartialEq)]
pub struct MergeClause {
    pub matched: bool,
    pub action: MergeAction,
}

/// Projection item inside PG 17/18 `MERGE ... RETURNING` (incl. `merge_action()`, `OLD`, `NEW`).
#[derive(Debug, Clone, PartialEq)]
pub enum MergeReturningItem {
    MergeAction,
    TargetCol(String),
    Old(String),
    New(String),
    Expr {
        expr: Expr,
        alias: Option<String>,
    },
}

/// Source relation for PostgreSQL `MERGE ... USING <source> AS s` (O5).
#[derive(Debug, Clone, PartialEq)]
pub enum MergeSource {
    Table {
        schema: Option<String>,
        table: String,
        is_temp: bool,
    },
    Unnest {
        columns: Vec<String>,
        column_types: Vec<PgType>,
        column_arrays: Vec<Vec<Value>>,
    },
    Select(Box<SelectStmt>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct MergeStmt {
    pub target_schema: Option<String>,
    pub target_table: String,
    pub source: MergeSource,
    pub on: Vec<(String, String)>,
    pub target_filter: Option<Expr>,
    pub clauses: Vec<MergeClause>,
    pub returning: Vec<MergeReturningItem>,
    pub tag: Option<String>,
}
