//! `SELECT`, join, grouping, ordering, and row-locking AST nodes.

use pgdorm_ir::{PgType, Value};

use crate::compose::QueryAst;

use super::{sql_enum, Expr, FuncExpr, LockMode};

#[derive(Debug, Clone, PartialEq)]
pub struct OrderBy {
    pub table: Option<String>,
    pub column: String,
    pub descending: bool,
    pub nulls_first: bool,
    pub nulls_last: bool,
    pub expr: Option<Expr>,
}
sql_enum! {
    pub enum JoinKind {
        Inner => ("inner", "JOIN"),
        Left => ("left", "LEFT JOIN"),
        Right => ("right", "RIGHT JOIN"),
        Full => ("full", "FULL JOIN"),
        Cross => ("cross", "CROSS JOIN"),
    }
}
/// Join predicate: prefers PostgreSQL `USING ("col", ...)` for symmetric natural/composite keys.
#[derive(Debug, Clone, PartialEq)]
pub enum JoinCondition {
    Using(Vec<String>),
    /// `(left_table, left_col, right_table, right_col)`
    On(Vec<(String, String, String, String)>),
    OnExpr(Expr),
    None,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum RowLockWait {
    Wait,
    Nowait,
    SkipLocked,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RowLock {
    pub mode: LockMode,
    pub of_tables: Vec<String>,
    pub wait: RowLockWait,
}

#[derive(Debug, Clone, PartialEq)]
pub enum GroupByItem {
    Expr(Expr),
    Rollup(Vec<Expr>),
    Cube(Vec<Expr>),
    GroupingSets(Vec<Vec<Expr>>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct UnnestTable {
    pub alias: String,
    pub columns: Vec<String>,
    pub column_types: Vec<PgType>,
    pub column_arrays: Vec<Vec<Value>>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct JoinClause {
    pub kind: JoinKind,
    pub schema: Option<String>,
    pub table: String,
    pub alias: Option<String>,
    pub condition: JoinCondition,
    pub extra_filter: Option<Expr>,
    pub lateral_subquery: Option<Box<QueryAst>>,
    pub unnest: Option<UnnestTable>,
    pub origin: Option<JoinOrigin>,
}

/// Transparent provenance metadata for ORM-synthesized joins.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum JoinOrigin {
    Include,
    IncludeDecorrelated,
    AsofJoin,
    KnnJoin,
}

impl JoinOrigin {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Include => "include",
            Self::IncludeDecorrelated => "include_decorrelated",
            Self::AsofJoin => "asof_join",
            Self::KnnJoin => "knn_join",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "include" => Some(Self::Include),
            "include_decorrelated" => Some(Self::IncludeDecorrelated),
            "asof_join" => Some(Self::AsofJoin),
            "knn_join" => Some(Self::KnnJoin),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SelectColumn {
    pub table: Option<String>,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq)]
pub enum SelectItem {
    Column(SelectColumn),
    Expr { expr: Expr, alias: Option<String> },
    Distinct(Vec<Expr>),
}
/// Table-valued `FROM` source for a `SELECT` statement (e.g. `FROM func(...) AS alias`).
#[derive(Debug, Clone, PartialEq)]
pub enum FromSource {
    Function { func: FuncExpr, alias: String },
}

#[derive(Debug, Clone, PartialEq)]
pub struct SelectStmt {
    pub schema: Option<String>,
    pub table: String,
    pub table_alias: Option<String>,
    pub is_cte_ref: bool,
    pub unnest_from: Option<UnnestTable>,
    pub from_source: Option<FromSource>,
    pub items: Vec<SelectItem>,
    pub joins: Vec<JoinClause>,
    pub filter: Option<Expr>,
    pub group_by: Vec<GroupByItem>,
    pub having: Option<Expr>,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub offset: Option<i64>,
    pub for_lock: Option<RowLock>,
    pub tag: Option<String>,
}
