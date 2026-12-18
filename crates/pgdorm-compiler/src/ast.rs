//! Concrete, cloneable PostgreSQL expression and statement AST.

use pgdorm_ir::{PgType, Value};

use crate::compose::QueryAst;
use crate::error::CompileError;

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
    (
        $(#[$meta:meta])*
        pub enum $name:ident {
            $($variant:ident => ($key:literal, $sql:literal)),* $(,)?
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

            pub fn from_key(key: &str) -> Option<Self> {
                match key {
                    $($key => Some($name::$variant),)*
                    _ => None,
                }
            }
        }
    };
}
pub(crate) use sql_enum;

sql_enum! {
    /// Window frame unit (`ROWS` | `RANGE` | `GROUPS`).
    pub enum FrameUnits {
        Rows => ("rows", "ROWS"),
        Range => ("range", "RANGE"),
        Groups => ("groups", "GROUPS"),
    }
}

/// Typed window frame boundary (`UNBOUNDED PRECEDING`, `n PRECEDING`, `$1 PRECEDING`, `CURRENT ROW`, ...).
#[derive(Debug, Clone, PartialEq)]
pub enum FrameBound {
    UnboundedPreceding,
    Preceding(u64),
    PrecedingValue(Value, PgType),
    CurrentRow,
    Following(u64),
    FollowingValue(Value, PgType),
    UnboundedFollowing,
}

/// Typed PostgreSQL window frame specification (replaces raw SQL frame strings).
#[derive(Debug, Clone, PartialEq)]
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

/// Sub-kind for table-scoped syntactic filters (`default_filter` vs STI discriminator).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TableFilterKind {
    DefaultFilter,
    StiDiscriminator,
}

impl TableFilterKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::DefaultFilter => "default_filter",
            Self::StiDiscriminator => "sti_discriminator",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "default_filter" => Some(Self::DefaultFilter),
            "sti_discriminator" => Some(Self::StiDiscriminator),
            _ => None,
        }
    }
}

/// Transparent provenance metadata for ORM-synthesized expressions (invisible to SQL/ShapeHash).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ExprOrigin {
    TableFilter {
        table_key: String,
        kind: TableFilterKind,
    },
    SeekCursor,
    SemiJoinCorrelation,
    OptimisticLock,
    ShortcutPkMatch,
}

impl ExprOrigin {
    pub const fn as_str(&self) -> &'static str {
        match self {
            Self::TableFilter { kind, .. } => kind.as_str(),
            Self::SeekCursor => "seek_cursor",
            Self::SemiJoinCorrelation => "semi_join_correlation",
            Self::OptimisticLock => "optimistic_lock",
            Self::ShortcutPkMatch => "shortcut_pk_match",
        }
    }

    pub fn rollup_key(&self) -> Option<String> {
        match self {
            Self::TableFilter { table_key, kind } => {
                Some(format!("table_filter:{table_key}:{}", kind.as_str()))
            }
            _ => None,
        }
    }
}

/// Transparent provenance metadata for ORM-synthesized joins.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum JoinOrigin {
    Include,
    AsofJoin,
    KnnJoin,
}

impl JoinOrigin {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Include => "include",
            Self::AsofJoin => "asof_join",
            Self::KnnJoin => "knn_join",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "include" => Some(Self::Include),
            "asof_join" => Some(Self::AsofJoin),
            "knn_join" => Some(Self::KnnJoin),
            _ => None,
        }
    }
}

/// Transparent provenance metadata for ORM-synthesized DML statements.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DmlOrigin {
    ShortcutUpdateByPk,
    OptimisticLockUpdate,
}

