//! `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, and `MERGE` AST nodes.

use pgdorm_ir::{PgType, Value};

use crate::compose::QueryAst;

use super::{sql_enum, DmlOrigin, Expr, SelectStmt, UnnestTable};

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
    /// Explicit output column alias (`AS "alias"`) on a column, `OLD`, `NEW`, or qualified item.
    Aliased {
        item: Box<Self>,
        alias: String,
    },
}

impl ReturningItem {
    /// Return the inner expression when this item is (or wraps) `ReturningItem::Expr`.
    #[must_use]
    pub fn expr(&self) -> Option<&Expr> {
        match self {
            Self::Expr { expr, .. } => Some(expr),
            Self::Aliased { item, .. } => item.expr(),
            Self::Column(_) | Self::Qualified(_, _) | Self::Old(_) | Self::New(_) => None,
        }
    }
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

/// Table, CTE, or `UNNEST(...)` relation referenced in `UPDATE ... FROM` or `DELETE ... USING`.
#[derive(Debug, Clone, PartialEq)]
pub struct FromTable {
    pub schema: Option<String>,
    pub table: String,
    pub alias: Option<String>,
    pub is_cte_ref: bool,
    pub unnest: Option<UnnestTable>,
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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TruncateStmt {
    pub schema: Option<String>,
    pub table: String,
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
    Expr {
        expr: Expr,
        alias: Option<String>,
    },
    /// Explicit output column alias (`AS "alias"`) on a `MERGE ... RETURNING` item.
    Aliased {
        item: Box<Self>,
        alias: String,
    },
}

impl MergeReturningItem {
    /// Return the inner expression when this item is (or wraps) `MergeReturningItem::Expr`.
    #[must_use]
    pub fn expr(&self) -> Option<&Expr> {
        match self {
            Self::Expr { expr, .. } => Some(expr),
            Self::Aliased { item, .. } => item.expr(),
            Self::MergeAction
            | Self::TargetCol(_)
            | Self::SourceCol(_)
            | Self::Old(_)
            | Self::New(_) => None,
        }
    }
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
        column_defaults: Vec<Option<(Vec<bool>, Option<String>)>>,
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
