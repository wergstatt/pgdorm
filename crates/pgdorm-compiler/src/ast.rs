//! Concrete, cloneable PostgreSQL expression and statement AST.

use pgdorm_ir::{PgType, Value};

macro_rules! sql_enum {
    (
        $(#[$meta:meta])*
        pub enum $name:ident {
            $($variant:ident => $sql:literal),* $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum $name {
            $($variant,)*
        }

        impl $name {
            pub const fn as_sql(self) -> &'static str {
                match self {
                    $($name::$variant => $sql,)*
                }
            }
        }
    };
}
pub(crate) use sql_enum;

pub use crate::ast_ops::{validate_func_name, BinOp, ExtractField, FuncName};

sql_enum! {
    /// Window frame unit (`ROWS` | `RANGE` | `GROUPS`).
    pub enum FrameUnits {
        Rows => "ROWS",
        Range => "RANGE",
        Groups => "GROUPS",
    }
}

/// Typed window frame boundary (`UNBOUNDED PRECEDING`, `n PRECEDING`, `CURRENT ROW`, ...).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum FrameBound {
    UnboundedPreceding,
    Preceding(u64),
    CurrentRow,
    Following(u64),
    UnboundedFollowing,
}

/// Typed PostgreSQL window frame specification (replaces raw SQL frame strings).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct WindowFrame {
    pub units: FrameUnits,
    pub start: FrameBound,
    pub end: Option<FrameBound>,
}

/// Window specification for `OVER (PARTITION BY ... ORDER BY ... <frame>)`.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowSpec {
    pub partition_by: Vec<Expr>,
    pub order_by: Vec<OrderBy>,
    pub frame: Option<WindowFrame>,
}

/// PostgreSQL function / aggregate / window function call expression.
#[derive(Debug, Clone, PartialEq)]
pub struct FuncExpr {
    pub name: FuncName,
    pub args: Vec<Expr>,
    pub distinct: bool,
    pub order_by: Vec<OrderBy>,
    pub within_group: Vec<OrderBy>,
    pub filter: Option<Box<Expr>>,
    pub over: Option<WindowSpec>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Expr {
    Column {
        table: Option<String>,
        name: String,
    },
    Param {
        value: Value,
        pg_type: PgType,
    },
    /// Named placeholder for compile-once / bind-many prepared queries (E7).
    ParamSlot {
        name: String,
        pg_type: PgType,
    },
    Binary {
        left: Box<Expr>,
        op: BinOp,
        right: Box<Expr>,
    },
    /// PostgreSQL-native `expr = ANY($N::T[])` (O(1) `pg_stat_statements` cardinality!).
    EqAny {
        expr: Box<Expr>,
        elem_type: PgType,
        values: Vec<Value>,
    },
    /// Named placeholder variant of `EqAny` for prepared queries (`expr = ANY($N::T[])`).
    EqAnySlot {
        expr: Box<Expr>,
        name: String,
        elem_type: PgType,
    },
    /// PostgreSQL-native `expr <> ALL($N::T[])` (O(1) `pg_stat_statements` cardinality!).
    NeAll {
        expr: Box<Expr>,
        elem_type: PgType,
        values: Vec<Value>,
    },
    Between {
        expr: Box<Expr>,
        low: Box<Expr>,
        high: Box<Expr>,
        negated: bool,
    },
    IsBool {
        expr: Box<Expr>,
        expected: bool,
        negated: bool,
    },
    Case {
        whens: Vec<(Expr, Expr)>,
        else_expr: Option<Box<Expr>>,
    },
    Exists {
        subquery: Box<SelectStmt>,
        negated: bool,
    },
    InSubquery {
        expr: Box<Expr>,
        subquery: Box<SelectStmt>,
        negated: bool,
    },
    ScalarSubquery(Box<SelectStmt>),
    Collate {
        expr: Box<Expr>,
        collation: String,
    },
    AtTimeZone {
        expr: Box<Expr>,
        tz: Box<Expr>,
    },
    IsNull(Box<Expr>),
    IsNotNull(Box<Expr>),
    Not(Box<Expr>),
    Star,
    Tuple(Vec<Expr>),
    Cast {
        expr: Box<Expr>,
        pg_type: PgType,
    },
    Extract {
        field: ExtractField,
        source: Box<Expr>,
    },
    Excluded(String),
    TableRow(String),
    Func(Box<FuncExpr>),
}

pub use crate::ast_dml::{
    DeleteStmt, FromTable, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, LockMode,
    MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt, OnConflict,
    OnConflictAction, ReturningItem, UpdateStmt, UpdateValue,
};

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
        Inner => "JOIN",
        Left => "LEFT JOIN",
        Right => "RIGHT JOIN",
        Full => "FULL JOIN",
        Cross => "CROSS JOIN",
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
    pub lateral_subquery: Option<Box<crate::compose_dml::QueryAst>>,
    pub unnest: Option<UnnestTable>,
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
#[derive(Debug, Clone, PartialEq)]
pub struct SelectStmt {
    pub schema: Option<String>,
    pub table: String,
    pub table_alias: Option<String>,
    pub is_cte_ref: bool,
    pub unnest_from: Option<UnnestTable>,
    pub items: Vec<SelectItem>,
    pub joins: Vec<JoinClause>,
    pub filter: Option<Expr>,
    pub group_by: Vec<GroupByItem>,
    pub having: Option<Expr>,
    pub qualify: Option<Expr>,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub offset: Option<i64>,
    pub for_lock: Option<RowLock>,
    pub tag: Option<String>,
}