impl DmlOrigin {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ShortcutUpdateByPk => "shortcut_update_by_pk",
            Self::OptimisticLockUpdate => "optimistic_lock_update",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "shortcut_update_by_pk" => Some(Self::ShortcutUpdateByPk),
            "optimistic_lock_update" => Some(Self::OptimisticLockUpdate),
            _ => None,
        }
    }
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
    /// Bare SQL `NULL` literal (emits `NULL`, zero params, always nullable).
    Null,
    /// Table-qualified wildcard (`tbl.*`).
    QualifiedStar(String),
    /// Non-literal unary numeric negation (`-expr`).
    UnaryMinus(Box<Expr>),
    /// Non-literal or NULL-containing `expr [NOT] IN (e1, e2, ...)` predicate.
    InList {
        expr: Box<Expr>,
        list: Vec<Expr>,
        negated: bool,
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
    LikeEscape {
        expr: Box<Expr>,
        pattern: Box<Expr>,
        escape: Box<Expr>,
        negated: bool,
        case_insensitive: bool,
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
    Currval {
        schema: Option<String>,
        table: String,
        column: String,
    },
    Func(Box<FuncExpr>),
    /// Transparent provenance wrapper carrying ORM sugar metadata (invisible to SQL/ShapeHash).
    Annotated {
        expr: Box<Expr>,
        origin: ExprOrigin,
    },
}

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

sql_enum! {
    /// Closed set of PostgreSQL `EXTRACT(<field> FROM ...)` keywords.
    pub enum ExtractField {
        Century => ("CENTURY", "CENTURY"),
        Day => ("DAY", "DAY"),
        Decade => ("DECADE", "DECADE"),
        Dow => ("DOW", "DOW"),
        Doy => ("DOY", "DOY"),
        Epoch => ("EPOCH", "EPOCH"),
        Hour => ("HOUR", "HOUR"),
        Isodow => ("ISODOW", "ISODOW"),
        Isoyear => ("ISOYEAR", "ISOYEAR"),
        Julian => ("JULIAN", "JULIAN"),
        Microseconds => ("MICROSECONDS", "MICROSECONDS"),
        Millennium => ("MILLENNIUM", "MILLENNIUM"),
        Milliseconds => ("MILLISECONDS", "MILLISECONDS"),
        Minute => ("MINUTE", "MINUTE"),
        Month => ("MONTH", "MONTH"),
        Quarter => ("QUARTER", "QUARTER"),
        Second => ("SECOND", "SECOND"),
        Timezone => ("TIMEZONE", "TIMEZONE"),
        TimezoneHour => ("TIMEZONE_HOUR", "TIMEZONE_HOUR"),
        TimezoneMinute => ("TIMEZONE_MINUTE", "TIMEZONE_MINUTE"),
        Week => ("WEEK", "WEEK"),
        Year => ("YEAR", "YEAR"),
    }
}

impl std::str::FromStr for ExtractField {
    type Err = CompileError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        Self::from_key(raw.trim().to_ascii_uppercase().as_str()).ok_or_else(|| {
            CompileError::InvalidExtractField {
                raw: raw.to_owned(),
            }
        })
    }
}

/// Validated PostgreSQL function name (`func` or `schema.func`).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct FuncName(String);

impl FuncName {
    pub fn parse(name: impl Into<String>) -> Result<Self, CompileError> {
        let name = name.into();
        validate_func_name(&name)?;
        Ok(Self(name))
    }

    pub fn now() -> Self {
        Self("now".to_owned())
    }

