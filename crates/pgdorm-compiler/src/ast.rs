//! Concrete, cloneable PostgreSQL expression and statement AST.

use pgdorm_ir::{PgType, Value};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum BinOp {
    Eq,
    Ne,
    IsDistinctFrom,
    IsNotDistinctFrom,
    Lt,
    Le,
    Gt,
    Ge,
    Like,
    NotLike,
    ILike,
    And,
    Or,
    Overlaps,
    Contains,
    Concat,
    JsonGet,
    JsonText,
    JsonPath,
    JsonHasKey,
    JsonPathExists,
    Add,
    Sub,
    Mul,
    Div,
    Mod,
}

impl BinOp {
    pub const fn as_sql(self) -> &'static str {
        match self {
            BinOp::Eq => "=",
            BinOp::Ne => "<>",
            BinOp::IsDistinctFrom => "IS DISTINCT FROM",
            BinOp::IsNotDistinctFrom => "IS NOT DISTINCT FROM",
            BinOp::Lt => "<",
            BinOp::Le => "<=",
            BinOp::Gt => ">",
            BinOp::Ge => ">=",
            BinOp::Like => "LIKE",
            BinOp::NotLike => "NOT LIKE",
            BinOp::ILike => "ILIKE",
            BinOp::And => "AND",
            BinOp::Or => "OR",
            BinOp::Overlaps => "&&",
            BinOp::Contains => "@>",
            BinOp::Concat => "||",
            BinOp::JsonGet => "->",
            BinOp::JsonText => "->>",
            BinOp::JsonPath => "#>",
            BinOp::JsonHasKey => "?",
            BinOp::JsonPathExists => "@?",
            BinOp::Add => "+",
            BinOp::Sub => "-",
            BinOp::Mul => "*",
            BinOp::Div => "/",
            BinOp::Mod => "%",
        }
    }

    pub const fn precedence(self) -> u8 {
        match self {
            BinOp::Or => 1,
            BinOp::And => 2,
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => 3,
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => 4,
            BinOp::Like | BinOp::NotLike | BinOp::ILike => 5,
            BinOp::Overlaps
            | BinOp::Contains
            | BinOp::Concat
            | BinOp::JsonGet
            | BinOp::JsonText
            | BinOp::JsonPath
            | BinOp::JsonHasKey
            | BinOp::JsonPathExists => 6,
            BinOp::Add | BinOp::Sub => 7,
            BinOp::Mul | BinOp::Div | BinOp::Mod => 8,
        }
    }

    /// Comparison operators in PostgreSQL are non-associative (`(a = b) = c` requires parens).
    pub const fn is_non_associative(self) -> bool {
        matches!(
            self,
            BinOp::Eq
                | BinOp::Ne
                | BinOp::Lt
                | BinOp::Le
                | BinOp::Gt
                | BinOp::Ge
                | BinOp::IsDistinctFrom
                | BinOp::IsNotDistinctFrom
        )
    }
}

/// Validate a PostgreSQL function name as 1 or 2 dot-separated ASCII SQL identifiers.
pub fn validate_func_name(name: &str) -> Result<(), String> {
    if name.is_empty() {
        return Err("SQL function name must be non-empty".into());
    }
    let parts: Vec<&str> = name.split('.').collect();
    if parts.len() > 2 {
        return Err(format!(
            "Invalid SQL function name {name:?}: expected `func` or `schema.func`"
        ));
    }
    for part in parts {
        let mut chars = part.chars();
        let Some(first) = chars.next() else {
            return Err(format!("Invalid SQL function name {name:?}: empty segment"));
        };
        if !(first.is_ascii_alphabetic() || first == '_') {
            return Err(format!(
                "Invalid SQL function identifier {name:?}: must start with ASCII letter or `_`"
            ));
        }
        if !chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$') {
            return Err(format!(
                "Invalid SQL function identifier {name:?}: contains forbidden characters"
            ));
        }
    }
    Ok(())
}

/// Window frame unit (`ROWS` | `RANGE` | `GROUPS`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum FrameUnits {
    Rows,
    Range,
    Groups,
}

impl FrameUnits {
    pub const fn as_sql(self) -> &'static str {
        match self {
            FrameUnits::Rows => "ROWS",
            FrameUnits::Range => "RANGE",
            FrameUnits::Groups => "GROUPS",
        }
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

/// Optional PostgreSQL window frame exclusion clause.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum FrameExclude {
    CurrentRow,
    Group,
    Ties,
    NoOthers,
}

impl FrameExclude {
    pub const fn as_sql(self) -> &'static str {
        match self {
            FrameExclude::CurrentRow => "EXCLUDE CURRENT ROW",
            FrameExclude::Group => "EXCLUDE GROUP",
            FrameExclude::Ties => "EXCLUDE TIES",
            FrameExclude::NoOthers => "EXCLUDE NO OTHERS",
        }
    }
}