    pub(crate) fn known_builtin(name: &'static str) -> Self {
        Self(name.to_owned())
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl std::str::FromStr for FuncName {
    type Err = CompileError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::parse(s)
    }
}

impl std::fmt::Display for FuncName {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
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
    NotILike,
    Regex,
    IRegex,
    NotRegex,
    NotIRegex,
    And,
    Or,
    Overlaps,
    Contains,
    ContainedBy,
    JsonGet,
    JsonGetText,
    JsonHasKey,
    JsonHasAnyKey,
    JsonHasAllKeys,
    InetContainedBy,
    InetContainedByOrEq,
    InetContains,
    InetContainsOrEq,
    Concat,
    TsMatch,
    Add,
    Sub,
    Mul,
    Div,
    Mod,
    Custom(String),
}

impl BinOp {
    pub fn as_sql(&self) -> &str {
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
            BinOp::NotILike => "NOT ILIKE",
            BinOp::Regex => "~",
            BinOp::IRegex => "~*",
            BinOp::NotRegex => "!~",
            BinOp::NotIRegex => "!~*",
            BinOp::And => "AND",
            BinOp::Or => "OR",
            BinOp::Overlaps => "&&",
            BinOp::Contains => "@>",
            BinOp::ContainedBy => "<@",
            BinOp::JsonGet => "->",
            BinOp::JsonGetText => "->>",
            BinOp::JsonHasKey => "?",
            BinOp::JsonHasAnyKey => "?|",
            BinOp::JsonHasAllKeys => "?&",
            BinOp::InetContainedBy => "<<",
            BinOp::InetContainedByOrEq => "<<=",
            BinOp::InetContains => ">>",
            BinOp::InetContainsOrEq => ">>=",
            BinOp::Concat => "||",
            BinOp::TsMatch => "@@",
            BinOp::Add => "+",
            BinOp::Sub => "-",
            BinOp::Mul => "*",
            BinOp::Div => "/",
            BinOp::Mod => "%",
            BinOp::Custom(sym) => sym.as_str(),
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "=" => Some(BinOp::Eq),
            "<>" => Some(BinOp::Ne),
            "IS DISTINCT FROM" => Some(BinOp::IsDistinctFrom),
            "IS NOT DISTINCT FROM" => Some(BinOp::IsNotDistinctFrom),
            "<" => Some(BinOp::Lt),
            "<=" => Some(BinOp::Le),
            ">" => Some(BinOp::Gt),
            ">=" => Some(BinOp::Ge),
            "LIKE" => Some(BinOp::Like),
            "NOT LIKE" => Some(BinOp::NotLike),
            "ILIKE" => Some(BinOp::ILike),
            "NOT ILIKE" => Some(BinOp::NotILike),
            "~" => Some(BinOp::Regex),
            "~*" => Some(BinOp::IRegex),
            "!~" => Some(BinOp::NotRegex),
            "!~*" => Some(BinOp::NotIRegex),
            "AND" => Some(BinOp::And),
            "OR" => Some(BinOp::Or),
            "&&" => Some(BinOp::Overlaps),
            "@>" => Some(BinOp::Contains),
            "<@" => Some(BinOp::ContainedBy),
            "->" => Some(BinOp::JsonGet),
            "->>" => Some(BinOp::JsonGetText),
            "?" => Some(BinOp::JsonHasKey),
            "?|" => Some(BinOp::JsonHasAnyKey),
            "?&" => Some(BinOp::JsonHasAllKeys),
            "<<" => Some(BinOp::InetContainedBy),
            "<<=" => Some(BinOp::InetContainedByOrEq),
            ">>" => Some(BinOp::InetContains),
            ">>=" => Some(BinOp::InetContainsOrEq),
            "||" => Some(BinOp::Concat),
            "@@" => Some(BinOp::TsMatch),
            "+" => Some(BinOp::Add),
            "-" => Some(BinOp::Sub),
            "*" => Some(BinOp::Mul),
            "/" => Some(BinOp::Div),
            "%" => Some(BinOp::Mod),
            _ => None,
        }
    }

    /// Construct a validated custom PostgreSQL operator (`BinOp::Custom`).
    pub fn custom(symbol: impl Into<String>) -> Result<Self, CompileError> {
        let symbol = symbol.into();
        pgdorm_ir::validate_pg_operator(&symbol).map_err(|_| CompileError::InvalidOperator {
            raw: symbol.clone(),
        })?;
        Ok(BinOp::Custom(symbol))
    }

    pub fn precedence(&self) -> u8 {
        match self {
            BinOp::Or => 1,
            BinOp::And => 2,
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => 3,
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => 4,
            BinOp::Like | BinOp::NotLike | BinOp::ILike | BinOp::NotILike => 5,
            BinOp::Overlaps
            | BinOp::Contains
            | BinOp::ContainedBy
            | BinOp::JsonGet
            | BinOp::JsonGetText
            | BinOp::JsonHasKey
            | BinOp::JsonHasAnyKey
            | BinOp::JsonHasAllKeys
            | BinOp::InetContainedBy
            | BinOp::InetContainedByOrEq
            | BinOp::InetContains
            | BinOp::InetContainsOrEq
            | BinOp::Concat
            | BinOp::Regex
            | BinOp::IRegex
            | BinOp::NotRegex
            | BinOp::NotIRegex
            | BinOp::TsMatch
            | BinOp::Custom(_) => 6,
            BinOp::Add | BinOp::Sub => 7,
            BinOp::Mul | BinOp::Div | BinOp::Mod => 8,
        }
    }

    /// Comparison operators in PostgreSQL are non-associative (`(a = b) = c` requires parens).
    pub fn is_non_associative(&self) -> bool {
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
pub fn validate_func_name(name: &str) -> Result<(), CompileError> {
    if name.is_empty() {
        return Err(CompileError::EmptyFuncName);
    }
    let parts: Vec<&str> = name.split('.').collect();
    if parts.len() > 2 {
        return Err(CompileError::InvalidFuncName {
            name: name.to_owned(),
            reason: "expected `func` or `schema.func`",
        });
    }
    for part in parts {
        let mut chars = part.chars();
        let Some(first) = chars.next() else {
            return Err(CompileError::InvalidFuncName {
                name: name.to_owned(),
                reason: "empty segment",
            });
        };
        if !(first.is_ascii_alphabetic() || first == '_') {
            return Err(CompileError::InvalidFuncName {
                name: name.to_owned(),
                reason: "must start with ASCII letter or `_`",
            });
        }
        if !chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$') {
            return Err(CompileError::InvalidFuncName {
                name: name.to_owned(),
                reason: "contains forbidden characters",
            });
        }
    }
    Ok(())
}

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
        ForUpdate => ("update", "FOR UPDATE"),
        ForNoKeyUpdate => ("no_key_update", "FOR NO KEY UPDATE"),
        ForShare => ("share", "FOR SHARE"),
        ForKeyShare => ("key_share", "FOR KEY SHARE"),
    }
}

/// PostgreSQL `ON CONFLICT` action (`DO NOTHING`, `DO UPDATE`, and PG 19 `DO SELECT`).
#[derive(Debug, Clone, PartialEq)]
pub enum OnConflictAction {
    DoNothing,
    DoUpdate {
        sets: Vec<(String, UpdateValue)>,
        where_clause: Option<Box<Expr>>,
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

/// Value bound in an `INSERT` column: a binary bind parameter, named placeholder,
/// typed `currval(...)` reference, or arbitrary SQL expression.
#[derive(Debug, Clone, PartialEq)]
pub enum InsertValue {
    Param(Value, PgType),
    ParamSlot(String, PgType),
    Currval {
        schema: Option<String>,
        table: String,
        column: String,
    },
    Expr(Expr),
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
    pub table_alias: Option<String>,
    pub sets: Vec<(String, UpdateValue)>,
    pub from: Vec<FromTable>,
    pub filter: Option<Expr>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
    pub origin: Option<DmlOrigin>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DeleteStmt {
    pub schema: Option<String>,
    pub table: String,
    pub table_alias: Option<String>,
    pub using: Vec<FromTable>,
    pub filter: Option<Expr>,
    pub returning: Vec<ReturningItem>,
    pub tag: Option<String>,
}

/// Value assigned to a target column in a `MERGE` `UPDATE SET` or `INSERT VALUES` arm.
#[derive(Debug, Clone, PartialEq)]
pub enum MergeValue {
    SourceCol(String),
    Expr(Expr),
}

/// Action inside a PostgreSQL `MERGE ... WHEN [NOT] MATCHED THEN ...` clause.
#[derive(Debug, Clone, PartialEq)]
pub enum MergeAction {
    /// `UPDATE SET "tcol" = s."scol" | <expr>, ...`
    Update {
        sets: Vec<(String, MergeValue)>,
    },
    /// `INSERT ("tcol", ...) VALUES (s."scol" | <expr>, ...)`
    Insert {
        columns: Vec<(String, MergeValue)>,
    },
    Delete,
    DoNothing,
}

/// Match bucket for a PostgreSQL `MERGE ... WHEN ...` clause.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum MergeMatchKind {
    Matched,
    NotMatchedByTarget,
    NotMatchedBySource,
}

impl MergeMatchKind {
    pub const fn as_sql(self) -> &'static str {
        match self {
            Self::Matched => "WHEN MATCHED",
            Self::NotMatchedByTarget => "WHEN NOT MATCHED",
            Self::NotMatchedBySource => "WHEN NOT MATCHED BY SOURCE",
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct MergeClause {
    pub kind: MergeMatchKind,
    pub condition: Option<Expr>,
    pub action: MergeAction,
}

/// Projection item inside PG 17/18 `MERGE ... RETURNING` (incl. `merge_action()`, `OLD`, `NEW`).
#[derive(Debug, Clone, PartialEq)]
pub enum MergeReturningItem {
    MergeAction,
    TargetCol(String),
    SourceCol(String),
    Old(String),
    New(String),
    Expr { expr: Expr, alias: Option<String> },
}

/// Source relation for PostgreSQL `MERGE ... USING <source> AS s` (O5).
#[derive(Debug, Clone, PartialEq)]
pub enum MergeSource {
    Table {
        schema: Option<String>,
        table: String,
        is_temp: bool,
    },
    Cte(String),
    Unnest {
        table: Option<String>,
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
    pub on_never: bool,
    pub target_filter: Option<Expr>,
    pub clauses: Vec<MergeClause>,
    pub returning: Vec<MergeReturningItem>,
    pub tag: Option<String>,
}

impl Expr {
    /// Unwrap any outer `Expr::Annotated` provenance layers.
    pub fn peel(&self) -> &Self {
        let mut cur = self;
        while let Self::Annotated { expr, .. } = cur {
            cur = expr;
        }
        cur
    }

    /// Collect every distinct table qualifier referenced by `Column` or `TableRow` leaves.
    pub fn referenced_tables(&self) -> Vec<String> {
        let mut out = Vec::new();
        self.collect_tables(&mut out);
        out
    }

    fn collect_tables(&self, out: &mut Vec<String>) {
        match self {
            Self::Column { table: Some(t), .. } | Self::TableRow(t) | Self::QualifiedStar(t) => {
                if !out.iter().any(|existing| existing == t) {
                    out.push(t.clone());
                }
            }
            Self::Binary { left, right, .. }
            | Self::AtTimeZone {
                expr: left,
                tz: right,
            } => {
                left.collect_tables(out);
                right.collect_tables(out);
            }
            Self::EqAny { expr, .. }
            | Self::EqAnySlot { expr, .. }
            | Self::NeAll { expr, .. }
            | Self::IsBool { expr, .. }
            | Self::InSubquery { expr, .. }
            | Self::Collate { expr, .. }
            | Self::Cast { expr, .. }
            | Self::Extract { source: expr, .. }
            | Self::IsNull(expr)
            | Self::IsNotNull(expr)
            | Self::Not(expr)
            | Self::UnaryMinus(expr)
            | Self::Annotated { expr, .. } => expr.collect_tables(out),
            Self::InList { expr, list, .. } => {
                expr.collect_tables(out);
                for item in list {
                    item.collect_tables(out);
                }
            }
            Self::Between {
                expr, low, high, ..
            } => {
                expr.collect_tables(out);
                low.collect_tables(out);
                high.collect_tables(out);
            }
            Self::LikeEscape {
                expr,
                pattern,
                escape,
                ..
            } => {
                expr.collect_tables(out);
                pattern.collect_tables(out);
                escape.collect_tables(out);
            }
            Self::Case { whens, else_expr } => {
                for (c, r) in whens {
                    c.collect_tables(out);
                    r.collect_tables(out);
                }
                if let Some(el) = else_expr {
                    el.collect_tables(out);
                }
            }
            Self::Tuple(items) => {
                for item in items {
                    item.collect_tables(out);
                }
            }
            Self::Func(f) => {
                for arg in &f.args {
                    arg.collect_tables(out);
                }
                if let Some(flt) = &f.filter {
                    flt.collect_tables(out);
                }
            }
            Self::Column { table: None, .. }
            | Self::Param { .. }
            | Self::ParamSlot { .. }
            | Self::Exists { .. }
            | Self::ScalarSubquery(_)
            | Self::Star
            | Self::Null
            | Self::Excluded(_)
            | Self::Currval { .. } => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn col(table: &str, name: &str) -> Expr {
        Expr::Column {
            table: Some(table.to_owned()),
            name: name.to_owned(),
        }
    }

    #[test]
    fn expr_referenced_tables_collects_distinct_qualifiers() -> Result<(), CompileError> {
        let complex = Expr::Tuple(vec![
            Expr::Binary {
                left: Box::new(col("room_assignment", "room_id")),
                op: BinOp::Eq,
                right: Box::new(col("room", "room_id")),
            },
            Expr::Not(Box::new(Expr::IsNull(Box::new(Expr::TableRow(
                "room_assignment".to_owned(),
            ))))),
            Expr::Between {
                expr: Box::new(col("booking", "stay")),
                low: Box::new(Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                }),
                high: Box::new(col("dormitory", "dormitory_id")),
                negated: false,
            },
            Expr::Case {
                whens: vec![(
                    Expr::Column {
                        table: None,
                        name: "flag".to_owned(),
                    },
                    col("guest", "guest_id"),
                )],
                else_expr: Some(Box::new(Expr::Func(Box::new(FuncExpr {
                    name: FuncName::parse("coalesce")?,
                    args: vec![col("region", "region_id")],
                    distinct: false,
                    order_by: Vec::new(),
                    within_group: Vec::new(),
                    filter: Some(Box::new(col("payment", "payment_id"))),
                    over: None,
                })))),
            },
            Expr::UnaryMinus(Box::new(Expr::QualifiedStar("charge".to_owned()))),
            Expr::InList {
                expr: Box::new(col("invoice", "invoice_id")),
                list: vec![Expr::Null, col("stay", "stay_id")],
                negated: false,
            },
        ]);
        assert_eq!(
            complex.referenced_tables(),
            vec![
                "room_assignment",
                "room",
                "booking",
                "dormitory",
                "guest",
                "region",
                "payment",
                "charge",
                "invoice",
                "stay",
            ]
        );
        Ok(())
    }
}