/// Typed PostgreSQL window frame specification (replaces raw SQL frame strings).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct WindowFrame {
    pub units: FrameUnits,
    pub start: FrameBound,
    pub end: Option<FrameBound>,
    pub exclude: Option<FrameExclude>,
}

/// PG 19+ window function null treatment (`IGNORE NULLS` / `RESPECT NULLS`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum NullTreatment {
    IgnoreNulls,
    RespectNulls,
}

impl NullTreatment {
    pub const fn as_sql(self) -> &'static str {
        match self {
            NullTreatment::IgnoreNulls => "IGNORE NULLS",
            NullTreatment::RespectNulls => "RESPECT NULLS",
        }
    }
}

/// Window specification for `OVER (PARTITION BY ... ORDER BY ... <frame>)`.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowSpec {
    pub partition_by: Vec<Expr>,
    pub order_by: Vec<OrderBy>,
    pub frame: Option<WindowFrame>,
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
    /// Wildcard `*` for `COUNT(*)`.
    Star,
    /// Row-value tuple `(a, b)` for index-backed keyset pagination `(a, b) > ($1, $2)`.
    Tuple(Vec<Expr>),
    /// Explicit PostgreSQL type cast (`CAST(expr AS pg_type)`).
    Cast {
        expr: Box<Expr>,
        pg_type: PgType,
    },
    /// Excluded row column reference inside `ON CONFLICT DO UPDATE` (`EXCLUDED."col"`).
    Excluded(String),
    /// Aggregate, scalar, or window function call with optional `FILTER`, `IGNORE NULLS`, `OVER`.
    Func {
        name: String,
        args: Vec<Expr>,
        distinct: bool,
        filter: Option<Box<Expr>>,
        null_treatment: Option<NullTreatment>,
        over: Option<WindowSpec>,
    },
}

/// Projection item inside a `RETURNING` clause (including PG 18 `OLD` / `NEW`!).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReturningItem {
    Column(String),
    Old(String),
    New(String),
}

/// Row locking clause for PG 19 `ON CONFLICT DO SELECT FOR ...`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum LockMode {
    ForUpdate,
    ForNoKeyUpdate,
    ForShare,
    ForKeyShare,
}

impl LockMode {
    pub const fn as_sql(self) -> &'static str {
        match self {
            LockMode::ForUpdate => "FOR UPDATE",
            LockMode::ForNoKeyUpdate => "FOR NO KEY UPDATE",
            LockMode::ForShare => "FOR SHARE",
            LockMode::ForKeyShare => "FOR KEY SHARE",
        }
    }
}

/// PostgreSQL `ON CONFLICT` action (`DO NOTHING`, `DO UPDATE`, and PG 19 `DO SELECT`).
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

#[derive(Debug, Clone, PartialEq)]
pub struct OrderBy {
    pub table: Option<String>,
    pub column: String,
    pub descending: bool,
    pub nulls_last: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum JoinKind {
    Inner,
    Left,
}

impl JoinKind {
    pub const fn as_sql(self) -> &'static str {
        match self {
            JoinKind::Inner => "INNER JOIN",
            JoinKind::Left => "LEFT JOIN",
        }
    }
}

/// Join predicate: prefers PostgreSQL `USING ("col", ...)` for symmetric natural/composite keys.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum JoinCondition {
    Using(Vec<String>),
    /// `(left_table, left_col, right_table, right_col)`
    On(Vec<(String, String, String, String)>),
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
pub struct JoinClause {
    pub kind: JoinKind,
    pub schema: Option<String>,
    pub table: String,
    pub alias: Option<String>,
    pub condition: JoinCondition,
    pub extra_filter: Option<Expr>,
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
}

#[derive(Debug, Clone, PartialEq)]
pub struct SelectStmt {
    pub schema: Option<String>,
    pub table: String,
    pub table_alias: Option<String>,
    pub is_cte_ref: bool,
    pub items: Vec<SelectItem>,
    pub joins: Vec<JoinClause>,
    pub filter: Option<Expr>,
    pub group_by: Vec<GroupByItem>,
    pub having: Option<Expr>,
    pub qualify: Option<Expr>,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub for_lock: Option<RowLock>,
    pub tag: Option<String>,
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
pub enum UpdateValue {
    Param(Value, PgType),
    Expr(Expr),
}

#[derive(Debug, Clone, PartialEq)]
pub struct UpdateStmt {
    pub schema: Option<String>,
    pub table: String,
    pub sets: Vec<(String, UpdateValue)>,
    pub filter: Option<Expr>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DeleteStmt {
    pub schema: Option<String>,
    pub table: String,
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
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MergeReturningItem {
    MergeAction,
    TargetCol(String),
    Old(String),
    New(String),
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
